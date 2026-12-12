"""Synthetic receipt replay for #128. No live workers, publisher requests or alerts."""

import json
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from . import snapshot_freshness as snapshots, standards_review as standards
from .citations import CitationError
from .demo import DEMO
from .monitor import Monitor
from .run_status import run_status
from .store import Store
from .test_citations import FakeCitations, LEGACY, record
from .test_inbox import Provider
from .test_standard_review import BSI_FIXTURE, FIXTURE, GUT_TESTING_FIXTURE, fail_read
from .worker import collect, collect_citations

NOW = datetime(2026, 12, 13, tzinfo=UTC)
DAY = timedelta(days=1)
SECRET = "private-fixture"


def task(report, name, source=None):
    return next(row for row in report["tasks"] if row["task"] == name and
                (source is None or source == row["source"]))


class RunStatusTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.path = self.root / SECRET
        self.store = Store(self.path)
        self.store.save(dict(DEMO, query=SECRET))
        self.archive = self.root / "archive"
        self.archive.mkdir()
        self.check = self.root / "check.json"

    def report(self, topic=1, now=NOW, **kwargs):
        return run_status(self.path, topic=topic, now=now, **kwargs)

    def test_two_topics_shared_work_and_distinct_decisions(self):
        for topic_id, decision in ((1, "included"), (2, "skipped")):
            store = self.store.for_topic(topic_id)
            if topic_id == 2:
                store.save(dict(DEMO, query="second"))
            provider = Provider(2)
            provider.ids[1] = str(900000010 + topic_id)
            store.enqueue("backfill")
            collect(store, provider, store.claim())
            store.decide(store.work_id(provider.ids[0]), decision)
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM work").fetchone()[0], 3)
            self.assertEqual([tuple(row) for row in db.execute("""
                SELECT topic_id,decision FROM topic_work WHERE work_id IN
                (SELECT work_id FROM topic_work GROUP BY work_id HAVING count(*)=2) ORDER BY topic_id""")],
                [(1, "included"), (2, "skipped")])
        for topic_id in (1, 2):
            latest = task(self.report(topic_id), "topic")["latest_attempt"]
            self.assertEqual((latest["id"], latest["version"], latest["start"], latest["end"]),
                             (topic_id, topic_id, DEMO["start"], "2026-01-01"))
        self.assertEqual(task(self.report(999), "topic")["status"], "unknown")

    def test_failure_after_zero_success_and_retry_read_only_cli(self):
        self.assertEqual(task(self.report(), "topic")["status"], "never_run")
        self.store.enqueue("backfill")
        collect(self.store, Provider(0), self.store.claim())
        self.store.enqueue("backfill")
        run = self.store.claim()["id"]
        self.store.fail(run, f"timeout https://{SECRET}@example.invalid {self.path}")
        before = self.path.read_bytes()
        command = [sys.executable, "-m", "inbox.run_status", str(self.path), "--topic", "1", "--at", NOW.isoformat()]
        for _ in range(2):
            result = subprocess.run(command, check=True, text=True, capture_output=True)
            self.assertNotIn(SECRET, result.stdout + result.stderr)
            self.assertEqual(json.loads(result.stdout), self.report())
        self.assertEqual(before, self.path.read_bytes())
        row = task(self.report(), "topic")
        self.assertEqual((row["status"], row["reason"], row["latest_attempt"]["id"]), ("failed", "timeout", run))
        self.assertEqual(row["last_success"]["new_count"], 0)
        self.assertIsNone(row["overdue"])
        self.store.retry(run)
        collect(self.store, Provider(0), self.store.claim())
        row = task(self.report(), "topic")
        self.assertEqual((row["status"], row["last_success"]["id"]), ("success", run))

    def test_retry_older_topic_round(self):
        first = self.store.enqueue("backfill")
        self.store.fail(self.store.claim()["id"], "timeout")
        second = self.store.enqueue("backfill")
        collect(self.store, Provider(0), self.store.claim())
        self.store.retry(first)
        self.assertEqual(task(self.report(), "topic")["status"], "queued")
        self.store.fail(self.store.claim()["id"], "timeout")
        with self.store.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at=CASE WHEN id=? THEN '2026-12-12 11:00:00' "
                       "ELSE '2026-12-12 10:30:00' END", (first,))
        row = task(self.report(), "topic")
        self.assertEqual((row["status"], row["latest_attempt"]["id"], row["last_success"]["id"]),
                         ("failed", first, second))

    def citation_client(self):
        self.store.add_seed(dict(pmid="900000101", title="Synthetic", direction="Synthetic",
                                 reason="Fixture", tracking=1, tracking_reason="Fixture"))
        client = FakeCitations()
        client.add("900000101", "openalex", "forward", [])
        return client

    def manual(self, client):
        run = self.store.enqueue_citation()
        collect_citations(self.store, client, self.store.claim_citation())
        return run

    def test_retry_older_citation_round(self):
        client = self.citation_client()
        client.failures["openalex", "900000101", "forward"] = CitationError(SECRET, "http")
        first = self.manual(client)
        client.failures.clear()
        second = self.manual(client)
        self.store.retry_citation(first)
        self.assertEqual(task(self.report(), "citation")["status"], "queued")
        run = self.store.claim_citation()
        self.assertEqual(task(self.report(), "citation", "openalex")["status"], "running")
        client.failures["openalex", "900000101", "forward"] = CitationError(SECRET, "http")
        collect_citations(self.store, client, run)
        with self.store.connection(write=True) as db:
            db.execute("UPDATE citation_run SET finished_at=CASE WHEN id=? THEN '2026-12-12 11:00:00' "
                       "ELSE '2026-12-12T10:30:00.500Z' END", (first,))
        report = self.report()
        for source in ("all", "openalex"):
            row = task(report, "citation", source)
            self.assertEqual((row["status"], row["latest_attempt"]["id"], row["last_success"]["id"]),
                             ("partial", first, second))

    def test_missing_direction_and_missing_table(self):
        client = self.citation_client()
        first = self.manual(client)
        second = self.manual(client)
        with self.store.connection(write=True) as db:
            db.execute("DELETE FROM citation_task WHERE run_id=? AND source='openalex' "
                       "AND direction='backward'", (second,))
        report = self.report()
        for source in ("all", "openalex"):
            row = task(report, "citation", source)
            self.assertEqual((row["status"], row["reason"], row["last_success"]["id"]),
                             ("unknown", "missing_evidence", first))
        self.assertEqual(task(report, "citation", "europepmc")["last_success"]["id"], second)
        with self.store.connection(write=True) as db:
            db.execute("DROP TABLE citation_task")
        row = task(self.report(), "citation")
        self.assertEqual((row["status"], row["last_success"]), ("unknown", None))

    def test_source_reasons(self):
        client = self.citation_client()
        client.add("900000101", "europepmc", "backward", [
            dict(records=(record("europepmc", "MED:1", pmid="1"),), total=5)])
        client.add("900000101", "openalex", "backward", [
            dict(records=(record("openalex", "W1", pmid="2"),), total=2000, truncated=True)])
        self.manual(client)
        report = self.report()
        self.assertEqual([task(report, "citation", source)["reason"] for source in ("europepmc", "openalex")],
                         ["incomplete", "truncated"])

    def test_manual_success_preserves_tracking_failure(self):
        client = self.citation_client()
        self.store.schedule_tracking(10, now=NOW.timestamp() - 20)
        self.store.schedule_tracking(10, now=NOW.timestamp() - 10)
        client.failures["europepmc", "900000101", "forward"] = CitationError(SECRET, "http")
        run = self.store.claim_citation()
        collect_citations(self.store, client, run)
        client.failures.clear()
        second = self.manual(client)
        report = self.report()
        failed = task(report, "tracking", "europepmc")
        self.assertEqual((failed["status"], failed["latest_attempt"]["id"]), ("failed", run["id"]))
        self.assertEqual(task(report, "tracking", "openalex")["status"], "success")
        self.assertEqual(task(report, "manual", "europepmc")["last_success"]["id"], second)
        self.assertNotIn(SECRET, json.dumps(report))

    def test_partial_citation_and_confirmed_schedule_only(self):
        client = self.citation_client()
        tick = NOW.timestamp() - 30
        self.store.schedule_tracking(10, now=tick)
        self.store.schedule_tracking(10, now=tick + 10)
        client.failures["europepmc", "900000101", "forward"] = CitationError(SECRET, "http")
        collect_citations(self.store, client, self.store.claim_citation())
        report = self.report()
        self.assertNotIn(SECRET, json.dumps(report))
        self.assertEqual([task(report, "citation", source)["status"] for source in ("all", "openalex", "europepmc")],
                         ["partial", "success", "failed"])
        self.assertIsNone(task(report, "tracking")["overdue"])
        active = task(self.report(tracking_enabled=True), "tracking")
        self.assertEqual(active["next_due"], (NOW - timedelta(seconds=10)).isoformat())
        self.assertTrue(active["overdue"])
        self.assertFalse(task(self.report(2, tracking_enabled=True), "citation")["latest_attempt"])
        self.assertIsNone(task(self.report(2, tracking_enabled=True), "tracking")["overdue"])

        self.store.schedule_tracking(10, now=NOW.timestamp())
        client.failures.clear()
        collect_citations(self.store, client, self.store.claim_citation())
        caught_up = task(self.report(tracking_enabled=True), "tracking")
        self.assertFalse(caught_up["overdue"])
        self.assertEqual(caught_up["status"], "success")

    def test_missing_optional_tables_do_not_start_queued_work(self):
        self.store.enqueue("backfill")
        with self.store.connection(write=True) as db:
            db.execute("DROP TABLE citation_schedule")
            db.execute("DROP TABLE standard_check")
        with (patch("inbox.store.Store.__init__", side_effect=AssertionError),
              patch("socket.socket.connect", side_effect=AssertionError)):
            for _ in range(2):
                report = self.report(tracking_enabled=True)
                self.assertEqual(task(report, "topic")["status"], "queued")
                self.assertEqual(task(report, "standard")["status"], "unknown")
                self.assertIsNone(task(report, "tracking")["overdue"])

    def test_journal_window_failure_and_catch_up(self):
        monitor = Monitor(self.store)
        monitor.save_profile(name=SECRET, rules=[{"all": ["synthetic"], "reason": SECRET}], expected_version=0)
        monitor.save_source(id=SECRET, name=SECRET, kind="journal", locator="1234-5678",
                            start="2026-12-10", expected_revision=0)
        monitor.run_source(SECRET, today=NOW.date(), fetch=lambda *_: [])
        monitor.run_source(SECRET, today=NOW.date(), fetch=lambda *_: fail_read())
        row = task(self.report(), "journal")
        self.assertNotIn(SECRET, json.dumps(row))
        self.assertEqual((row["status"], row["last_success"]["end"]), ("failed", "2026-12-11"))
        monitor.run_source(SECRET, today=NOW.date(), fetch=lambda *_: [])
        row = task(self.report(), "journal")
        self.assertEqual((row["status"], row["last_success"]["matched"]), ("success", 0))
        with self.store.connection(write=True) as db:
            db.execute("UPDATE monitor_run SET checked=1 WHERE id=3")
        self.assertEqual(task(self.report(), "journal")["reason"], "window_mismatch")

    def test_three_directories_independent_timeout_then_recovery(self):
        inputs = {standards.SOURCE_ID: FIXTURE.read_bytes, standards.BSI_SOURCE_ID: BSI_FIXTURE.read_bytes,
                  standards.GUT_TESTING_SOURCE_ID: GUT_TESTING_FIXTURE.read_bytes}
        target = standards.BSI_SOURCE_ID
        for source, fetch in inputs.items():
            standards.check(self.store, source, replay_fetch=fetch)
        old = task(self.report(), "standard", target)["last_success"]
        for source, fetch in inputs.items():
            standards.check(self.store, source, replay_fetch=fail_read if source == target else fetch)
        rows = [task(self.report(), "standard", source) for source in inputs]
        self.assertEqual([row["status"] for row in rows], ["success", "failed", "success"])
        self.assertEqual((rows[1]["last_success"], rows[1]["reason"]), (old, "timeout"))
        standards.check(self.store, target, replay_fetch=inputs[target])
        self.assertEqual(task(self.report(), "standard", target)["status"], "success")

    def test_legacy_and_missing_inputs(self):
        legacy = self.root / "legacy"
        with closing(sqlite3.connect(legacy)) as db, db:
            db.executescript(LEGACY)
            db.execute("INSERT INTO topic VALUES (1,'','','','','','')")
            db.execute("""INSERT INTO run(version,kind,start,end,state,new_count)
                          VALUES (1,'backfill','2026-01-01','2026-01-02','complete',0)""")
        report = run_status(legacy, topic=1, now=NOW)
        self.assertEqual(task(report, "topic")["status"], "success")
        for name in ("standard", "journal", "citation", "backup"):
            self.assertEqual(task(report, name)["status"], "unknown")
        missing = self.root / "absent"
        self.assertEqual(task(run_status(missing, topic=1), "topic")["status"], "unknown")
        self.assertFalse(missing.exists())

    def capture(self, at):
        with patch.object(snapshots, "utc_now", return_value=at):
            report, code = snapshots.backup(self.path, self.archive)
        self.assertEqual(code, 0)
        return self.archive / report["attempt"]

    def save_check(self):
        with patch.object(snapshots, "utc_now", return_value=NOW):
            report, _ = snapshots.check(self.path, self.archive)
        self.check.write_text(json.dumps(report), encoding="utf-8")

    def health(self, now=NOW):
        with patch.object(snapshots, "verify_snapshot", side_effect=AssertionError):
            return self.report(now=now, archive=self.archive, snapshot_check=self.check)

    def test_capture_and_recovery_have_separate_cutoffs(self):
        old = self.capture(NOW - DAY)
        newest = self.capture(NOW - timedelta(hours=1))
        (newest / snapshots.SNAPSHOT).write_bytes(b"corrupt")
        self.save_check()
        report = self.health()
        self.assertEqual(task(report, "backup")["last_success"]["id"], newest.name)
        recovery = report["recovery"]
        self.assertEqual(recovery["latest_recoverable"], {"id": old.name, "cutoff_at": (NOW - DAY).isoformat()})
        self.assertEqual(recovery["issues"], [{"id": newest.name, "state": "invalid"}])
        self.assertEqual((recovery["status"], recovery["remaining_seconds"]), ("pass", 0))
        later = self.health(NOW + timedelta(microseconds=1))["recovery"]
        self.assertEqual((later["status"], later["remaining_seconds"]), ("exceeded", -0.000001))
        self.assertEqual(report["isolated_drill"]["alert_seconds"], 1.005)
        self.assertEqual(set(report["production"].values()), {"unverified"})

    def test_failed_backup_does_not_reset_margin_or_leak_paths(self):
        self.capture(NOW - timedelta(hours=6))
        with (patch.object(snapshots, "utc_now", return_value=NOW),
              patch.object(snapshots, "copy_database", side_effect=OSError(str(self.path)))):
            snapshots.backup(self.path, self.archive)
        self.save_check()
        report = self.health()
        self.assertEqual(task(report, "backup")["status"], "failed")
        self.assertEqual(report["recovery"]["remaining_seconds"], 64800)
        self.assertNotIn(SECRET, json.dumps(report))

    def test_check_requires_original_attempt_and_consistent_timestamps(self):
        self.capture(NOW - DAY)
        self.save_check()
        unbound = self.report(snapshot_check=self.check)
        self.assertEqual(unbound["recovery"]["reason"], "unbound_check")
        self.assertEqual(self.health(NOW - timedelta(seconds=1))["recovery"]["status"], "unknown")
        report = json.loads(self.check.read_text())
        report["latest_recoverable"]["cutoff_at"] = NOW.isoformat()
        report["latest_recoverable"]["age_seconds"] = 0
        self.check.write_text(json.dumps(report))
        self.assertEqual(self.health()["recovery"]["status"], "unknown")

    def test_missing_invalid_and_unbound_evidence(self):
        self.assertEqual(self.health()["recovery"]["status"], "unknown")
        self.save_check()
        self.assertEqual(self.health()["recovery"]["reason"], "no_verified_snapshot")
        self.capture(NOW)
        self.save_check()
        report = run_status(self.root / "other", topic=1, now=NOW, archive=self.archive, snapshot_check=self.check)
        self.assertEqual(report["recovery"]["status"], "unknown")
        self.check.write_text(SECRET)
        self.assertNotIn(SECRET, json.dumps(self.health()))
        self.assertEqual(self.health()["recovery"]["reason"], "invalid_check")
