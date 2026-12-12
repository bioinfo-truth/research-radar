"""Exercise deployment and backup recovery with disposable synthetic data."""

import hashlib
import json
import os
import re
import select
import sqlite3
import subprocess
import sys
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from urllib.parse import urlencode

PREVIOUS = "5db40d000a1eaa64d92a483d7bc369b1836f1333ba95b16dbcc3a2770626eb09"
ROOT = Path(__file__).resolve().parents[2]
PROBE_INTERVAL = 0.5


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def loopback_only(event, args):
    if event in ("socket.connect", "socket.bind") and args[1][0] != "127.0.0.1":
        raise PermissionError("The rehearsal uses IPv4 loopback only")
    if event in ("socket.getaddrinfo", "socket.gethostbyname") and args[0] != "127.0.0.1":
        raise PermissionError("The rehearsal does not resolve external hosts")


def seed(db, fixture_port):
    from inbox.demo import DEMO
    from inbox.test_inbox import Provider
    from inbox.test_zotero import LIBRARY, PMID, LoopbackAPI, discovered
    from inbox.worker import collect
    from inbox.zotero import ZoteroSync

    store = discovered(db)
    peer = store.for_topic(2)
    peer.save(dict(DEMO, name="Synthetic topic B", query="fixture-b"))
    peer.enqueue("backfill")
    collect(store, Provider(), store.claim())
    work = store.work_id(PMID)
    store.decide(work, "included", zotero_library=LIBRARY)
    peer.decide(work, "skipped")
    sync = ZoteroSync(store, LoopbackAPI(f"http://127.0.0.1:{fixture_port}"))
    require(sync.step() and store.zotero_open_binding(work, LIBRARY, pdf=True), "Could not seed a PDF binding")
    print(work)


def serve(db, port, fixture_port):
    from inbox import __main__ as app
    from inbox.test_zotero import LoopbackAPI

    # Use the regular process entry point and worker, with Zotero bound to the fixture.
    sys.argv = ["inbox", "--db", db, "--port", port, "--tracking-interval-seconds", "0"]
    if fixture_port == "0":
        sys.argv.append("--offline")
    else:
        app.configure_zotero = lambda *_: (LoopbackAPI(f"http://127.0.0.1:{fixture_port}"), None)
        sys.argv.extend(("--interval-seconds", "0", "--zotero", "read"))
    app.main()


def maintenance(*args):
    from inbox.maintenance import main

    sys.argv = ["inbox.maintenance", *args]
    raise SystemExit(main())


CHILD = """
import os, runpy, sys
sys.path.insert(0, os.getcwd())
entry, action, *args = sys.argv[1:]
functions = runpy.run_path(entry)
sys.addaudithook(functions['loopback_only'])
functions[action](*args)
"""


def python(root, action, *args, background=False):
    invocation = (sys.executable, "-IB", "-c", CHILD, __file__, action, *map(str, args))
    options = {"cwd": root, "env": {"PATH": os.environ["PATH"]}}
    if background:
        return subprocess.Popen(invocation, stdout=subprocess.PIPE, text=True, **options)
    return subprocess.check_output(invocation, timeout=30, text=True, **options)


@contextmanager
def listener(root, db, port, fixture_port):
    with python(root, "serve", db, port, fixture_port, background=True) as process:
        try:
            require(select.select([process.stdout], [], [], 10)[0], "Inbox did not announce a port")
            line = process.stdout.readline()
            match = re.fullmatch(r"Research Radar: http://127\.0\.0\.1:(\d+)/\n", line)
            require(match, f"Inbox did not start: {line.strip()}")
            yield process, int(match[1])
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()


def http(port, path="/", fields=None):
    with closing(HTTPConnection("127.0.0.1", port, timeout=1)) as connection:
        if fields is None:
            connection.request("GET", path)
        else:
            connection.request("POST", path, urlencode(fields),
                               {"Content-Type": "application/x-www-form-urlencoded"})
        response = connection.getresponse()
        return response.status, response.getheader("Content-Type"), response.read()


def page(port, path, text):
    code, _, body = http(port, path)
    require(code == 200 and text in body.decode(), f"Unexpected page at {path}")
    return body.decode()


