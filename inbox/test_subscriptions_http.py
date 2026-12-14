"""Exercise the real subscription routes on isolated loopback servers."""

import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

from .__main__ import InboxServer
from .store import Store
from .subscriptions import snapshot
from .test_citations import FakeCitations, record
from .test_inbox import Provider
from .test_subscriptions import FORM, TOPIC
from .test_zotero import run_server
from .worker import Worker, collect, collect_citations


class SubscriptionHTTP(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "test.sqlite3")
        for tid in (1, 2):
            target = self.store.for_topic(tid)
            target.save(dict(TOPIC, name=f"Fixture {tid}"))
            provider = Provider(2)
            provider.ids = ["900000003", f"90000000{tid}"]
            target.enqueue("backfill")
            collect(target, provider, target.claim())
        self.owner = InboxServer(0, self.store, Worker(self.store, None, 0, offline=True))
        self.reader = InboxServer(0, Store(self.store.path, read_only=True), None, read_only_topic=2)
        for server in (self.owner, self.reader):
            self.addCleanup(run_server(server))

    def request(self, server, path="/subscriptions", data=None, status=200):
        with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as client:
            client.request("POST" if data else "GET", path, urlencode(data, doseq=True) if data else None,
                           {"Content-Type": "application/x-www-form-urlencoded"})
            with client.getresponse() as response:
                self.assertEqual(response.status, status)
                if path == "/subscriptions" and status == 200:
                    self.assertEqual(response.getheader("Cache-Control"), "no-store")
                if path == "/subscriptions/journal" and status == 303:
                    self.assertEqual(response.getheader("Location"), "/subscriptions")
                return response.read().decode()

    def test_authorized_results_and_revocation(self):
        self.assertIn('href="/subscriptions"', self.request(self.owner, "/"))
        page = self.request(self.owner).split("</section>")[0]
        self.assertIn("去重新增 3 篇", page)
        self.assertEqual(page.count("<li>"), 3)
        self.assertEqual(page.count("#run-"), 4)
        self.request(self.owner, "/subscriptions/journal", dict(FORM, csrf=self.owner.token), 303)
        page = self.request(self.reader)
        for hidden in ("Fixture 1", "Fixture Journal", "<form", "#settings", "topic=1"):
            self.assertNotIn(hidden, page)
        self.assertIn("Fixture 2", page)
        self.assertIn("去重新增 2 篇", page)
        self.request(self.reader, "/subscriptions?topic=1", status=404)
        self.request(self.reader, "/monitoring/journal-window?day=2020-01-01", status=404)
        detail = "/?topic=2&scope=history"
        self.assertIn('id="run-2"', self.request(self.reader, detail))
        with self.store.connection(write=True) as db:
            db.execute("UPDATE work SET reader_merge_review=1")
        self.assertNotIn("<li>", self.request(self.reader))
        self.assertNotIn('id="work-', self.request(self.reader, detail))

    def test_journal_forms(self):
        path = "/subscriptions/journal"
        form = dict(FORM, csrf=self.owner.token)
        self.request(self.reader, path, form, 403)
        self.request(self.owner, path, dict(form, csrf="invalid"), 403)
        self.request(self.owner, path, dict(form, action=["register", "pause"]), 400)
        self.request(self.owner, path, dict(form, kind="wechat"), 400)
        self.assertNotIn("Fixture Journal", self.request(self.owner))
        self.request(self.owner, path, form, 303)
        self.assertIn('role="alert"', self.request(self.owner, path, form, 400))
        pause = dict(action="pause", expected_revision=1, source_id="journal-12345679", csrf=self.owner.token)
        self.request(self.owner, path, pause, 303)
        self.request(self.owner, path, pause, 400)
        self.assertIn("恢复 Fixture Journal", self.request(self.owner))
        self.request(self.owner, path, dict(pause, action="resume", expected_revision=2), 303)
        self.assertIn("暂停 Fixture Journal", self.request(self.owner))
        self.assertFalse(self.owner.worker.wake.is_set())

    def test_tracking_revision_survives_restart_and_rejects_old_form(self):
        form = dict(csrf=self.owner.token, topic=2, version=2)
        self.request(self.owner, "/seed", dict(form, pmid="910000001", title="Key paper",
                                               reason="Fixture", direction="Test"), 303)
        path = "/seed-tracking"
        start = dict(form, seed_id=1, tracking=1, tracking_reason="Original", tracking_revision=0)
        self.request(self.owner, path, dict(start, topic=1, version=1), 400)
        self.request(self.owner, path, start, 303)
        self.request(self.owner, path, dict(start, tracking_revision=1, tracking=0), 303)
        self.request(self.owner, path, start, 400)
        seed, = Store(self.store.path).for_topic(2).seeds()
        self.assertEqual((seed["tracking"], seed["tracking_revision"]), (0, 2))
        self.assertIn("已暂停", self.request(self.reader))

    def tracking_fixture(self, *, include_stopped=False):
        topic = self.store.for_topic(2)
        for n in range(1, 3 if include_stopped else 2):
            topic.add_seed(dict(pmid=f"91000000{n}", title=f"Seed {n}", direction="forward",
                                reason="Synthetic", tracking=int(n == 1), tracking_reason="Fixture"))
        topic.schedule_tracking(10, now=100)
        self.check_seed(topic, 110)
        return topic, self.reader.store.for_topic(2)

    def check_seed(self, topic, tick):
        topic.schedule_tracking(10, now=tick)
        client = FakeCitations()
        hit = record("europepmc", "MED:a", pmid="900000009", title="Restricted paper")
        client.add("910000001", "europepmc", "forward", [dict(records=[hit], total=1)])
        collect_citations(topic, client, topic.claim_citation())

    def test_path_integrity_is_separate_from_reader_visibility(self):
        owner, reader = self.tracking_fixture()
        self.assertEqual(snapshot(reader)["new_count"], 3)
        with owner.connection(write=True) as db:
            db.execute("UPDATE work SET reader_merge_review=1 WHERE id IN (SELECT work_id FROM citation_path)")
        self.assertNotIn("Restricted paper", self.request(self.reader))
        self.assertEqual(snapshot(reader)["rows"][1]["items"], [])
        self.assertEqual(snapshot(reader)["rows"][1]["new_count"], 0)
        with owner.connection(write=True) as db:
            db.execute("UPDATE work SET reader_merge_review=0")
            db.execute("DELETE FROM citation_path WHERE run_id=1")
        for store in (owner, reader):
            model = snapshot(store)
            seed = next(row for row in model["rows"] if row["kind"] == "seed")
            self.assertEqual(seed["status"], "partial")
            self.assertIsNone(seed["new_count"])
            self.assertIsNone(model["new_count"])
        self.assertNotIn("最近成功新增 0 篇", self.request(self.reader))

    def test_missing_tasks_keep_previous_success_only_for_participants(self):
        owner, reader = self.tracking_fixture(include_stopped=True)
        self.check_seed(owner, 120)
        with owner.connection(write=True) as db:
            db.execute("DELETE FROM citation_task WHERE run_id=2")
            db.execute("DELETE FROM citation_path WHERE run_id=2")
            db.execute("UPDATE citation_run SET started_at='2026-01-01T00:00:00.476Z'")
            db.execute("UPDATE citation_task SET finished_at='2026-01-01 00:00:00'")
        for store in (owner, reader):
            first, stopped = [r for r in snapshot(store)["rows"] if r["kind"] == "seed"]
            self.assertEqual(first["status"], "unknown")
            self.assertEqual(first["latest_attempt"]["id"], 2)
            self.assertIsNone(first["latest_attempt"]["finished_at"])
            self.assertEqual(first["last_success"]["id"], 1)
            self.assertEqual(first["new_count"], 1)
            self.assertEqual(stopped["status"], "never_run")

    def test_path_alone_proves_participation(self):
        owner, reader = self.tracking_fixture()
        with owner.connection(write=True) as db:
            db.execute("DELETE FROM citation_task")
            db.execute("DELETE FROM citation_staging")
        for store in (owner, reader):
            first = next(r for r in snapshot(store)["rows"] if r["kind"] == "seed")
            self.assertEqual(first["status"], "unknown")
            self.assertIsNone(first["new_count"])

    def test_seed_times_use_task_finish_and_common_precision(self):
        owner, reader = self.tracking_fixture()
        with owner.connection(write=True) as db:
            db.execute("""UPDATE citation_run SET started_at='2026-01-01T00:00:00.476Z',
                          finished_at='2026-01-01T00:01:00.492Z'""")
            db.execute("UPDATE citation_task SET finished_at='2026-01-01 00:00:00'")
        for store in (owner, reader):
            first = next(r for r in snapshot(store)["rows"] if r["kind"] == "seed")
            item = first["latest_attempt"]
            self.assertEqual(item["started_at"], "2026-01-01T00:00:00+00:00")
            self.assertEqual(item["finished_at"], item["started_at"])
