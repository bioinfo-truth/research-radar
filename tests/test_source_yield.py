"""Day 2: X (both journals, also day 1), Y (left + A search), Z (right only).
A has Y and Z, B has W and Z. Z is included in A and skipped in B.
"""

import json
import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from inbox.demo import DEMO
from inbox.monitor import Monitor
from inbox.monitor_windows import journal_window_receipt
from inbox.run_status import run_status
from inbox.pubmed import BATCH_SIZE, Paper
from inbox.source_yield import source_yield
from inbox.store import Store
from inbox.today import snapshot
from inbox.today_web import page as today_page
from inbox.web import Navigation
from tests.test_monitor import START, NEXT, AFTER, TODAY, RULES, record


def paper(key):
    doi = "10.5555/synthetic-" + key
    return record(doi, doi=doi, date="1999", online_date="1999", url="https://doi.org/" + doi)


class YieldTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "yield.db"
        self.a = Store(self.path)
        self.b = self.a.for_topic(2)
        self.monitor = Monitor(self.a)
        self.monitor.save_profile(name="One", rules=RULES, expected_version=0)
        for store, name in ((self.a, "A"), (self.b, "B")):
            store.save(dict(DEMO, name=name, start=NEXT, end=NEXT))
        for key, locator in (("left", "1234-5678"), ("right", "1111-2222")):
            self.monitor.save_source(id=key, name=key, kind="journal", locator=locator,
                                     start=START, expected_revision=0)
        self.check("left", NEXT, "x")
        self.check("right", NEXT)
        self.check("left", AFTER, "xy")
        self.check("right", AFTER, "xz")
        self.search(self.a, "y")
        self.search(self.b, "w")
        self.action("retain")
        self.action("select", 1)
        self.action("select", 2)
        self.a.decide(3, "included")
        self.b.decide(3, "skipped")
        with self.a.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at=?", (NEXT + " 00:00:00",))
            db.execute("UPDATE topic_selection SET selected_at=?", (NEXT + " 23:59:59",))

    def check(self, source, end, keys=""):
        result = self.monitor.run_source(source, until=end, today=TODAY,
                                         fetch=lambda *_: [paper(k) for k in keys])
        self.assertEqual(result["state"], "succeeded")

    def search(self, store, key=None, pmid=None):
        run = store.enqueue("backfill")
        store.claim(topic_id=store.topic_id)
        ids = [pmid or str(900000000 + store.topic_id)] if key else []
        store.snapshot(run, ids, "synthetic")
        if ids:
            store.stage(run, 0, [Paper(ids[0], key, "1999", "1999-01-01", "test", paper(key)["doi"])], "batch")
        store.complete(run)

    def action(self, action, topic=None):
        rec = next(r for r in self.monitor.recommendations()[0] if r["work_id"] == 3)
        self.monitor.act(rec["id"], action, topic_id=topic, expected_profile=rec["profile_version"],
                         expected_event=rec["events"][-1]["id"] if rec["events"] else 0,
                         expected_assessment=rec["assessment_token"])

    def report(self):
        return source_yield(self.a, NEXT, AFTER, 1)

    def test_today_unattributed_is_not_a_measured_zero(self):
        def render():
            return today_page(self.a, Navigation.for_store(self.a), {"day": [NEXT]}, False)

        with self.a.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at=? WHERE id=1", (START + " 23:59:59",))
        self.a.save(dict(DEMO, name="A2", start=NEXT, end=NEXT))
        self.search(self.a)
        self.assertIn("M9 期刊独有<b>1 / 1</b>", render())
        with self.a.connection(write=True) as db:
            db.execute("UPDATE work SET identity='review' WHERE id=3")
        self.assertIn(3, self.report()["total"]["sets"]["unattributed"])
        self.assertIn("M9 期刊独有<b>—</b>", render())
        with self.a.connection(write=True) as db:
            db.execute("UPDATE work SET identity='resolved' WHERE id=3")
        self.search(self.a, "z", pmid="900000003")
        self.assertIn("M9 期刊独有<b>0 / 1</b>", render())

    def test_today_exclusive_requires_identity_and_coverage(self):
        def exclusive():
            return snapshot(self.a, date.fromisoformat(NEXT))["groups"]["exclusive"]

        self.assertEqual(exclusive(), {3})
        with self.a.connection(write=True) as db:
            db.execute("UPDATE work SET identity='review' WHERE id=3")
        self.assertEqual(exclusive(), set())
        with self.a.connection(write=True) as db:
            db.execute("UPDATE work SET identity='resolved' WHERE id=3")
            db.execute("UPDATE run SET state='failed' WHERE id=1")
        self.assertEqual(exclusive(), set())

    def test_sets(self):
        report = self.report()
        self.assertEqual(report["total"]["sets"], dict(
            unique=[1, 2, 3], first=[2, 3], repeat=[1], history_unknown=[], overlap=[2],
            journal_only=[1, 3], exclusive=[3], unattributed=[], historical=[], new_to_topic=[2, 3],
            reviewed=[3], retained=[3], selected=[3], selected_pending=[], included=[3], exclusive_included=[3]))
        self.assertEqual(report["sources"]["left"]["sets"]["unique"], [1, 2])
        self.assertEqual(report["sources"]["right"]["sets"]["unique"], [1, 3])
        self.assertEqual([h["run_id"] for h in report["papers"][0]["hits"]], [3, 4])
        self.assertEqual(report["papers"][0]["earliest"]["run_id"], 1)
        self.assertEqual(report["papers"][1]["topic_runs"], [1])
        self.assertEqual(report["papers"][2]["intake_receipts"][0]["kind"], "selection")

    def assert_uncertain_retry(self, run):
        report = self.report()
        self.assertEqual(report["total"]["sets"]["overlap"], [2])
        for group in (report["total"], report["sources"]["right"]):
            self.assertEqual(group["sets"]["included"], [3])
            self.assertEqual(group["sets"]["unattributed"], [3])
            self.assertEqual(group["sets"]["journal_only"], [1])
            self.assertEqual(group["sets"]["exclusive"], [])
            self.assertEqual(group["sets"]["exclusive_included"], [])
        self.assertEqual(report["papers"][2]["topic_runs"], [run])
        retry = report["search"]["attempts"][-1]
        self.assertEqual(retry["id"], run)
        self.assertFalse(retry["verified"])
        self.assertEqual(retry["work_ids"], [3])

    def test_failed_retry_snapshot(self):
        self.search(self.b, "z", "900000003")
        self.assertEqual(self.report()["total"]["sets"]["exclusive"], [3])
        run = self.a.enqueue("backfill")
        self.a.claim(topic_id=1)
        self.a.snapshot(run, ["900000003"], "synthetic")
        self.a.fail(run, "summary unavailable")
        self.assert_uncertain_retry(run)

    def test_retry_missing_discovery(self):
        self.search(self.a, "z", "900000003")
        self.assertEqual(self.report()["total"]["sets"]["overlap"], [2, 3])
        with self.a.connection(write=True) as db:
            db.execute("DELETE FROM discovery WHERE run_id=3")
        self.assert_uncertain_retry(3)

    def stage_first_batch(self, store, key):
        run = store.enqueue("backfill")
        store.claim(topic_id=store.topic_id)
        ids = [str(900010000 + n) for n in range(BATCH_SIZE + 1)]
        store.snapshot(run, ids, "synthetic")
        papers = [Paper(pmid, "Synthetic", "1999", "1999-01-01", "test",
                        paper(key)["doi"] if n == 0 else None) for n, pmid in enumerate(ids)]
        store.stage(run, 0, papers[:-1], "first")
        store.fail(run, "last batch unavailable")
        return run, papers[-1]

    def test_staged_doi_until_retry_completes(self):
        before = self.report()["papers"][2]["intake_receipts"]
        run, last = self.stage_first_batch(self.a, "z")
        self.assert_uncertain_retry(run)
        self.assertEqual(self.report()["papers"][2]["intake_receipts"], before)
        self.a.retry(run)
        self.a.claim(topic_id=1)
        self.a.stage(run, BATCH_SIZE, [last], "last")
        self.assert_uncertain_retry(run)
        self.a.complete(run)
        self.assertEqual(self.report()["total"]["sets"]["overlap"], [2, 3])

    def test_staging_does_not_prove_coverage_or_intake(self):
        self.a.save(dict(DEMO, name="New", start=NEXT, end=NEXT))
        run, _ = self.stage_first_batch(self.a, "x")
        report = self.report()
        self.assertFalse(report["search"]["complete"])
        self.assertEqual(report["papers"][0]["topic_runs"], [run])
        self.assertEqual(report["papers"][0]["intake_receipts"], [])
        self.assertEqual(report["total"]["sets"]["overlap"], [2])
        self.assertEqual(report["total"]["sets"]["unattributed"], [1, 3])

    def test_other_topic_and_unrelated_staging(self):
        self.stage_first_batch(self.b, "z")
        self.stage_first_batch(self.a, "unrelated")
        report = self.report()
        self.assertEqual(report["papers"][2]["topic_runs"], [])
        self.assertEqual(report["total"]["sets"]["exclusive_included"], [3])

    def test_prior_search_intake(self):
        self.a.save(dict(DEMO, name="Earlier", start=START, end=START))
        self.search(self.a, "z", "900000003")
        with self.a.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at=? WHERE id=3", (START + " 12:00:00",))
        self.a.save(dict(DEMO, name="Current", start=NEXT, end=NEXT))
        self.search(self.a)
        report = self.report()
        self.assertEqual(report["total"]["sets"]["historical"], [3])
        self.assertEqual(report["total"]["sets"]["overlap"], [2])
        self.assertEqual([a["id"] for a in report["search"]["attempts"]], [1, 4])
        z = report["papers"][2]
        self.assertEqual(z["topic_runs"], [3])
        self.assertEqual(z["intake_receipts"], [dict(topic_id=1, work_id=3, kind="search",
            run_id=3, observed=START + " 12:00:00", day=START)])
        b = source_yield(self.b, NEXT, AFTER, 1)
        self.assertEqual(b["papers"][2]["topic_runs"], [])
        self.assertEqual(b["papers"][2]["intake_receipts"][0]["kind"], "selection")

    def test_scope_and_reversal(self):
        b = source_yield(self.b, NEXT, AFTER, 1)
        self.assertEqual(b["search"]["attempts"][0]["work_ids"], [4])
        self.assertEqual(b["papers"][2]["decision"], "skipped")
        self.assertIsNone(b["papers"][1]["decision"])
        self.assertEqual(b["total"]["sets"]["included"], [])
        self.assertEqual(self.report()["search"]["attempts"][0]["work_ids"], [2])
        with self.assertRaises(PermissionError):
            source_yield(Store(self.path, read_only=True), NEXT, AFTER, 1)
        self.a.decide(3, "pending")
        self.action("remove")
        sets = self.report()["total"]["sets"]
        self.assertEqual(sets["reviewed"], [3])
        self.assertEqual(sets["retained"], [])
        self.assertEqual(sets["included"], [])
        self.assertEqual(sets["selected_pending"], [3])
        self.action("restore")
        self.assertEqual(self.report()["total"]["sets"]["retained"], [3])

    def test_coverage(self):
        self.assertEqual(source_yield(self.a, START, NEXT, 1)["search"]["status"], "unchecked")
        partial = source_yield(self.a, START, AFTER, 1)
        self.assertEqual(partial["search"]["status"], "partial")
        self.assertEqual(partial["total"]["sets"]["unattributed"], [1, 3])
        with self.a.connection(write=True) as db:
            db.execute("UPDATE run SET state='failed' WHERE id=1")
        self.assertEqual(self.report()["search"]["status"], "failed")
        self.assertEqual(self.report()["total"]["sets"]["exclusive"], [])
        self.search(self.a)
        self.assertEqual(self.report()["search"]["status"], "zero")
        self.assertEqual(self.report()["total"]["sets"]["exclusive"], [3])

    def journal_health(self, run_id):
        return next(row for row in run_status(self.path, topic=1)["tasks"]
                    if row["task"] == "journal" and row["latest_attempt"]["id"] == run_id)

    def test_daily_and_range_receipts_agree_with_health(self):
        with self.a.connection() as db:
            before = list(db.iterdump())
        daily = journal_window_receipt(self.a, NEXT)
        right = next(s for s in daily["sources"] if s["id"] == "right")
        self.assertTrue(right["complete"])
        self.assertEqual([r["id"] for r in right["attempts"]], [4])
        span = source_yield(self.a, START, AFTER, 1)["sources"]["right"]
        self.assertEqual(span["status"], "complete")
        self.assertEqual([(r["id"], r["checked"], r["matched"], r["stored"], r["stored_hits"])
                          for r in span["attempts"]], [(2, 0, 0, 0, 0), (4, 2, 2, 2, 2)])
        self.assertEqual(self.report()["total"]["sets"]["exclusive_included"], [3])
        health = self.journal_health(4)
        self.assertEqual(health["status"], "success")
        self.assertEqual(health, self.journal_health(4))
        with self.a.connection() as db:
            self.assertEqual(before, list(db.iterdump()))

    def test_mismatched_hits_and_missing_details_in_both_reports(self):
        with self.a.connection(write=True) as db:
            db.execute("UPDATE monitor_run SET matched=1 WHERE id=4")
        for fault in ("mismatched hits", "missing details"):
            with self.subTest(fault=fault):
                if fault == "missing details":
                    with self.a.connection(write=True) as db:
                        db.execute("DELETE FROM monitor_run_item WHERE run_id=4")
                        db.execute("UPDATE monitor_run SET matched=0 WHERE id=4")
                daily = journal_window_receipt(self.a, NEXT)
                right = next(s for s in daily["sources"] if s["id"] == "right")
                self.assertFalse(right["complete"])
                span = source_yield(self.a, START, AFTER, 1)["sources"]["right"]
                self.assertEqual((span["status"], span["gaps"]), ("partial", [(NEXT, AFTER)]))
                self.assertEqual(self.report()["total"]["sets"]["exclusive"], [])
                health = self.journal_health(4)
                self.assertEqual((health["status"], health["reason"], health["last_success"]["id"]),
                                 ("unknown", "window_mismatch", 2))
                self.assertEqual(self.journal_health(3)["status"], "success")

    def test_history_and_conflict(self):
        with self.a.connection(write=True) as db:
            db.execute("DELETE FROM monitor_run_item WHERE run_id=1")
        report = self.report()
        self.assertEqual(report["sources"]["left"]["gaps"], [(START, NEXT)])
        self.assertEqual(self.journal_health(3)["status"], "success")
        sets = report["total"]["sets"]
        self.assertEqual(sets["history_unknown"], [1, 2, 3])
        self.assertEqual(sets["overlap"], [2])
        self.assertEqual(sets["unattributed"], [1, 3])
        with self.a.connection(write=True) as db:
            db.execute("""UPDATE monitor_run_item SET payload=json_set(payload,'$.pmid','900000099')
                          WHERE run_id=4 AND item_id=4""")
        self.assertEqual(self.report()["total"]["unresolved_count"], 1)

    def test_time_and_profile(self):
        with self.a.connection(write=True) as db:
            db.execute("UPDATE topic_selection SET selected_at=? WHERE topic_id=1", (START + " 23:59:59",))
            db.execute("UPDATE run SET finished_at=? WHERE id=1", (AFTER + " 00:00:00",))
        sets = self.report()["total"]["sets"]
        self.assertEqual(sets["historical"], [3])
        self.assertEqual(sets["new_to_topic"], [])
        self.assertEqual(sets["exclusive"], [])
        self.monitor.save_profile(name="Two", rules=RULES, expected_version=1)
        self.assertEqual(source_yield(self.a, NEXT, AFTER, 2)["total"]["counts"]["unique"], 0)
        self.assertEqual(self.report()["total"]["sets"], sets)
        self.check("right", "2026-05-04", "z")
        self.assertEqual(source_yield(self.a, AFTER, "2026-05-04", 2)["total"]["sets"]["repeat"], [3])

    def test_cli_read_only(self):
        def dump():
            with self.a.connection() as db:
                return list(db.iterdump())
        before = dump()
        result = subprocess.check_output([sys.executable, "-m", "inbox.source_yield", "--db", str(self.path),
            "--topic", "1", "--profile", "1", "--start", NEXT, "--end", AFTER])
        cli = json.loads(result)
        self.assertTrue(cli.pop("cutoff_utc").endswith("Z"))
        for _ in range(2):
            current = self.report()
            current.pop("cutoff_utc")
            self.assertEqual(cli, current)
        self.assertEqual(before, dump())

    def test_rolling_window_and_broken_search(self):
        with self.a.connection(write=True) as db:
            db.execute("UPDATE run SET start=? WHERE id=1", (START,))
        sets = self.report()["total"]["sets"]
        self.assertEqual(sets["unattributed"], [2])
        self.assertEqual(sets["exclusive"], [3])
        self.assertEqual(source_yield(self.a, START, AFTER, 1)["total"]["sets"]["overlap"], [2])
        with self.a.connection(write=True) as db:
            db.execute("DELETE FROM discovery WHERE run_id=1")
        self.assertEqual(self.report()["search"]["status"], "partial")
        self.assertEqual(self.report()["total"]["sets"]["exclusive"], [])

    def test_private_papers_and_version_change(self):
        self.a.save(dict(DEMO, name="A2", start=NEXT, end=NEXT))
        self.assertEqual(self.report()["total"]["sets"]["exclusive"], [])
        self.search(self.a, "private-a", pmid="900000003")
        a = self.report()
        b = source_yield(self.b, NEXT, AFTER, 1)
        self.assertEqual(a["total"]["sets"]["exclusive"], [3])
        self.assertEqual([r["work_ids"] for r in a["search"]["attempts"]], [[2], [5]])
        self.assertEqual([r["work_ids"] for r in b["search"]["attempts"]], [[4]])
        self.assertEqual([e["id"] for e in a["papers"][2]["actions"]], [1, 2])
        self.assertEqual([e["id"] for e in b["papers"][2]["actions"]], [1, 3])

    def test_local_identity_and_missing_intake(self):
        with self.a.connection(write=True) as db:
            db.execute("UPDATE work SET identity='review' WHERE id=1")
            db.execute("UPDATE topic_work SET observation_unknown=1 WHERE topic_id=1 AND work_id=3")
        a = self.report()
        self.assertEqual(a["total"]["sets"]["unattributed"], [1, 3])
        self.assertEqual(a["total"]["sets"]["overlap"], [2])
        self.assertEqual(a["papers"][0]["reasons"], ["identity"])
        self.assertEqual(a["papers"][2]["reasons"], ["unknown_intake"])
        self.assertEqual(source_yield(self.b, NEXT, AFTER, 1)["total"]["sets"]["exclusive"], [2, 3])
