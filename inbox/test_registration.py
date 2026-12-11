"""#68 acceptance: public synthetic fixtures, private temporary SQLite files."""

import json
import sqlite3
import shutil
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Thread
from time import monotonic, sleep
from urllib.parse import urlencode

from .__main__ import InboxServer
from .maintenance import copy_database, reconcile, status
from .monitor import Monitor
from .monitor_cli import serve_mcp
from .store import Store
from .test_inbox import Provider
from .test_triage import Model
from .test_zotero import FixtureLibrary, LoopbackAPI, PDF, run_server
from .test_citations import FakeCitations
from .zotero import ZoteroSync
from .worker import Worker, collect

CONFIG = dict(name="Synthetic third topic", scope="Synthetic observations",
              criteria="Synthetic trial", query="fixture-c",
              start="2025-01-01", end="2025-01-02")
KEY = "fixture-c-registration"


class RegistrationTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "inbox.sqlite3"
        self.store = Store(self.path)
        for i in (1, 2):
            self.store.for_topic(i).save(dict(CONFIG, name=f"Synthetic legacy {i}", query=f"fixture-{i}"))

    def mcp(self, tool_name, **arguments):
        frames = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": tool_name, "arguments": arguments}},
        ]
        process = subprocess.run(
            [sys.executable, "-m", "inbox.monitor_cli", "--db", str(self.path), "mcp"],
            input="\n".join(map(json.dumps, frames)), text=True, capture_output=True, check=True, timeout=15)
        self.assertEqual(process.stderr, "")
        result = json.loads(process.stdout.splitlines()[1])["result"]
        return result["isError"], json.loads(result["content"][0]["text"])

    def register(self):
        error, receipt = self.mcp("topic_register", request_key=KEY, **CONFIG)
        self.assertFalse(error, receipt)
        self.assertEqual(receipt["topic_id"], 3)
        return receipt

    def finish(self, scope, provider):
        topic = self.store.for_topic(scope)
        run = topic.enqueue("backfill")
        collect(self.store, provider, self.store.claim(topic_id=scope))
        return run

    def server(self, scope=None, library=None):
        store = self.store if scope is None else Store(self.path, read_only=True)
        worker = Worker(store, None, 0, offline=True) if scope is None else None
        sync = ZoteroSync(store, LoopbackAPI(library.base, library_type="user")) if library else None
        server = InboxServer(0, store, worker, zotero=sync, read_only_topic=scope)
        self.addCleanup(run_server(server))
        return server

    @staticmethod
    def request(server, path, data=None):
        with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as client:
            client.request("GET" if data is None else "POST", path, body=data,
                           headers={"Content-Type": "application/x-www-form-urlencoded"})
            with client.getresponse() as response:
                return response.status, response.read().decode()

    def test_registration_replay_concurrent_and_revision(self):
        barrier = Barrier(4)

        def request(_):
            barrier.wait(timeout=5)
            return self.mcp("topic_register", request_key=KEY, **CONFIG)

        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(request, range(4)))
        self.assertEqual(responses, [(False, {"topic_id": 3, "version": 3})] * 4)
        self.assertEqual(self.store.topic_ids(), (1, 2, 3))
        self.assertTrue(self.mcp("topic_register", request_key=KEY, **dict(CONFIG, query="different"))[0])
        self.assertTrue(self.mcp("topic_register", request_key="invalid", **dict(CONFIG, start="not a date"))[0])
        self.assertTrue(self.mcp("topic_register", request_key="invalid", **dict(CONFIG, query=123))[0])
        self.assertEqual(self.store.topic_ids(), (1, 2, 3))
        old = self.finish(3, Provider())
        updated = dict(CONFIG, query="fixture-c-revised")
        self.assertEqual(self.mcp("topic_revise", topic_id=3, expected_version=3, **updated),
                         (False, {"topic_id": 3, "version": 4}))
        new = self.finish(3, Provider())
        self.assertTrue(self.mcp("topic_revise", topic_id=3, expected_version=3, **CONFIG)[0])
        self.assertTrue(self.mcp("topic_revise", topic_id=3, expected_version=True, **CONFIG)[0])
        self.assertEqual(self.register()["version"], 3)
        error, history = self.mcp("topic_read", topic_id=3)
        self.assertFalse(error)
        self.assertEqual([(r["version"], r["query"]) for r in history[0]["history"]],
                         [(4, updated["query"]), (3, CONFIG["query"])])
        with self.store.connection() as db:
            self.assertEqual([tuple(r) for r in db.execute("SELECT id,version FROM run ORDER BY id")],
                             [(old, 3), (new, 4)])
            self.assertEqual([tuple(r) for r in db.execute("SELECT version,end FROM checkpoint ORDER BY version")],
                             [(3, "2025-01-03"), (4, "2025-01-03")])

    def test_shared_membership_reader_permissions_and_analysis(self):
        self.finish(1, Provider())
        different = Provider()
        different.ids = ["900000009"]
        self.finish(2, different)
        library = FixtureLibrary()
        self.addCleanup(run_server(library))
        owner, reader_a, reader_b = self.server(library=library), self.server(1, library), self.server(2, library)
        for reader in (reader_a, reader_b):
            with self.assertRaises(ValueError):
                serve_mcp(Monitor(reader.store))
        receipt = self.register()
        code, page = self.request(owner, "/?topic=3")
        self.assertEqual(code, 200)
        self.assertIn(CONFIG["name"], page)
        self.assertIn("尚未成功检查", page)
        self.assertIn("尚未完成回溯", page)
        run = self.finish(3, Provider(2))
        shared, unique = (self.store.work_id(pmid) for pmid in Provider(2).ids)
        self.assertEqual(self.store.overview()[0], 3)
        self.assertEqual([row["total"] for row in self.store.overview()[1]], [1, 1, 2])
        third = self.store.for_topic(3)
        self.store.decide(shared, "included")
        third.decide(shared, "included")
        third.decide(unique, "included")
        with third.connection(write=True) as db:
            for work, pmid, item, attachment in (
                    (shared, Provider(2).ids[0], "SHARED22", "SHPDF222"),
                    (unique, Provider(2).ids[1], "UNIQUE22", "UNPDF222")):
                library.parent(key=item, pmid=pmid, doi=None)
                library.attachment(key=attachment, parentItem=item)
                db.execute("""INSERT INTO zotero_sync(work_id,library,state,item_key,attachment_key,pmid)
                              VALUES (?,'users/42','ready',?,?,?)""", (work, item, attachment, pmid))
            self.assertEqual(tuple(db.execute("SELECT version,start,end,state FROM run WHERE id=?", (run,)).fetchone()),
                             (receipt["version"], "2025-01-01", "2025-01-03", "complete"))
        self.store.decide(shared, "skipped")
        self.assertEqual(self.store.view("all")[1]["skipped"], 1)
        self.assertEqual(third.view("all")[1]["included"], 2)
        self.assertIsNone(self.store.zotero_open_binding(shared, "users/42", pdf=True, topic_id=1))
        self.assertEqual(third.zotero_open_binding(shared, "users/42", pdf=True, topic_id=3)["attachment_key"], "SHPDF222")
        self.assertEqual(status(self.path, topic_id=3)["works"], 2)
        for reader in (reader_a, reader_b):
            code, page = self.request(reader, "/")
            self.assertEqual(code, 200)
            self.assertNotIn(CONFIG["name"], page)
            for path in ("/?topic=3", "/catalog?topic=3", "/analysis?topic=3",
                         "/recommendations", "/monitoring", "/monitoring/zotero", "/mcp"):
                self.assertEqual(self.request(reader, path)[0], 404)
            self.assertEqual(self.request(reader, "/topic", "topic=3")[0], 403)
            self.assertEqual(self.request(reader, f"/fulltext/{unique}")[0], 404)
        self.assertIn(CONFIG["name"], self.request(owner, "/?topic=3")[1])
        self.assertIn(f"#ref-{unique}", self.request(owner, "/analysis?topic=3")[1])
        self.assertIn("课题 3", self.request(owner, "/monitoring/zotero")[1])
        cli = [sys.executable, "-m", "inbox.analysis", "--db", str(self.path), "--topic", "3"]
        input_id = subprocess.check_output(cli + ["freeze", "--library", "users/42"], text=True).strip()
        for mode in ("type", "source"):
            output = json.loads(subprocess.check_output(cli + ["deliver", input_id, mode], text=True))
            self.assertEqual(output["result"]["topic_id"], 3)
            self.assertEqual({r["work_id"] for r in output["result"]["references"]}, {shared, unique})
        if shutil.which("pdfinfo"):
            reader_c = self.server(3, library)
            self.assertEqual(self.request(owner, f"/fulltext/{shared}"), (200, PDF.decode()))
            self.assertEqual(self.request(reader_c, f"/fulltext/{shared}"), (200, PDF.decode()))
            self.assertEqual(self.request(reader_a, f"/fulltext/{shared}")[0], 404)
        # Manual owner edits are still subject to expected-version checks.
        form = urlencode(dict(CONFIG, topic=3, csrf=owner.token, version=receipt["version"], name="Edited fixture"))
        self.assertEqual(self.request(owner, "/topic", form)[0], 303)
        self.assertEqual(self.request(owner, "/topic", form)[0], 400)

    def test_running_worker_discovers_third_topic_and_rotates(self):
        for scope in (1, 2):
            self.finish(scope, Provider(5))
        entered = Event()
        release = Event()
        calls = []

        class TopicModel(Model):
            def screen(self, topic, title):
                calls.append(topic["topic_id"])
                if len(calls) == 1:
                    entered.set()
                    if not release.wait(10):
                        raise RuntimeError("fixture timed out")
                return super().screen(topic, title)

        worker = Worker(self.store, None, 0, model=TopicModel(), offline=True)
        thread = Thread(target=worker.run, daemon=True)
        thread.start()
        try:
            self.assertTrue(entered.wait(5))
            self.register()
            self.finish(3, Provider(5))
            release.set()
            deadline = monotonic() + 10
            while len(calls) < 15 and monotonic() < deadline:
                sleep(.02)
            self.assertEqual(calls[:6], [1, 2, 3, 1, 2, 3])
            self.assertEqual(len(calls), 15)
        finally:
            release.set()
            worker.stop.set()
            worker.wake.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_running_worker_discovers_third_topic_for_periodic_collection(self):
        # A running worker starts with only A/B, then detects C and its first
        # manual backfill, scheduling incrementals from the committed waterline.
        for scope in (1, 2):
            self.finish(scope, Provider())
        worker = Worker(self.store, Provider(), .1, FakeCitations(), tracking_interval=60)
        thread = Thread(target=worker.run, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 5
            while not status(self.path, topic_id=1)["tracking"]["persisted_schedule"] and monotonic() < deadline:
                sleep(.02)
            self.assertIsNotNone(status(self.path, topic_id=1)["tracking"]["persisted_schedule"])
            self.register()
            third = self.store.for_topic(3)
            third.enqueue("backfill")
            deadline = monotonic() + 10
            while monotonic() < deadline:
                with self.store.connection() as db:
                    runs = [tuple(r) for r in db.execute("""SELECT kind,state FROM run JOIN topic USING(version)
                                                            WHERE topic_id=3 ORDER BY run.id""")]
                    scheduled = db.execute("SELECT 1 FROM citation_schedule WHERE id=3").fetchone()
                if runs == [("backfill", "complete"), ("incremental", "complete")] and scheduled:
                    break
                sleep(.02)
            self.assertEqual(runs, [("backfill", "complete"), ("incremental", "complete")])
            self.assertIsNotNone(scheduled)
        finally:
            worker.stop.set()
            worker.wake.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_upgrade_copy_with_old_topic_constraints(self):
        # Construct a real v29-shaped schema using the unchanged pre-v30 DDL.
        self.finish(1, Provider())
        self.finish(2, Provider(2))
        self.store.decide(self.store.work_id(Provider().ids[0]), "included")
        with closing(sqlite3.connect(self.path)) as db, db:
            for view, in db.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall()[::-1]:
                db.execute(f"DROP VIEW {view}")
            for table, column in (("topic", "topic_id"), ("reading_event", "topic_id"),
                                  ("topic_work", "topic_id"), ("citation_schedule", "id")):
                ddl = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
                indexes = [r[0] for r in db.execute("SELECT sql FROM sqlite_master WHERE tbl_name=? AND type='index' AND sql IS NOT NULL", (table,))]
                ddl = ddl.replace("REFERENCES topic_identity(id)", f"CHECK ({column} IN (1, 2))")
                db.execute(ddl.replace(f'CREATE TABLE "{table}"', f"CREATE TABLE {table}_fixture", 1))
                db.execute(f"INSERT INTO {table}_fixture SELECT * FROM {table}")
                db.execute(f"DROP TABLE {table}")
                db.execute(f"ALTER TABLE {table}_fixture RENAME TO {table}")
                for index in indexes:
                    db.execute(index)
            db.execute("DROP TABLE topic_registration")
            db.execute("DROP TABLE topic_identity")
            db.execute("PRAGMA user_version=29")
        target = self.path.with_name("upgraded.sqlite3")
        self.assertTrue(copy_database(self.path, target, upgrade=True)["matches"])
        upgraded = Store(target)
        self.assertEqual(upgraded.topic_ids(), (1, 2))
        self.assertTrue(reconcile(self.path, target, upgrade=True)["matches"])
        self.path = target
        self.assertEqual(self.register(), self.register())
        again = self.path.with_name("again.sqlite3")
        self.assertTrue(copy_database(target, again, upgrade=True)["matches"])
        self.assertEqual(Store(again).register_topic(KEY, CONFIG)["topic_id"], 3)