def business_view(port, work, expected_pdf):
    a = page(port, "/?topic=1&filter=included", "Synthetic article 900000000")
    page(port, "/?topic=2&filter=skipped", "Synthetic article 900000000")
    page(port, "/catalog", "Synthetic article 900000000")
    page(port, "/analysis?topic=2", "Synthetic topic B")
    page(port, "/standards/gut-testing/pd-cen-ts-17626-2021", "最近成功观察的元数据")
    page(port, "/monitoring/journal-window?day=2026-12-11", "期刊窗口")
    code, content_type, pdf = http(port, f"/fulltext/{work}")
    require(code == 200 and content_type == "application/pdf" and pdf == expected_pdf,
            "PDF route did not return the original synthetic bytes")
    return a


def snapshot(db):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        def rows(sql):
            return [list(row) for row in conn.execute(sql)]

        return {
            "schema": rows("PRAGMA user_version")[0][0],
            "work_count": rows("SELECT count(*) FROM work")[0][0],
            "membership": rows("SELECT topic_id,work_id,decision FROM topic_work ORDER BY topic_id,work_id"),
            "events": rows("SELECT topic_id,work_id,decision FROM reading_event ORDER BY id"),
            "binding": rows("SELECT work_id,item_key,attachment_key FROM zotero_sync ORDER BY work_id"),
        }


def stamp():
    return datetime.now(UTC).isoformat(timespec="milliseconds"), monotonic()


def elapsed(start, end):
    return round(end[1] - start[1], 3)


