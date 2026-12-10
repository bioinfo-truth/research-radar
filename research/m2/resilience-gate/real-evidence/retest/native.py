"""Run the frozen recovery scenario in a disposable Linux network and PID namespace."""
import argparse
import hashlib
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from importlib.metadata import version
from pathlib import Path

from run import Blocked, DeadlineExceeded, GATE, HERE, PINNED, PROTOCOL, REPO, Trial, git, require, write

PILOT = REPO / "research/m1/single-topic-pilot"
COLLECTION = REPO / "research/m0/collection"
PACKAGES = ("temporalio", "psycopg", "psycopg-binary", "protobuf", "nexus-rpc", "types-protobuf", "typing_extensions")
DEPENDENCIES = ("postgres", "temporal", "driver", "worker")


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def check_namespace(host_network):
    require(os.getuid() != 0, "native rehearsal requires a non-root user")
    require({name for _, name in socket.if_nameindex()} == {"lo"}, "network namespace is not loopback-only")
    require(os.stat("/proc/self/ns/net").st_ino != host_network, "controller is still in the host network namespace")


def preflight(args, facts):
    facts.update(platform=platform.system(), architecture=platform.machine(), python=platform.python_version())
    check_namespace(args.host_network)
    facts["isolation"] = "private loopback-only network namespace"
    require(facts["platform"] == "Linux" and facts["architecture"] == "x86_64", "native protocol expects Linux x86-64")
    require(facts["python"] == PINNED["python"], "native controller Python differs from lock")
    root = args.runtime
    commands = {"postgres": root / "postgres/bin/postgres",
                "temporal": root / "temporal/temporal-server",
                "temporal_sql_tool": root / "temporal/temporal-sql-tool"}
    required = [*commands.values(), root / "postgres/bin/initdb", root / "postgres/bin/pg_isready",
                root / "postgres/bin/psql"]
    require(all(path.is_file() and os.access(path, os.X_OK) for path in required), "native binaries are not ready")
    require((root / "postgres/share/extension/btree_gin.control").is_file(), "PostgreSQL btree_gin is missing")
    facts["versions"] = {}
    facts["executables_sha256"] = {}
    for name, binary in commands.items():
        output = subprocess.check_output([binary, "--version"], text=True, timeout=5).strip()
        facts["versions"][name] = output
        facts["executables_sha256"][name] = digest(binary)
        expected = PINNED["postgresql"] if name == "postgres" else PINNED["temporal"]
        require(output.split()[-1] == expected, f"version mismatch: {name}")
    lock_file = REPO / "research/m0/workflow-bench/requirements.lock"
    lock = dict(line.split("==") for line in lock_file.read_text().splitlines() if "==" in line)
    facts["python_packages"] = {package: version(package) for package in PACKAGES}
    require(facts["python_packages"] == {package: lock[package] for package in PACKAGES}, "native Python lock mismatch")
    schemas = root / "temporal-schema/schema/postgresql/v12"
    require(all((schemas / kind / "versioned").is_dir() for kind in ("temporal", "visibility")),
            "pinned PostgreSQL schemas are missing")
    facts["schema_source_sha256"] = digest(root / "temporal-source.tar.gz")
    require(facts["schema_source_sha256"] == "17f01fef5b9d8e3704cf6e660e997d3597451d53da2c8da2bfdf762a97a566c0",
            "Temporal schema archive checksum differs from the native freeze")


