import json
import os
import sqlite3
import subprocess
import sys
import unittest
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from unittest.mock import patch

from .demo import DEMO
from research.m0.collection.verify import IncompleteWindow

from .pubmed import BATCH_SIZE, MAX_HITS, ONE_DAY, PubMed
from .store import Store
from .web import page
from .worker import Worker, collect


class Provider(PubMed):
    def __init__(self, size=1):
        # Reserved here as synthetic identifiers. No network requests are made.
        self.ids = [str(900_000_000 + i) for i in range(size)]
        self.calls = []
        self.title_prefix = "Synthetic article"
        self.count = size

    def request(self, endpoint, params):
        self.calls.append((endpoint, params))
        if endpoint == "esearch.fcgi":
            return {"esearchresult": {"count": str(self.count), "retstart": "0", "idlist": self.ids}}, "search-sha"
        ids = params["id"].split(",")
        return {"result": {"uids": ids, **{
            pmid: {"uid": pmid, "title": f"{self.title_prefix} {pmid}", "pubdate": "2025",
                   "sortpubdate": "2025/01/01 00:00", "source": "Fixture"} for pmid in ids
        }}}, "summary-sha"


class WindowProvider(PubMed):
    """Date-aware provider: a window's count is the sum of its day counts."""

    def __init__(self, days):
        self.days = dict(days)
        self.ids = []
        self.trace = []
        cursor = 950_000_000
        for day in sorted(self.days):
            self.ids.extend(str(cursor + offset) for offset in range(self.days[day]))
            cursor += self.days[day]
        self.by_day = {}
        cursor = 950_000_000
        for day in sorted(self.days):
            self.by_day[day] = [str(cursor + offset) for offset in range(self.days[day])]
            cursor += self.days[day]

    def request(self, endpoint, params):
        if endpoint == "esummary.fcgi":
            ids = params["id"].split(",")
            return {"result": {"uids": ids, **{
                pmid: {"uid": pmid, "title": f"Synthetic article {pmid}", "pubdate": "2025",
                       "sortpubdate": "2025/01/01 00:00", "source": "Fixture"} for pmid in ids}}}, "summary-sha"
        assert endpoint == "esearch.fcgi"
        term = params["term"]
        dates = term.split(" AND ")[-1].removesuffix("[crdt]")
        first, last = [date.fromisoformat(part.replace("/", "-")) for part in dates.split(":")]
        window = [pmid for day in sorted(self.by_day) if first <= day <= last for pmid in self.by_day[day]]
        offset, size = params["retstart"], params["retmax"]
        self.trace.append({"window": [str(first), str(last)], "offset": offset, "count": len(window)})
        return {"esearchresult": {"count": str(len(window)), "retstart": str(offset),
                                  "idlist": window[offset:offset + size]}}, "window-sha"


class InboxTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.sqlite3"
        self.store = Store(self.path)
        self.store.save(DEMO)

    def test_replay_updates_metadata_without_duplicating_or_resetting_decisions(self):
        provider = Provider(2)
        self.store.enqueue("backfill")
        collect(self.store, provider, self.store.claim())
        self.store.decide(self.store.work_id(provider.ids[0]), "included")
        self.store.decide(self.store.work_id(provider.ids[1]), "skipped")
        provider.title_prefix = "Revised article"
        self.store.enqueue("backfill")
        collect(self.store, provider, self.store.claim())
        _, counts, papers, runs, paths, _ = self.store.view("all")
        self.assertEqual(counts, {"included": 1, "skipped": 1})
        self.assertEqual(len(papers), 2)
        self.assertTrue(all(p["title"].startswith("Revised article") for p in papers))
        self.assertEqual((runs[0]["new_count"], runs[0]["changed_count"]), (0, 2))
        self.assertTrue(all(len(history) == 1 for history in paths.values()))
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM discovery").fetchone()[0], 4)

    def test_process_death_resumes_committed_batch_and_keeps_config(self):
        run_id = self.store.enqueue("backfill")
        # Kill the process just after the first batch commits, before publication.
        code = """
from inbox.test_inbox import *
store = Store(sys.argv[1])
stage = store.stage
def stage_then_exit(*args):
    stage(*args)
    os._exit(73)
store.stage = stage_then_exit
collect(store, Provider(BATCH_SIZE + 1), store.claim())
"""
        result = subprocess.run([sys.executable, "-c", code, str(self.path)], timeout=10)
        self.assertEqual(result.returncode, 73)
        self.store = Store(self.path)
        self.assertEqual(self.store.save(dict(DEMO, query="edited[tiab]"), expected_version=1), 2)
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM work").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM checkpoint").fetchone()[0], 0)
        job = self.store.claim()
        self.assertEqual((job["id"], job["next_offset"], job["query"]), (run_id, BATCH_SIZE, DEMO["query"]))
        provider = Provider(BATCH_SIZE + 1)
        collect(self.store, provider, job)
        self.assertEqual(provider.calls, [("esummary.fcgi", {"id": provider.ids[-1], "version": "2.0"})])
        topic, _, papers, runs, _, collected = self.store.view("all", history=True)
        self.assertEqual((topic["version"], runs[0]["version"], len(papers)), (2, 1, BATCH_SIZE + 1))
        self.assertFalse(collected)
        self.assertEqual(self.store.view("all")[2], [])

    def test_new_topic_starts_empty_and_current_matches_keep_existing_decisions(self):
        provider = Provider(14)
        included, skipped = provider.ids[:2]
        self.store.enqueue("backfill")
        collect(self.store, provider, self.store.claim())
        self.store.decide(self.store.work_id(included), "included")
        self.store.decide(self.store.work_id(skipped), "skipped")

        self.store.save(dict(DEMO, name="New topic", query="new[tiab]"))
        topic, counts, papers, _, paths, collected = self.store.view("all")
        self.assertEqual(topic["version"], 2)
        self.assertEqual((counts, papers, paths, collected), ({}, [], {}, False))
        current_html = page(self.store, "all", "csrf")
        self.assertIn("v2 尚未完成回溯", current_html)
        self.assertNotIn("pubmed.ncbi.nlm.nih.gov/", current_html)
        history_html = page(self.store, "included", "csrf", history=True)
        self.assertIn("<h1>历史累计文献</h1>", history_html)
        self.assertIn(f"https://pubmed.ncbi.nlm.nih.gov/{included}/", history_html)
        self.assertNotIn(f"https://pubmed.ncbi.nlm.nih.gov/{skipped}/", history_html)
        _, counts, papers, _, paths, _ = self.store.view("all", history=True)
        self.assertEqual((len(papers), counts["included"], counts["skipped"]), (14, 1, 1))
        self.assertEqual([row["version"] for row in paths[self.store.work_id(included)]], [1])

        provider.ids = [included, str(900_000_014)]
        provider.count = len(provider.ids)
        self.store.enqueue("backfill")
        collect(self.store, provider, self.store.claim())
        _, counts, papers, _, paths, collected = self.store.view("all")
        self.assertTrue(collected)
        self.assertEqual({paper["pmid"] for paper in papers}, set(provider.ids))
        self.assertEqual(counts, {"included": 1, "pending": 1})
        self.assertEqual([row["version"] for row in paths[self.store.work_id(included)]], [2])
        _, counts, papers, _, paths, _ = self.store.view("all", history=True)
        self.assertEqual((len(papers), counts["included"], counts["skipped"]), (15, 1, 1))
        self.assertEqual([row["version"] for row in paths[self.store.work_id(included)]], [2, 1])

    def test_publication_failure_does_not_move_watermark_or_publish_partial_results(self):
        run_id = self.store.enqueue("backfill")
        with self.store.connection(write=True) as db:
            db.execute("""CREATE TRIGGER stop_at_checkpoint BEFORE INSERT ON checkpoint
                          BEGIN SELECT RAISE(ABORT, 'synthetic fault'); END""")
        provider = Provider()
        with self.assertRaisesRegex(sqlite3.IntegrityError, "synthetic fault"):
            collect(self.store, provider, self.store.claim())
        self.store.fail(run_id, "synthetic fault")
        with self.store.connection(write=True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM staging").fetchone()[0], 1)
            for table in ("work", "identifier", "discovery", "checkpoint"):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)
            db.execute("DROP TRIGGER stop_at_checkpoint")
        self.store.retry(run_id)
        provider.calls.clear()
        collect(self.store, provider, self.store.claim())
        self.assertEqual(provider.calls, [])
        self.assertEqual(self.store.view("all")[3][0]["new_count"], 1)

    def test_saturation_and_incomplete_search_never_publish(self):
        for count, message in ((MAX_HITS + 1, "返回条数与报告计数不符"), (2, "返回条数与报告计数不符")):
            with self.subTest(count=count):
                run_id = self.store.enqueue("backfill")
                provider = Provider()
                provider.count = count
                with self.assertRaisesRegex(IncompleteWindow, message):
                    collect(self.store, provider, self.store.claim())
                self.store.fail(run_id, "synthetic provider error")
        self.assertEqual(self.store.view("all")[2], [])

    def test_large_window_is_split_and_paged_without_loss(self):
        provider = WindowProvider({date(2025, 1, 1): 2000, date(2025, 1, 2): 3000,
                                  date(2025, 1, 3): 2000, date(2025, 1, 4): 3000})
        self.store.save(dict(DEMO, start="2025-01-01", end="2025-01-04"))
        self.store.enqueue("backfill")
        collect(self.store, provider, self.store.claim())
        _, _, papers, _, _, collected = self.store.view("all")
        self.assertEqual(len(papers), 10000)
        self.assertEqual({paper["pmid"] for paper in papers}, set(provider.ids))
        self.assertEqual(len(set(provider.ids)), 10000)
        self.assertTrue(collected)
        self.assertTrue(any(row["count"] > MAX_HITS for row in provider.trace))
        self.assertEqual(self.store.view("all")[3][0]["state"], "complete")

    def test_collect_entry_reports_the_same_identifiers(self):
        from .collect import collect as collect_window
        provider = WindowProvider({date(2025, 1, 1): 2000, date(2025, 1, 2): 3000,
                                   date(2025, 1, 3): 2000, date(2025, 1, 4): 3000})
        summary, pmids, trace = collect_window("query", date(2025, 1, 1), date(2025, 1, 5),
                                               "backfill", 0, provider)
        self.assertEqual(summary["ids"], 10_000)
        self.assertEqual(set(pmids), set(provider.ids))
        self.assertEqual(sum(leaf["count"] for leaf in summary["leaves"]), 10_000)
        self.assertGreater(summary["splits"], 0)
        self.assertEqual(len(trace), summary["requests"])

    def test_empty_window_still_completes(self):
        provider = WindowProvider({})
        self.store.enqueue("backfill")
        collect(self.store, provider, self.store.claim())
        self.assertEqual(self.store.view("all")[2], [])

    def test_empty_response_allows_only_informational_pubmed_warnings(self):
        window = (date(2025, 1, 1), date(2025, 1, 2), "incremental")
        client = PubMed()
        empty = {"outputmessages": ["No items found."], "phrasesignored": [], "quotedphrasesnotfound": []}
        for warnings, valid in ((empty, True), (dict(empty, phrasesignored=["missing"]), False),
                                (dict(empty, quotedphrasesnotfound=["missing"]), False),
                                (dict(empty, unknown=[]), False)):
            payload = {"esearchresult": {"count": "0", "retstart": "0", "idlist": [], "warninglist": warnings}}
            with self.subTest(warnings=warnings), patch.object(client, "request", return_value=(payload, "fixture")):
                if valid:
                    self.assertEqual(client.search("fixture", *window)[0], [])
                else:
                    with self.assertRaises(IncompleteWindow):
                        client.search("fixture", *window)

    def test_timer_uses_checkpoint_overlap_and_notices_an_update(self):
        today = datetime.now(UTC).date()
        self.store.save(dict(DEMO, end=str(today - 2 * ONE_DAY)))
        provider = Provider()
        self.store.enqueue("backfill")
        collect(self.store, provider, self.store.claim())
        self.store.decide(self.store.work_id(provider.ids[0]), "included")
        provider.ids.append(str(int(provider.ids[0]) + 1))
        provider.count = 2
        provider.title_prefix = "Updated"
        worker = Worker(self.store, provider, 0.05)
        thread = Thread(target=worker.run)
        thread.start()
        try:
            deadline = monotonic() + 3
            while monotonic() < deadline:
                _, counts, _, runs, paths, _ = self.store.view("all")
                if runs[0]["kind"] == "incremental" and runs[0]["state"] == "complete":
                    break
                sleep(0.02)
        finally:
            worker.stop.set()
            worker.wake.set()
            thread.join(timeout=2)
        self.assertEqual((runs[0]["kind"], runs[0]["state"]), ("incremental", "complete"))
        self.assertEqual((runs[0]["start"], runs[0]["end"]), (str(today - 8 * ONE_DAY), str(today)))
        self.assertEqual((runs[0]["new_count"], runs[0]["changed_count"]), (1, 1))
        self.assertEqual(counts, {"included": 1, "pending": 1})
        self.assertEqual(len(paths[self.store.work_id(provider.ids[0])]), 2)
        self.assertIn("[mdat]", provider.calls[-2][1]["term"])
        self.assertEqual(len(json.loads(runs[0]["pmids"])), 2)
        self.assertIsNone(self.store.enqueue("incremental", today=today))


if __name__ == "__main__":
    unittest.main()