class AlertReceiver(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/alerts":
            self.send_error(404)
            return
        self.server.alerts.append((stamp(), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_):
        pass


def raise_alert(port, receiver):
    first_failure = None
    for attempt in range(3):
        try:
            http(port)
        except OSError:
            if first_failure is None:
                first_failure = stamp()
        else:
            raise RuntimeError("Expected the isolated inbox probe to fail")
        if attempt < 2:
            sleep(PROBE_INTERVAL)
    alert = {"event": "inbox_unavailable", "failed_probes": 3, "first_failed_probe_utc": first_failure[0]}
    with closing(HTTPConnection("127.0.0.1", receiver.server_port, timeout=2)) as conn:
        conn.request("POST", "/alerts", json.dumps(alert), {"Content-Type": "application/json"})
        require(conn.getresponse().status == 204, "Receiver did not accept the alert")
    require(len(receiver.alerts) == 1 and receiver.alerts[0][1] == alert, "Alert payload did not arrive exactly once")
    return first_failure, receiver.alerts[0][0], alert


def verify(cli, source, target, *flags):
    require(json.loads(cli("reconcile", *flags, source, target))["matches"], "Maintenance reconciliation failed")


def run(run_dir, previous, library, receiver, pdf):
    from inbox.monitor import Monitor
    from inbox.standards_review import GUT_TESTING_SOURCE_ID
    from inbox.store import Store
    from inbox.test_standard_review import GUT_TESTING_FIXTURE

    def cli(*args):
        return python(ROOT, "maintenance", *args)

    old, before, upgraded, backup, restored = (run_dir / f"{name}.sqlite3" for name in
                                               ("old", "before", "upgraded", "backup", "restored"))
    with listener(ROOT, run_dir / "empty.sqlite3", 0, 0) as (_, port):
        page(port, "/", "Research Radar")
    work = int(python(previous, "seed", old, library.server_port))
    with listener(previous, old, 0, library.server_port) as (_, port):
        page(port, "/?topic=2&filter=skipped", "Synthetic article 900000000")
    old_schema = snapshot(old)["schema"]
    cli("backup", old, before)
    cli("upgrade", before, upgraded)
    verify(cli, before, upgraded, "--upgrade")
    standard = Monitor(Store(upgraded)).run_standard(GUT_TESTING_SOURCE_ID, replay_fetch=GUT_TESTING_FIXTURE.read_bytes)
    require(standard["state"] == "baseline", "Synthetic standards check did not produce a baseline")

    with listener(ROOT, upgraded, 0, library.server_port) as (process, port):
        form_page = business_view(port, work, pdf)
        csrf = re.search(r'name="csrf" value="([^"]+)"', form_page)[1]
        backup_started = stamp()
        cli("backup", upgraded, backup)
        backup_completed = stamp()
        baseline = snapshot(backup)
        require(baseline["work_count"] == 1 and baseline["schema"] != old_schema, "Unexpected seed or schema")
        require(baseline["membership"] == [[1, work, "included"], [2, work, "skipped"]], "Seed decisions differ")
        require(baseline["binding"] and baseline["binding"][0][2], "Missing saved attachment")
        require(baseline == snapshot(upgraded), "Backup did not capture the quiescent state")
        code, _, _ = http(port, "/decision", {"topic": 2, "work": work, "decision": "included", "csrf": csrf})
        require(code == 303, "Post-backup decision was not accepted")
        write_ack = stamp()
        live = snapshot(upgraded)
        require(live["membership"] == [[1, work, "included"], [2, work, "included"]], "Decision did not persist")
        require(live["events"] == baseline["events"] + [[2, work, "included"]], "Unexpected decision history")
        page(port, "/?topic=2&filter=included", "Synthetic article 900000000")
        fault = stamp()
        process.kill()
        require(process.wait(timeout=3) == -9, "Expected SIGKILL to stop the rehearsal process")
        first_failure, acknowledged, alert = raise_alert(port, receiver)

    cli("restore", backup, restored)
    verify(cli, backup, restored)
    with listener(ROOT, restored, port, library.server_port) as (_, recovered_port):
        require(recovered_port == port, "Recovery moved to a different port")
        page(port, "/", "Research Radar")
        accessible = stamp()
        business_view(port, work, pdf)
        require(snapshot(restored) == baseline, "Recovered data differs from the backup snapshot")
        require(snapshot(upgraded) == live, "Failed copy no longer shows the committed post-backup decision")
        verified = stamp()

    return {
        "environment": {"python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version},
        "old_commit": PREVIOUS, "old_schema": old_schema, "recovered_schema": baseline["schema"],
        "fresh_deploy_http": 200, "old_deploy_http": 200, "upgrade_reconciled": True,
        "gut_testing_directory_replay": standard["state"],
        "backup_started_utc": backup_started[0], "backup_completed_utc": backup_completed[0],
        "post_backup_decision_ack_utc": write_ack[0], "sigkill_issued_utc": fault[0],
        "first_failed_probe_utc": first_failure[0], "alert_received_utc": acknowledged[0],
        "alert": alert, "recovery_http_200_utc": accessible[0], "business_verified_utc": verified[0],
        "alert_latency_seconds": elapsed(fault, acknowledged),
        "http_recovery_seconds": elapsed(fault, accessible), "verified_recovery_seconds": elapsed(fault, verified),
        "loss_window_seconds_range": [elapsed(backup_completed, fault), elapsed(backup_started, fault)],
        "restore_reconciled": True, "state_recovered": baseline, "state_at_fault": live,
        "post_backup_decisions_absent_after_restore": 1,
        "pdf_sha256": hashlib.sha256(pdf).hexdigest(),
    }


def main():
    from inbox.test_zotero import PDF, FixtureLibrary, run_server

    require(len(sys.argv) == 1, "This rehearsal does not take a database path or a port")
    with TemporaryDirectory(prefix="rr-102-rehearsal-") as name, ExitStack() as stack:
        directory = Path(name)
        previous = directory / "previous"
        previous.mkdir()
        head = subprocess.check_output(("git", "rev-parse", "HEAD"), cwd=ROOT, text=True).strip()
        archive = subprocess.check_output(("git", "archive", PREVIOUS), cwd=ROOT)
        subprocess.run(("tar", "-xf", "-", "-C", previous), input=archive, check=True)
        sys.addaudithook(loopback_only)
        library = FixtureLibrary()
        library.parent()
        library.attachment()
        stack.callback(run_server(library))
        receiver = HTTPServer(("127.0.0.1", 0), AlertReceiver)
        receiver.alerts = []
        thread = Thread(target=receiver.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        stack.callback(thread.join, 3)
        stack.callback(receiver.server_close)
        stack.callback(receiver.shutdown)
        receipt = {"checkout_commit": head, **run(directory, previous, library, receiver, PDF)}
        require(all(method == "GET" for method, _ in library.calls), "Zotero fixture received a write")
        print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