class NativeTrial(Trial):
    def __init__(self, args, receipt):
        super().__init__(args, receipt)
        self.children = {}
        self.state_dir = None
        self.native_log = None
        self.pg = args.runtime / "postgres/bin"
        self.temporal = args.runtime / "temporal"
        self.env = os.environ | {"RR_M2_NATIVE_RETEST": "1", "RR_M2_RETEST_FIXTURE": str(HERE / "fixture.json"),
                                 "PYTHONPATH": os.pathsep.join(map(str, (GATE, PILOT, COLLECTION)))}

    def invoke(self, label, *args, sql=None, timeout=30):
        result = subprocess.run(args, env=self.env, cwd=GATE, input=sql, text=True,
                                stdout=self.native_log, stderr=self.native_log, timeout=timeout)
        self.record("command", label=label, exit_code=result.returncode)
        result.check_returncode()

    def spawn(self, name, *args, observer=False):
        child = subprocess.Popen(args, cwd=GATE, env=self.env, text=True, bufsize=1, stderr=self.native_log,
                                 stdin=subprocess.PIPE if observer else subprocess.DEVNULL,
                                 stdout=subprocess.PIPE if observer else self.native_log)
        self.children[name] = (child, time.monotonic())
        return child

    def psql(self, sql, database="postgres"):
        self.invoke("psql:" + database, self.pg / "psql", "-X", "-h", "127.0.0.1", "-p", "5432", "-U", "postgres",
                    "-d", database, "-v", "ON_ERROR_STOP=1", sql=sql)

    def ready_native(self, label, *command, attempts=30):
        for _ in range(attempts):
            try:
                self.invoke(label, *command, timeout=15)
                return
            except subprocess.CalledProcessError:
                time.sleep(0.5)
        raise Blocked("dependency did not become ready: " + label)

    def setup(self):
        self.setup_log_and_state()
        self.invoke("initdb", self.pg / "initdb", "-D", self.state_dir / "pg", "-A", "trust", "-U", "postgres",
                    "--encoding=UTF8", "--locale=C", timeout=35)
        self.spawn("postgres", self.pg / "postgres", "-D", self.state_dir / "pg", "-h", "127.0.0.1", "-p", "5432",
                   "-k", "", "-c", "timezone=UTC")
        self.ready_native("database_ready", self.pg / "pg_isready", "-h", "127.0.0.1", "-p", "5432", "-U", "postgres")
        self.psql("CREATE DATABASE app; CREATE DATABASE temporal; CREATE DATABASE temporal_visibility;")
        for sql in (REPO / "research/m0/data-model/schema.sql", PILOT / "pilot.sql", GATE / "gate.sql", HERE.parent / "wall.sql"):
            self.psql(sql.read_text(), database="app")
        schema = self.args.runtime / "temporal-schema/schema/postgresql/v12"
        for database, variant in (("temporal", "temporal"), ("temporal_visibility", "visibility")):
            tool = (self.temporal / "temporal-sql-tool", "--endpoint", "127.0.0.1", "--port", "5432", "--user", "postgres",
                    "--plugin", "postgres12", "--database", database)
            self.invoke("schema_setup:" + database, *tool, "setup-schema", "-v", "0.0")
            self.invoke("schema_update:" + database, *tool, "update-schema", "-d", schema / variant / "versioned")
        config = self.state_dir / "config"
        config.mkdir()
        shutil.copyfile(HERE / "native-temporal.yaml", config / "development.yaml")
        self.spawn("temporal", self.temporal / "temporal-server", "--root", self.state_dir, "--allow-no-auth", "start")
        python = sys.executable
        self.ready_native("temporal_namespace", python, HERE / "native.py", "initialize-namespace")
        self.spawn("worker", python, PILOT / "pilot.py", "worker")
        self.ready_native("worker_ready", python, PILOT / "pilot.py", "ready-check", "1", attempts=1)
        self.invoke("history_seed", python, GATE / "gate.py", "history", timeout=80)
        self.observer = self.spawn("driver", python, HERE / "observer.py", observer=True)
        facts, _, _ = self.read("facts")
        self.receipt["runtime_facts"] = facts
        require(facts["postgresql_version_num"] == 170005 and facts["python"] == PINNED["python"]
                and facts["packages"]["temporalio"] == PINNED["temporal_sdk"], "runtime versions differ from native preflight")

    def setup_log_and_state(self):
        self.state_dir = Path(tempfile.mkdtemp(prefix="native-state-", dir=self.output))
        self.native_log = (self.output / "local-processes.log").open("a")

    def start_scheduler(self, *, initial=False):
        self.spawn("scheduler", sys.executable, HERE.parent / "wall.py", "serve")

    def async_start(self):
        self.t0 = time.monotonic()
        self.start_scheduler()
        self.record("controller_restart", t0=self.t0)

    def check_restart(self):
        require(self.children["scheduler"][0].poll() is None, "scheduler process exited during recovery")

    def runtime(self, *, stopped=False):
        check_namespace(self.args.host_network)
        facts = {}
        for name in (*DEPENDENCIES, "scheduler"):
            child, birth = self.children[name]
            exit_code = child.poll()
            should_stop = name == "scheduler" and stopped
            require(exit_code == 0 if should_stop else exit_code is None, "unexpected process state: " + name)
            facts[name] = {"id": child.pid, "started_at": birth, "running": exit_code is None, "exit_code": exit_code}
        self.record("isolation", stopped=stopped, internal_network=True, published_ports=0, services=facts)
        return facts

    def stop(self):
        scheduler = self.children["scheduler"][0]
        scheduler.terminate()
        require(scheduler.wait(timeout=8) == 0, "scheduler did not stop gracefully")
        return self.runtime(stopped=True)

    def stable_processes(self, before, stopped, after):
        return all(before[name] == stopped[name] == after[name] for name in DEPENDENCIES) and (
            before["scheduler"]["id"] == stopped["scheduler"]["id"]
            and before["scheduler"]["started_at"] != after["scheduler"]["started_at"]
        )

    def cleanup(self):
        if self.observer is not None and not self.observer.stdin.closed:
            self.observer.stdin.close()
        forced = []
        for name, (child, _) in reversed(self.children.items()):
            if child.poll() is None:
                if name != "driver":
                    child.send_signal(signal.SIGINT if name == "postgres" else signal.SIGTERM)
                try:
                    child.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    forced.append(name)
                    child.kill()
                    child.wait(timeout=5)
        if self.native_log is not None:
            self.native_log.close()
        if self.state_dir is not None:
            shutil.rmtree(self.state_dir)
        leftovers = {"processes": any(child.poll() is None for child, _ in self.children.values()),
                     "trial_state": self.state_dir is not None and self.state_dir.exists()}
        return {"cleaned": not forced and not any(leftovers.values()), "leftovers": leftovers, "forced": forced}


