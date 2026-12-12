"""Isolated #110 acceptance using a synthetic inbox and a controlled UTC clock."""

import io
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID

from . import maintenance, snapshot_freshness as snapshots
from .demo import DEMO
from .store import Store
from .test_inbox import Provider
from .worker import collect


CUTOFF = datetime(2026, 12, 12, 0, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)


class SnapshotFreshnessTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="rr-test-snapshot-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = self.root / "source.sqlite3"
        self.archive = self.root / "archive"
        self.archive.mkdir()
        self.config = self.root / "settings.json"
        self.config.write_text(json.dumps({"source": self.source.name, "snapshot_dir": self.archive.name}),
                               encoding="utf-8")

    def seed(self, *, decisions=True):
        store = Store(self.source)
        provider = Provider()
        for topic_id, decision in ((1, "included"), (2, "skipped")):
            topic = store.for_topic(topic_id)
            topic.save(dict(DEMO, name=f"Synthetic topic {topic_id}", query=f"fixture-{topic_id}"))
            topic.enqueue("backfill")
            collect(topic, provider, topic.claim())
            if decisions:
                topic.decide(store.work_id(provider.ids[0]), decision)
        return store, store.work_id(provider.ids[0])

    def command(self, action, at):
        output = io.StringIO()
        args = ["maintenance", action, "--config", str(self.config)]
        with patch.object(sys, "argv", args), patch.object(snapshots, "utc_now", return_value=at), redirect_stdout(output):
            code = maintenance.main()
        return json.loads(output.getvalue()), code

    def subprocess_command(self, *args):
        return subprocess.run([sys.executable, "-m", "inbox.maintenance", *map(str, args)],
                              check=True, capture_output=True, text=True, timeout=20)

    def capture(self, at=CUTOFF):
        report, code = self.command("snapshot-backup", at)
        self.assertEqual((report["status"], code), ("captured", 0))
        self.assertEqual(report["cutoff_at"], at.isoformat())
        return self.archive / report["attempt"]

    def assert_check(self, at, expected, code, *, snapshot=None, age=None, issues=()):
        report, actual_code = self.command("snapshot-check", at)
        self.assertEqual((report["status"], actual_code), (expected, code))
        self.assertEqual(report["checked_at"], at.isoformat())
        self.assertEqual(report["window_seconds"], 86400)
        self.assertEqual([(issue.get("attempt"), issue["state"]) for issue in report["issues"]], list(issues))
        if snapshot is None:
            self.assertIsNone(report["latest_recoverable"])
        else:
            self.assertEqual(report["latest_recoverable"], {
                "attempt": snapshot.name, "cutoff_at": (at - timedelta(seconds=age)).isoformat(), "age_seconds": age,
            })
        return report

    def test_online_wal_backup_and_isolated_restore_preserve_business_facts(self):
        store, work = self.seed(decisions=False)
        with closing(sqlite3.connect(self.source)) as live:
            self.assertEqual(live.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            live.execute("BEGIN")
            self.assertEqual(live.execute("SELECT count(*) FROM reading_event").fetchone()[0], 0)
            store.decide(work, "included")
            store.for_topic(2).decide(work, "skipped")
            self.assertGreater(self.source.with_name(self.source.name + "-wal").stat().st_size, 0)
            captured = json.loads(self.subprocess_command("snapshot-backup", "--config", self.config).stdout)
            snapshot = self.archive / captured["attempt"] / snapshots.SNAPSHOT
            store.for_topic(2).decide(work, "included")
            live.rollback()
            self.assertEqual(live.execute("SELECT decision FROM topic_work WHERE topic_id=2").fetchone()[0],
                             "included")

        self.source.rename(self.root / "live-unavailable.sqlite3")
        restored = self.root / "isolated" / "restored.sqlite3"
        restored.parent.mkdir()
        checked = json.loads(self.subprocess_command("snapshot-check", "--config", self.config).stdout)
        self.assertEqual(checked["status"], "pass")
        self.assertEqual(checked["latest_recoverable"]["cutoff_at"], captured["cutoff_at"])
        self.subprocess_command("restore", snapshot, restored)
        self.assertTrue(json.loads(self.subprocess_command("reconcile", snapshot, restored).stdout)["matches"])
        with maintenance.read_snapshot(restored) as db:
            self.assertEqual([row[0] for row in db.execute("SELECT id FROM work")], [work])
            self.assertEqual([tuple(row) for row in db.execute(
                "SELECT topic_id,name FROM topic ORDER BY topic_id")],
                [(1, "Synthetic topic 1"), (2, "Synthetic topic 2")])
            self.assertEqual([tuple(row) for row in db.execute(
                "SELECT topic_id,work_id,decision FROM topic_work ORDER BY topic_id")],
                [(1, work, "included"), (2, work, "skipped")])
            self.assertEqual([tuple(row) for row in db.execute(
                "SELECT topic_id,work_id,decision FROM reading_event ORDER BY id")],
                [(1, work, "included"), (2, work, "skipped")])

    def test_boundary_uses_cutoff_even_after_file_timestamps_change(self):
        self.seed()
        snapshot = self.capture()
        for path in (snapshot, snapshot / snapshots.SNAPSHOT, snapshot / snapshots.RECEIPT):
            os.utime(path, (0, 0))
        for elapsed, state, code in ((HOUR, "pass", 0), (24 * HOUR, "pass", 0),
                                     (24 * HOUR + timedelta(microseconds=1), "exceeded", 1)):
            with self.subTest(elapsed=elapsed):
                self.assert_check(CUTOFF + elapsed, state, code, snapshot=snapshot, age=elapsed.total_seconds())

    def test_empty_archive_and_undated_legacy_backup_are_indeterminate(self):
        self.assert_check(CUTOFF, "indeterminate", 2)
        self.seed()
        self.subprocess_command("backup", self.source, self.archive / "old-backup.sqlite3")
        self.assert_check(CUTOFF, "indeterminate", 2)

    def test_latest_failed_backup_reports_failure_and_falls_back(self):
        self.seed()
        previous = self.capture()
        self.source.unlink()
        failed, code = self.command("snapshot-backup", CUTOFF + HOUR)
        issue = ((failed["attempt"], "failed"),)
        self.assertEqual((failed["status"], code), ("failed", 1))
        self.assert_check(CUTOFF + 2 * HOUR, "pass", 3, snapshot=previous, age=7200, issues=issue)
        self.assert_check(CUTOFF + 25 * HOUR, "exceeded", 1, snapshot=previous, age=90000, issues=issue)
        (previous / snapshots.SNAPSHOT).unlink()
        self.assert_check(CUTOFF + 2 * HOUR, "indeterminate", 2, issues=(*issue, (previous.name, "invalid")))

    def test_latest_corrupt_or_missing_time_falls_back(self):
        self.seed()
        previous = self.capture()
        latest = self.capture(CUTOFF + HOUR)
        at = CUTOFF + 2 * HOUR
        self.assert_check(at, "pass", 0, snapshot=latest, age=3600)
        issue = ((latest.name, "invalid"),)

        snapshot = latest / snapshots.SNAPSHOT
        original = snapshot.read_bytes()
        snapshot.write_bytes(b"corrupt SQLite data")
        result = self.assert_check(at, "pass", 3, snapshot=previous, age=7200, issues=issue)
        self.assertIn("SHA-256", result["issues"][0]["error"])

        receipt_path = latest / snapshots.RECEIPT
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        del receipt["receipt_sha256"]
        snapshots.write_receipt(latest, dict(receipt, sha256=snapshots.digest(snapshot)))
        result = self.assert_check(at, "pass", 3, snapshot=previous, age=7200, issues=issue)
        self.assertNotIn("SHA-256", result["issues"][0]["error"])

        snapshot.write_bytes(original)
        del receipt["started_at"]
        snapshots.write_receipt(latest, receipt)
        result = self.assert_check(at, "pass", 3, snapshot=previous, age=7200, issues=issue)
        self.assertIn("no trusted UTC start time", result["issues"][0]["error"])

    def test_editing_only_cutoff_cannot_make_an_old_snapshot_pass(self):
        self.seed()
        snapshot = self.capture()
        at = CUTOFF + 30 * HOUR
        self.assert_check(at, "exceeded", 1, snapshot=snapshot, age=108000)
        receipt_path = snapshot / snapshots.RECEIPT
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        receipt["started_at"] = (CUTOFF + 20 * HOUR).isoformat()
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        result = self.assert_check(at, "indeterminate", 2, issues=((snapshot.name, "invalid"),))
        self.assertIn("receipt failed its SHA-256 check", result["issues"][0]["error"])

    def test_failure_at_same_cutoff_as_valid_backup_is_reported(self):
        self.seed()
        with patch.object(snapshots, "uuid4", side_effect=(UUID(int=2), UUID(int=1))):
            previous = self.capture()
            self.source.unlink()
            failed, code = self.command("snapshot-backup", CUTOFF)
        self.assertEqual((failed["status"], code), ("failed", 1))
        self.assert_check(CUTOFF + HOUR, "pass", 3, snapshot=previous, age=3600,
                          issues=((failed["attempt"], "failed"),))

    def test_incomplete_attempt_and_future_cutoff_cannot_refresh_age(self):
        self.seed()
        previous = self.capture()
        with patch.object(snapshots, "copy_database", side_effect=SystemExit(73)):
            with self.assertRaises(SystemExit):
                self.command("snapshot-backup", CUTOFF + HOUR)
        incomplete, = set(self.archive.iterdir()) - {previous}
        future = self.capture(CUTOFF + 3 * HOUR)
        self.assert_check(CUTOFF + 2 * HOUR, "pass", 3, snapshot=previous, age=7200,
                          issues=((future.name, "invalid"), (incomplete.name, "incomplete")))
