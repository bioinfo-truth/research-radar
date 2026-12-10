"""Control a single frozen repeat. Independent verdicts come from audit.py."""
import argparse
import hashlib
import json
import os
import platform
import re
import secrets
import select
import shutil
import signal
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
GATE = HERE.parents[1]
REPO = GATE.parents[2]
PROTOCOL = json.loads((HERE / "protocol.json").read_text())
PINNED = json.loads((GATE / "protocol.json").read_text())["versions"]
DEPENDENCIES = {
    "postgres": "postgres@" + PINNED["postgres_image"],
    "temporal": "temporalio/auto-setup@" + PINNED["temporal_image"],
}
SERVICES = ("postgres", "temporal", "driver", "worker", "scheduler")


class Blocked(RuntimeError):
    pass


class DeadlineExceeded(Blocked):
    pass


def require(condition, detail):
    if not condition:
        raise Blocked(detail)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def command(args, **options):
    return subprocess.run(args, cwd=GATE, text=True, capture_output=True, timeout=60, **options)


def git(*args):
    return command(["git", *args], check=True).stdout.strip()


def docker(*args):
    return command(["docker", *args], check=True).stdout.strip()


def preflight(receipt, image):
    receipt["host"] = {"os": platform.system(), "architecture": platform.machine(),
                       "controller_python": platform.python_version()}
    receipt["local_cli_available"] = shutil.which("docker") is not None
    receipt["local_socket_exists"] = Path("/var/run/docker.sock").is_socket()
    require(receipt["local_cli_available"] and receipt["local_socket_exists"],
            "Docker CLI and local Docker socket are required")
    require(not any(os.environ.get(key) for key in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG")),
            "Docker overrides are outside the frozen environment")
    require(docker("context", "show") == "default", "Docker context must be default")
    require(docker("context", "inspect", "default", "--format", "{{.Endpoints.docker.Host}}")
            == "unix:///var/run/docker.sock", "Docker must use the local Unix endpoint")
    facts = json.loads(docker("info", "--format",
                              '{"cpus":{{.NCPU}},"memory_bytes":{{.MemTotal}},"architecture":"{{.Architecture}}"}'))
    facts["server_version"] = docker("version", "--format", "{{.Server.Version}}")
    facts["compose_version"] = docker("compose", "version", "--short").removeprefix("v")
    receipt["docker"] = facts
    require(facts["server_version"] == PROTOCOL["docker_server"]
            and facts["compose_version"] == PROTOCOL["compose"], "Docker server or Compose version differs")
    require(platform.system() == "Linux" and facts["architecture"] in ("aarch64", "arm64")
            and platform.machine() in ("aarch64", "arm64"), "dedicated ARM64 Linux environment required")
    require(facts["cpus"] >= PROTOCOL["minimum_cpus"]
            and facts["memory_bytes"] >= PROTOCOL["minimum_docker_memory_bytes"], "host capacity below baseline")
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", image or ""), "supply a preloaded locked application image ID")
    receipt["images"] = {name: docker("image", "inspect", "--format", "{{.Id}}", ref)
                         for name, ref in DEPENDENCIES.items()}
    receipt["images"]["application"] = docker("image", "inspect", "--format", "{{.Id}}", image)
    require(receipt["images"]["application"] == image, "application image ID does not match")
    receipt["temporal_pinned_version"] = PINNED["temporal"]
    receipt["storage_driver"] = docker("info", "--format", "{{.Driver}}")
    receipt["clock"] = {"implementation": time.get_clock_info("monotonic").implementation,
                        "resolution_s": time.get_clock_info("monotonic").resolution,
                        "calibration": "PostgreSQL UTC bracketed by local monotonic reads"}


class Trial:
    def __init__(self, args, receipt):
        self.args = args
        self.output = args.output
        self.receipt = receipt
        self.case = PROTOCOL["cases"][args.case]
        self.expected = json.loads((HERE / "expected.json").read_text())[:len(self.case["due_offsets_s"]) + 1]
        self.project = "rr-m2-retest-" + secrets.token_hex(6)
        self.tag = self.project + ":gate"
        self.selector = "label=com.docker.compose.project=" + self.project
        self.compose = ["docker", "compose", "-p", self.project, "-f", "compose.yaml",
                        "-f", "real-evidence/wall-compose.yaml", "-f", "real-evidence/retest/compose.yaml"]
        self.env = os.environ | {"RR_M2_IMAGE": self.tag}
        self.observer = None
        self.start_process = None
        self.tagged = False
        self.created_projects = False
        self.clock_offset = None
        self.previous_poll = None

    def record(self, name, **values):
        with (self.output / "trace.jsonl").open("a") as trace:
            trace.write(json.dumps({"kind": name, **values}, sort_keys=True) + "\n")

    def dc(self, *args, sql=None):
        result = command(self.compose + list(args), env=self.env, input=sql)
        self.record("command", arguments=list(args), exit_code=result.returncode)
        with (self.output / "local-compose.log").open("a") as log:
            log.write(result.stdout + result.stderr)
        result.check_returncode()
        return result.stdout.strip()

    def async_start(self):
        self.t0 = time.monotonic()
        self.start_process = subprocess.Popen(
            self.compose + ["start", "scheduler"], cwd=GATE, env=self.env,
            stdout=self.log, stderr=self.log, text=True,
        )
        self.record("controller_restart", t0=self.t0)

    def start_scheduler(self, *, initial=False):
        if initial:
            self.dc("up", "-d", "--pull", "never", "--no-build", "scheduler")
        else:
            self.dc("start", "scheduler")

    def check_restart(self):
        require(self.start_process.wait(timeout=5) == 0, "restart command failed")

    def stable_processes(self, before, stopped, after):
        return stable_services(before, stopped, after)

    def existing(self):
        return {name: docker(*args, "--filter", self.selector) for name, args in (
            ("containers", ("ps", "-aq")), ("networks", ("network", "ls", "-q")),
            ("volumes", ("volume", "ls", "-q")),
        )}

    def runtime(self, *, stopped=False):
        network = self.project + "_default"
        require(docker("network", "inspect", "--format", "{{.Internal}}", network) == "true",
                "project network is not internal")
        ids = self.dc("ps", "-a", "-q").splitlines()
        runtimes = json.loads(docker("inspect", *ids))
        result = {}
        for observed in runtimes:
            labels = observed["Config"]["Labels"]
            name = labels["com.docker.compose.service"]
            active_networks = observed["NetworkSettings"]["Networks"]
            require(labels.get("com.docker.compose.project") == self.project
                    and not observed["HostConfig"]["PortBindings"] and set(active_networks) == {network},
                    "unexpected attached container, network or port")
            state = observed["State"]
            should_stop = stopped and name == "scheduler"
            require((not state["Running"] and state["ExitCode"] == 0) if should_stop
                    else (state["Running"] and state.get("Health", {}).get("Status", "healthy") == "healthy"),
                    "container is not in the required state: " + name)
            require(name not in result, "duplicate Compose service: " + name)
            result[name] = {"id": observed["Id"], "started_at": state["StartedAt"],
                            "running": state["Running"], "exit_code": state["ExitCode"], "image": observed["Image"]}
            image_name = name if name in DEPENDENCIES else "application"
            require(observed["Image"] == self.receipt["environment"]["images"][image_name],
                    "running image differs from preflight: " + name)
        require(set(result) == set(SERVICES), "wrong project service set")
        self.record("isolation", stopped=stopped, internal_network=True, published_ports=0, services=result)
        return result

    def setup(self):
        require(not any(self.existing().values()), "generated Compose project already exists")
        require(command(["docker", "image", "inspect", self.tag]).returncode != 0, "temporary image tag already exists")
        docker("image", "tag", self.args.image, self.tag)
        self.tagged = True
        self.dc("config", "--quiet")
        self.created_projects = True
        self.dc("up", "-d", "--pull", "never", "--no-build", "--wait", "postgres", "temporal", "driver")
        for sql in (REPO / "research/m0/data-model/schema.sql", REPO / "research/m1/single-topic-pilot/pilot.sql",
                    GATE / "gate.sql", HERE.parent / "wall.sql"):
            self.dc("exec", "-T", "postgres", "psql", "-X", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "app",
                    sql=sql.read_text())
        self.ready("python", "-m", "pilot", "health")
        self.dc("up", "-d", "--pull", "never", "--no-build", "worker")
        self.ready("python", "-m", "pilot", "ready-check", "1", attempts=1)
        self.dc("exec", "-T", "driver", "python", "gate.py", "history")
        self.log = (self.output / "local-compose.log").open("a")
        self.observer = subprocess.Popen(
            self.compose + ["exec", "-T", "driver", "python", "real-evidence/retest/observer.py"],
            cwd=GATE, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log,
            text=True, bufsize=1,
        )
        facts, _, _ = self.read("facts")
        self.receipt["runtime_facts"] = facts
        require(facts["python"] == PINNED["python"] and facts["packages"]["temporalio"] == PINNED["temporal_sdk"]
                and facts["postgresql_version_num"] == 170005, "runtime versions differ from baseline")
        dep_check = self.dc("exec", "-T", "driver", "python", "-m", "pip", "check")
        self.receipt["pip_check"] = dep_check
        locked = (REPO / "research/m0/workflow-bench/requirements.lock").read_text()
        proof = self.dc("exec", "-T", "driver", "python", "-c",
                        "from importlib.metadata import version; import sys; print('\n'.join("
                        "key+'=='+version(key) for key in sys.argv[1:]))",
                        *[line.split("==")[0] for line in locked.splitlines() if "==" in line])
        require({line.lower() for line in proof.splitlines()} ==
                {line.lower() for line in locked.splitlines() if "==" in line},
                "installed Python packages differ from lock")

    def ready(self, *args, attempts=30):
        for _ in range(attempts):
            try:
                self.dc("exec", "-T", "driver", *args)
                return
            except subprocess.CalledProcessError:
                time.sleep(1)
        raise Blocked("dependency did not become ready")

    def read(self, op, **values):
        before = time.monotonic()
        self.observer.stdin.write(json.dumps({"op": op, **values}) + "\n")
        self.observer.stdin.flush()
        require(select.select([self.observer.stdout], [], [], 4)[0], "isolated observer timed out")
        line = self.observer.stdout.readline()
        require(line, "isolated observer exited")
        result = json.loads(line)
        after = time.monotonic()
        if op in ("clock", "sample"):
            stamp = datetime.fromisoformat(result["db_utc"]).timestamp()
            interval = (stamp - after, stamp - before)
            if self.clock_offset is None:
                self.clock_offset = interval
            lo, hi = self.clock_offset
            require(max(lo - interval[1], interval[0] - hi) <= PROTOCOL["wall_offset_tolerance_s"],
                    "database UTC mapping drifted beyond tolerance")
        return result, before, after

    def elapsed(self, due):
        lo, hi = self.clock_offset
        stamp = due.timestamp()
        return stamp - hi, stamp - lo

    def clock_sample(self):
        snapshot, before, after = self.read("clock")
        self.record("clock", before=before, after=after, utc=snapshot["db_utc"])
        return datetime.fromisoformat(snapshot["db_utc"])

    def sample(self, label):
        ids = [row["workflow_id"] for row in self.expected[1:]]
        snapshot, before, after = self.read("sample", ids=ids)
        self.record("sample", label=label, before=before, after=after, snapshot=snapshot)
        if self.previous_poll is not None:
            require(after - self.previous_poll <= PROTOCOL["max_sample_gap_s"], "observer sample gap exceeded limit")
        self.previous_poll = after
        return snapshot, after

    def wait(self, label, predicate, deadline):
        self.previous_poll = None
        while True:
            start = time.monotonic()
            snapshot, after = self.sample(label)
            if after > deadline:
                raise DeadlineExceeded("observable condition timed out: " + label)
            if predicate(snapshot):
                return snapshot, after
            time.sleep(max(0, PROTOCOL["observer_interval_s"] - (time.monotonic() - start)))

    def sleep_until(self, due):
        _, latest = self.elapsed(due)
        time.sleep(max(0, latest - time.monotonic()))

    def stop(self):
        self.dc("stop", "-t", "8", "scheduler")
        return self.runtime(stopped=True)

    def histories(self, label):
        rows, _, _ = self.read("histories")
        write(self.output / (label + "-histories.json"), rows)

    def run(self):
        self.setup()
        anchor = self.clock_sample()
        schedule = [dict(due_day=row["end"], due_at=(anchor + timedelta(seconds=offset)).isoformat())
                    for row, offset in zip(self.expected[1:], self.case["due_offsets_s"], strict=True)]
        write(self.output / "calendar.json", schedule)
        self.receipt["calendar_sha256"] = sha((self.output / "calendar.json").read_bytes())
        write(self.output / "run.json", self.receipt)
        self.read("load", calendar=schedule)
        self.start_scheduler(initial=True)
        initial = self.runtime()
        stop_deadline = self.elapsed(anchor + timedelta(seconds=PROTOCOL["stop_by_offset_s"]))[0]
        first = self.expected[1]["end"]
        self.wait("initial", lambda s: complete(s, first), stop_deadline)
        self.record("stop_requested", monotonic=time.monotonic())
        stopped = self.stop()
        stopped_at = time.monotonic()
        self.record("stop_confirmed", monotonic=stopped_at)
        require(stopped_at <= stop_deadline, "scheduler stop was confirmed after the frozen deadline")
        self.sleep_until(anchor + timedelta(seconds=self.case["due_offsets_s"][-2] + 1))
        self.previous_poll = None
        self.sample("outage")
        self.histories("outage")
        restart = anchor + timedelta(seconds=self.case["restart_offset_s"])
        self.sleep_until(restart)
        self.async_start()
        earliest, latest = self.elapsed(restart)
        require(latest <= self.t0 <= earliest + PROTOCOL["max_restart_lateness_s"],
                "restart command did not start within the frozen window")
        last = self.expected[-1]["end"]
        due = datetime.fromisoformat(schedule[-1]["due_at"])
        self.wait("recovery", lambda s: complete(s, last), self.elapsed(due)[1] + PROTOCOL["new_complete_s"] + 5)
        self.check_restart()
        recovered = self.runtime()
        require(self.stable_processes(initial, stopped, recovered), "dependency process changed or scheduler did not restart")
        self.histories("recovered")
        second_stop = self.stop()
        self.start_scheduler()
        restarted = self.runtime()
        require(self.stable_processes(recovered, second_stop, restarted), "dependency or replay restart identity changed")
        self.wait("replay_boot", lambda s: sum(event["event"] == "boot" for event in s["trace"]) == 3,
                  time.monotonic() + 10)
        self.wait("replay", lambda _: time.monotonic() >= self.replay_end, self.replay_end + 2)
        self.histories("replayed")

    @property
    def replay_end(self):
        if "replay_end" not in self.receipt:
            self.receipt["replay_end"] = time.monotonic() + PROTOCOL["replay_observation_s"]
        return self.receipt["replay_end"]

    def cleanup(self):
        failures = []
        if self.start_process is not None and self.start_process.poll() is None:
            self.start_process.terminate()
            try:
                self.start_process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.start_process.kill()
                self.start_process.wait(timeout=5)
        if self.observer is not None:
            self.observer.stdin.close()
            try:
                self.observer.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.observer.terminate()
                self.observer.wait(timeout=5)
            self.log.close()
        try:
            if self.created_projects:
                self.dc("down", "--volumes", "--timeout", "8")
        except (OSError, subprocess.SubprocessError) as error:
            failures.append(type(error).__name__)
        try:
            if self.tagged:
                docker("image", "rm", self.tag)
        except (OSError, subprocess.SubprocessError) as error:
            failures.append(type(error).__name__)
        remaining = {name: bool(ids) for name, ids in self.existing().items()}
        remaining["image_tag"] = command(["docker", "image", "inspect", self.tag]).returncode == 0
        return {"cleaned": not failures and not any(remaining.values()),
                "leftovers": remaining, "errors": failures}


def stable_services(before, stopped, after):
    return all(before[name] == stopped[name] == after[name] for name in SERVICES if name != "scheduler") and (
        before["scheduler"]["id"] == stopped["scheduler"]["id"] == after["scheduler"]["id"]
        and before["scheduler"]["started_at"] == stopped["scheduler"]["started_at"]
        and before["scheduler"]["started_at"] != after["scheduler"]["started_at"]
    )


def complete(snapshot, day):
    return any(row["due_day"] == day and row["status"] == "complete" for row in snapshot["windows"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("preflight", "run"))
    parser.add_argument("--case", choices=tuple(PROTOCOL["cases"]), default="two")
    parser.add_argument("--repeat", choices=(1, 2), type=int, default=1)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--image")
    parser.add_argument("--dedicated-environment", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=True)
    if any(args.output.iterdir()):
        parser.error("use an empty evidence directory")
    receipt = {"case": args.case, "repeat": args.repeat, "frozen_commit": args.commit, "mode": args.mode,
               "command": [Path(__file__).name, *os.sys.argv[1:]], "environment": {},
               "input_sha256": {name: sha((HERE / name).read_bytes())
                                for name in ("fixture.json", "expected.json", "protocol.json")}}
    runner = None
    cleanup = {"status": "not_applicable", "resources_created": False}
    try:
        require(git("rev-parse", "HEAD") == args.commit, "checkout differs from frozen commit")
        require(not git("status", "--porcelain=v1", "--untracked-files=all"), "worktree is not clean")
        preflight(receipt["environment"], args.image)
        receipt["status"] = "preflight_passed"
        if args.mode == "run":
            require(args.dedicated_environment, "operator must confirm the approved dedicated environment")
            runner = Trial(args, receipt)
            try:
                runner.run()
            except DeadlineExceeded:
                runner.runtime()
                receipt["deadline_exceeded_with_healthy_dependencies"] = True
                raise
            receipt["status"] = "observed"
    except KeyboardInterrupt:
        receipt["status"] = "interrupted"
        receipt["detail"] = "controller interrupted"
    except (Blocked, OSError, ValueError, subprocess.SubprocessError) as error:
        receipt["status"] = "blocked" if runner is None else "incomplete_observation"
        receipt["detail"] = str(error)
    finally:
        if runner is not None:
            try:
                cleanup = runner.cleanup()
            except (OSError, subprocess.SubprocessError) as error:
                cleanup = {"cleaned": False, "errors": [type(error).__name__]}
        write(args.output / "cleanup.json", cleanup)
        write(args.output / "run.json", receipt)
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["status"] in ("preflight_passed", "observed") and cleanup.get("cleaned", True) else 1


if __name__ == "__main__":
    def interrupt(_signal, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    raise SystemExit(main())