async def initialize_namespace():
    from google.protobuf.duration_pb2 import Duration
    from temporalio.api.workflowservice.v1 import RegisterNamespaceRequest
    from temporalio.service import RPCError, RPCStatusCode
    from pilot import client

    connection = await client()
    try:
        await connection.workflow_service.register_namespace(
            RegisterNamespaceRequest(namespace="default", workflow_execution_retention_period=Duration(seconds=86400))
        )
    except RPCError as error:
        if error.status != RPCStatusCode.ALREADY_EXISTS:
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("preflight", "bootstrap", "run"))
    parser.add_argument("--case", choices=tuple(PROTOCOL["cases"]), default="two")
    parser.add_argument("--repeat", choices=(1, 2), type=int, default=1)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--host-network", required=True, type=int)
    args = parser.parse_args()
    args.runtime = args.runtime.resolve()
    args.output = args.output.resolve()
    require(args.output.is_dir() and not any(args.output.iterdir()), "use an empty mounted output directory")
    receipt = {"case": args.case, "repeat": args.repeat, "frozen_commit": args.commit, "mode": args.mode,
               "execution_backend": "native-linux", "environment": {}, "command": ["native.py", *sys.argv[1:]],
               "input_sha256": {name: digest(HERE / name)
                                for name in ("fixture.json", "expected.json", "protocol.json", "native-temporal.yaml")}}
    runner = None
    cleanup = {"status": "not_applicable", "resources_created": False}
    try:
        if args.mode != "bootstrap":
            require(git("rev-parse", "HEAD") == args.commit, "checkout differs from frozen native commit")
            require(not git("status", "--porcelain=v1", "--untracked-files=all"), "worktree is not clean")
        preflight(args, receipt["environment"])
        receipt["status"] = "preflight_passed"
        if args.mode != "preflight":
            runner = NativeTrial(args, receipt)
            if args.mode == "bootstrap":
                runner.setup()
                receipt["status"] = "bootstrap_passed"
            else:
                try:
                    runner.run()
                except DeadlineExceeded:
                    runner.runtime()
                    receipt["deadline_exceeded_with_healthy_dependencies"] = True
                    raise
                receipt["status"] = "observed"
    except KeyboardInterrupt:
        receipt.update(status="interrupted", detail="controller interrupted")
    except (Blocked, OSError, ValueError, subprocess.SubprocessError) as error:
        receipt.update(status="blocked" if runner is None else "incomplete_observation", detail=str(error))
    finally:
        if runner is not None:
            try:
                cleanup = runner.cleanup()
            except (OSError, subprocess.SubprocessError) as error:
                cleanup = {"cleaned": False, "errors": [type(error).__name__]}
        write(args.output / "cleanup.json", cleanup)
        write(args.output / "run.json", receipt)
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["status"] in ("preflight_passed", "bootstrap_passed", "observed") and cleanup.get("cleaned", True) else 1


if __name__ == "__main__":
    if sys.argv[1:] == ["initialize-namespace"]:
        import asyncio
        asyncio.run(initialize_namespace())
    else:
        signal.signal(signal.SIGTERM, signal.default_int_handler)
        raise SystemExit(main())
