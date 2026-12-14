"""Offline subscription-centre contracts with isolated synthetic receipts."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import Mock

from tests.test_monitor import RULES, record as paper
from .evidence.issue139_trial import TrialHandler
from .monitor import Monitor
from .store import Store
from .subscriptions import snapshot, update_journal
from .test_citations import FakeCitations, record
from .test_inbox import Provider
from .worker import collect, collect_citations

FORM = dict(action="register", name="Fixture Journal", issn="12345679", start="2020-01-01",
            expected_revision="0")
TOPIC = dict(name="Alpha", query="fixture", scope="Synthetic", criteria="Test", start="2020-01-01",
             end="2020-01-02")


class Subscriptions(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / "synthetic.db")
        self.monitor = Monitor(self.store)

    def rows(self, **kwargs):
        return snapshot(self.store, **kwargs)["rows"]

    def backfill(self, store, ids):
        store.save(dict(TOPIC, name="Alpha" if store.topic_id == 1 else "Bravo"))
        provider = Provider(len(ids))
        provider.ids = ids
        store.enqueue("backfill")
        collect(store, provider, store.claim())

    def test_scoped_union_and_fresh_permissions(self):
        for tid in (1, 2):
            self.backfill(self.store.for_topic(tid), ["900000003", f"90000000{tid}"])
        model = snapshot(self.store)
        self.assertEqual(model["new_count"], 3)
        self.assertEqual(sorted(len(i["sources"]) for i in model["items"]), [1, 1, 2])
        update_journal(self.store, FORM)
        reader = Store(self.store.path, read_only=True).for_topic(2)
        with reader.connection() as db:
            before = list(db.iterdump())
        restricted = snapshot(reader, offline=False, interval=5)
        self.assertEqual(restricted["new_count"], 2)
        row, = restricted["rows"]
        self.assertEqual(row["topic_id"], 2)
        self.assertIsNone(row["manage_url"])
        for hidden in ("Alpha", "900000001", "Fixture Journal"):
            self.assertNotIn(hidden, str(restricted))
        with self.assertRaises(PermissionError):
            update_journal(reader, FORM)
        with reader.connection() as db:
            self.assertEqual(before, list(db.iterdump()))
        with self.store.connection(write=True) as db:
            db.execute("UPDATE work SET reader_merge_review=1")
        self.assertFalse(snapshot(reader)["items"])

    def test_topic_failure_recovery_and_revision(self):
        self.store.save(TOPIC)
        self.assertEqual(self.rows()[0]["status"], "never_run")
        self.backfill(self.store, ["900000001"])
        self.assertEqual(self.rows(offline=False, interval=30)[0]["schedule"]["interval_seconds"], 30)
        failed = self.store.enqueue("backfill")
        self.store.claim()
        self.store.fail(failed, "private detail")
        row, = self.rows()
        self.assertEqual((row["status"], row["new_count"]), ("failed", 1))
        self.assertEqual(row["latest_attempt"]["id"], failed)
        self.assertNotIn("private", str(row))
        self.assertIsNone(row["schedule"]["interval_seconds"])
        self.store.retry(failed)
        collect(self.store, Provider(0), self.store.claim())
        row, = self.rows()
        self.assertEqual((row["status"], row["new_count"]), ("success", 0))
        self.store.save(dict(TOPIC, query="updated"))
        self.assertEqual(self.rows()[0]["status"], "never_run")

    def test_missing_discovery_is_not_zero(self):
        for _ in range(2):
            self.backfill(self.store, ["900000001"])
        with self.store.connection(write=True) as db:
            db.execute("DELETE FROM discovery WHERE run_id=2")
        self.assertIsNone(self.rows()[0]["new_count"])

        reader = Store(self.store.path, read_only=True)
        self.assertIsNone(snapshot(reader)["new_count"])

    def test_trial_denies_management_before_dispatch(self):
        for path in ("/subscriptions/journal", "/topic", "/seed", "/seed-tracking"):
            request = Mock(path=path)
            TrialHandler.do_POST(request)
            request.send_error.assert_called_once_with(403)

    def test_version_and_topic_boundaries(self):
        version = self.store.save(TOPIC)
        seed = self.store.add_seed(dict(pmid="910000001", title="Fixture", direction="forward", reason="Test"))
        other = self.store.for_topic(2)
        other_version = other.save(dict(TOPIC, name="Bravo"))
        with self.assertRaises(ValueError):
            other.set_tracking(seed, other_version, True, "Wrong topic")
        self.store.save(dict(TOPIC, name="Changed"), expected_version=version)
        with self.assertRaises(ValueError):
            self.store.set_tracking(seed, version, True, "Outdated")
        with self.assertRaises(ValueError):
            self.store.save(TOPIC, expected_version=version)
        self.assertFalse(self.rows()[1]["enabled"])

    def test_validation_and_stale_forms(self):
        for bad in (dict(issn="1234-5678"), dict(issn="garbage"), dict(start="2020-02-31"),
                    dict(kind="wechat"), dict(expected_revision=True), dict(name=" ")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                update_journal(self.store, dict(FORM, **bad))
        self.assertFalse(self.rows())
        source = update_journal(self.store, dict(FORM, issn="2434-561x"))
        self.assertEqual(source["locator"], "2434-561X")
        with self.assertRaises(ValueError):
            update_journal(self.store, dict(FORM, issn="2434561X"))
        self.monitor.save_source(id="other", kind="wechat", name="Unrelated", locator="fixture",
                                 start=FORM["start"], expected_revision=0)
        pause = dict(action="pause", source_id="other", expected_revision="1")
        with self.assertRaises(ValueError):
            update_journal(self.store, pause)
        self.assertEqual(len(self.rows()), 1)
        pause["source_id"] = source["id"]
        update_journal(self.store, pause)
        with self.assertRaises(ValueError):
            update_journal(self.store, dict(pause, action="resume"))
        self.assertFalse(self.rows()[0]["enabled"])

    def test_concurrent_register_and_pause(self):
        def write():
            barrier.wait(timeout=5)
            try:
                return update_journal(self.store, form)
            except ValueError:
                return None

        form = FORM
        with ThreadPoolExecutor(2) as pool:
            for revision in (1, 2):
                barrier = Barrier(2)
                futures = [pool.submit(write) for _ in range(2)]
                winner, = filter(None, [f.result() for f in futures])
                self.assertEqual(winner["revision"], revision)
                form = dict(action="pause", source_id=winner["id"], expected_revision="1")
        self.assertFalse(self.rows()[0]["enabled"])

    def test_journal_watermark_repeat_failure_and_gap(self):
        self.backfill(self.store, ["900000001"])
        self.store.decide(self.store.work_id("900000001"), "included")
        source = update_journal(self.store, FORM)["id"]
        self.monitor.save_profile(name="Fixture", rules=RULES, expected_version=0)
        calls = []

        def fetch(_, start, end):
            calls.append(start)
            return [paper(pmid="900000001")]

        self.monitor.run_source(source, fetch=fetch)
        model = snapshot(self.store)
        self.assertEqual(model["new_count"], 1)
        self.assertEqual(len(model["items"][0]["sources"]), 2)
        update_journal(self.store, dict(action="pause", source_id=source, expected_revision="1"))
        with self.assertRaises(ValueError):
            self.monitor.run_source(source, fetch=fetch)
        self.assertEqual(self.rows()[-1]["new_count"], 1)
        update_journal(self.store, dict(action="resume", source_id=source, expected_revision="2"))
        self.monitor.run_source(source, fetch=lambda *_: [paper(), paper()])
        row = self.rows()[-1]
        self.assertEqual((row["status"], row["new_count"]), ("failed", 1))
        self.monitor.run_source(source, fetch=fetch)
        self.assertEqual(calls, ["2020-01-01", "2020-01-02"])
        self.assertEqual(self.rows()[-1]["new_count"], 0)
        with self.store.connection(write=True) as db:
            self.assertEqual(db.execute("SELECT decision FROM topic_work").fetchone()[0], "included")
            db.execute("DELETE FROM monitor_run_item WHERE run_id=1")
        row = self.rows()[-1]
        self.assertEqual(row["status"], "partial")
        self.assertIsNone(row["new_count"])

    def test_missing_latest_window_is_not_zero(self):
        source = update_journal(self.store, FORM)["id"]
        self.monitor.save_profile(name="Fixture", rules=RULES, expected_version=0)
        for _ in range(2):
            self.monitor.run_source(source, fetch=lambda *_: [])
        self.assertEqual(self.rows()[0]["new_count"], 0)
        with self.store.connection(write=True) as db:
            db.execute("DELETE FROM monitor_run WHERE id=2")
        row, = self.rows()
        self.assertEqual(row["status"], "partial")
        self.assertIsNone(row["new_count"])

    def test_seed_roster_partial_and_stopped(self):
        version = self.store.save(TOPIC)
        for i in range(1, 4):
            self.store.add_seed(dict(pmid=f"91000000{i}", title=f"Seed {i}", direction="forward",
                                     reason="Synthetic", tracking=int(i != 3), tracking_reason="Fixture"))
        self.store.schedule_tracking(10, now=100)
        self.store.schedule_tracking(10, now=110)
        fake = FakeCitations()
        for i in (1, 2):
            fake.add(f"91000000{i}", "europepmc", "forward", [
                dict(records=[record("europepmc", "MED:a", pmid="900000001")], total=1, degraded=i == 2)])
        collect_citations(self.store, fake, self.store.claim_citation())
        _, first, second, third = self.rows(offline=False, tracking_interval=10)
        self.assertEqual((first["status"], first["new_count"]), ("success", 1))
        self.assertEqual(first["schedule"]["next_due"], "1970-01-01T00:02:00+00:00")
        self.assertIsNotNone(first["latest_attempt"]["started_at"])
        self.assertIsNone(self.rows(offline=False, tracking_interval=20)[1]["schedule"]["next_due"])
        self.assertEqual(snapshot(Store(self.store.path, read_only=True))["rows"][1]["new_count"], 1)
        self.assertEqual(second["status"], "partial")
        self.assertIsNone(second["new_count"])
        self.assertEqual(third["status"], "never_run")
        self.assertIsNone(third["schedule"]["next_due"])
        self.store.set_tracking(first["id"], version, False)
        self.store.schedule_tracking(10, now=120)
        collect_citations(self.store, fake, self.store.claim_citation())
        _, first, second, third = self.rows(offline=False, tracking_interval=10)
        self.assertFalse(first["enabled"])
        self.assertIsNone(first["schedule"]["next_due"])
        self.assertEqual(first["latest_attempt"]["id"], 1)
        self.assertEqual(second["latest_attempt"]["id"], 2)
        with self.store.connection(write=True) as db:
            db.execute("DELETE FROM citation_task WHERE run_id=2 AND source='openalex'")
        self.assertEqual(self.rows()[2]["status"], "unknown")
