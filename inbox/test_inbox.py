import json
import os
import sqlite3
import subprocess
import sys
import unittest
from datetime import UTC, date, datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from .demo import DEMO
from research.m0.collection.verify import IncompleteWindow

from .classification import classification_snapshot
from .maintenance import apply_publication_types
from .pubmed import BATCH_SIZE, MAX_HITS, ONE_DAY, PAGE_SIZE, PubMed
from .store import Store
from .test_classification import (
    CHINESE_CONSENSUS_INTERPRETATION, CHINESE_CONSENSUS_WITH_BASIS, ENGLISH_CONSENSUS_WITH_BASIS, GUIDELINE_ADHERENCE,
    HUMAN_TRIAL_WITH_CONDITION, MOUSE_TRIAL_WITH_HUMAN_BACKGROUND,
)
from .web import page
from .worker import Worker, collect


class Provider(PubMed):
    def __init__(self, size=1):
        # Reserved here as synthetic identifiers. No network requests are made.
        self.ids = [str(900_000_000 + i) for i in range(size)]
        self.calls = []
        self.title_prefix = "Synthetic article"
        self.publication_types = {}
        self.count = size

    def request(self, endpoint, params):
        self.calls.append((endpoint, params))
        if endpoint == "esearch.fcgi":
            return {"esearchresult": {"count": str(self.count), "retstart": "0", "idlist": self.ids}}, "search-sha"
        ids = params["id"].split(",")
        return {"result": {"uids": ids, **{
            pmid: {"uid": pmid, "title": f"{self.title_prefix} {pmid}", "pubdate": "2025",
                   "sortpubdate": "2025/01/01 00:00", "source": "Fixture",
                   **self.publication_types.get(pmid, {})} for pmid in ids
        }}}, "summary-sha"


class WindowProvider(PubMed):
    """Date-aware provider with independently reported window/page responses."""

    def __init__(self, days):
        self.days = dict(days)
        self.ids = []
        self.trace = []
        self.reported = {}
        self.pages = {}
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
        dates = term.split(" AND ")[-1].removeprefix("(").split("[crdt]", 1)[0]
        first, last = [date.fromisoformat(part.replace("/", "-")) for part in dates.split(":")]
        window = list(dict.fromkeys(pmid for day in sorted(self.by_day) if first <= day <= last
                                    for pmid in self.by_day[day]))
        offset, size = params["retstart"], params["retmax"]
        count = self.reported.get((first, last, offset), len(window))
        page = self.pages.get((first, last, offset), window[offset:offset + size])
        self.trace.append({"window": [str(first), str(last)], "offset": offset, "count": count, "term": term})
        return {"esearchresult": {"count": str(count), "retstart": str(offset), "idlist": page}}, "window-sha"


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

    def test_incremental_worker_uses_existing_summaries_for_shared_classification(self):
        other = self.store.for_topic(2)
        other.save(dict(DEMO, name="Fixture B"))
        for topic in (self.store, other):
            topic.enqueue("backfill")
            collect(self.store, Provider(0), self.store.claim())

        provider = Provider(14)
        (review, imported, updated, unknown, trial, statement, guideline_review, human, mouse, adherence,
         human_with_condition, chinese, english, interpretation) = provider.ids
        titles = {
            trial: "Canine osteoarthritis: a randomized clinical trial",
            statement: "基于系统综述的专家共识",
            guideline_review: "A systematic review of clinical practice guidelines",
            human: "From mouse models to a randomized controlled trial in older adults",
            mouse: MOUSE_TRIAL_WITH_HUMAN_BACKGROUND,
            adherence: GUIDELINE_ADHERENCE,
            human_with_condition: HUMAN_TRIAL_WITH_CONDITION,
            chinese: CHINESE_CONSENSUS_WITH_BASIS,
            english: ENGLISH_CONSENSUS_WITH_BASIS,
            interpretation: CHINESE_CONSENSUS_INTERPRETATION,
        }
        new_types = {
            trial: ["Randomized Controlled Trial", "Clinical Trial, Veterinary"],
            statement: ["Review", "Consensus Development Conference"],
            guideline_review: ["Review", "Practice Guideline"],
            adherence: ["Systematic Review", "Meta-Analysis"],
            chinese: ["Review"],
            english: ["Review"],
            interpretation: ["Review"],
        }
        client = PubMed()
        client.contact = None
        client.min_interval = 0

        def increment(topic, today):
            run_id = topic.enqueue("incremental", today=today, manual=True)
            worker = Worker(self.store, client, interval=0, tracking_interval=0)
            provider.calls.clear()

            def replay(request, *, timeout):
                url = urlsplit(request.full_url)
                params = {key: values[0] for key, values in parse_qs(url.query).items()}
                endpoint = url.path.rsplit("/", 1)[-1]
                payload, _ = provider.request(endpoint, params)
                if endpoint == "esummary.fcgi":
                    for pmid, title in titles.items():
                        payload["result"][pmid]["title"] = title
                return BytesIO(json.dumps(payload).encode())

            with patch.object(client.opener, "open", side_effect=replay) as requests, \
                    patch.object(worker.wake, "wait", side_effect=lambda _: worker.stop.set()):
                worker.run()
            self.assertEqual(requests.call_count, 2)
            (search, search_params), (summary, summary_params) = provider.calls
            self.assertEqual((search, summary), ("esearch.fcgi", "esummary.fcgi"))
            self.assertIn("[crdt]", search_params["term"])
            self.assertIn("[mdat]", search_params["term"])
            self.assertEqual((summary_params["id"], summary_params["version"]),
                             (",".join(provider.ids), "2.0"))
            with topic.connection() as db:
                run = db.execute("SELECT state,new_count,changed_count FROM run WHERE id=?", (run_id,)).fetchone()
                self.assertEqual(run["state"], "complete")
                self.assertEqual(db.execute("SELECT count(*) FROM discovery WHERE run_id=?", (run_id,)).fetchone()[0],
                                 len(provider.ids))
            return run["new_count"], run["changed_count"]

        provider.publication_types = {
            review: {"pubtype": [" Review ", "Journal Article", "REVIEW"]},
            updated: {"pubtype": []},
            **{pmid: {"pubtype": types} for pmid, types in new_types.items()},
        }
        self.assertEqual(increment(self.store, date(2030, 1, 1)), (len(provider.ids), 0))
        ids = {pmid: self.store.work_id(pmid) for pmid in provider.ids}
        before = {row["id"]: row for row in self.store.catalog()}
        expected_types = {unknown: "unclassified", trial: "unclassified", statement: "consensus",
                          guideline_review: "synthesis", human: "clinical", mouse: "unclassified",
                          adherence: "synthesis", human_with_condition: "clinical",
                          chinese: "consensus", english: "consensus", interpretation: "synthesis"}
        self.assertEqual({pmid: before[wid]["literature_type"] for pmid, wid in ids.items()},
                         expected_types | {review: "synthesis", imported: "unclassified", updated: "unclassified"})
        self.store.revise_classification(
            ids[review], "resource", ("clinical",), expected_snapshot=classification_snapshot(before[ids[review]]),
        )
        self.store.decide(ids[review], "included")
        metadata = self.path.with_name("fixture-types.json")
        metadata.write_text(json.dumps([{"pmid": imported, "publication_types": ["Review"]}]), encoding="utf-8")
        self.assertEqual(apply_publication_types(self.path, metadata), {"matched": 1, "updated": 1})

        provider.publication_types = {imported: {"pubtype": []}, updated: {"pubtype": ["Review"]}}
        self.assertEqual(increment(other, date(2030, 1, 1)), (len(provider.ids), 1))
        other.decide(ids[review], "skipped")
        self.assertEqual(increment(other, date(2030, 1, 2)), (0, 0))

        reopened = Store(self.path)
        other = reopened.for_topic(2)
        expected_types.update({review: "resource", imported: "synthesis", updated: "synthesis"})
        expected = {ids[pmid]: kind for pmid, kind in expected_types.items()}
        for papers in (reopened.catalog(), reopened.view("all", history=True)[2],
                       other.view("all", history=True)[2]):
            self.assertEqual(len(papers), len(provider.ids))
            by_id = {row["id"]: row for row in papers}
            self.assertEqual({work: row["literature_type"] for work, row in by_id.items()}, expected)
            for pmid, tags in ((review, ("clinical",)), (trial, ("animal", "rct")),
                               (human, ("clinical", "animal", "rct")), (mouse, ("animal", "rct")),
                               (adherence, ("clinical", "meta_analysis")), (human_with_condition, ("clinical", "rct")),
                               (chinese, ()), (english, ()), (interpretation, ())):
                self.assertEqual(by_id[ids[pmid]]["tags"], tags)
        self.assertEqual(reopened.view("all", history=True)[1], {"included": 1, "pending": len(provider.ids) - 1})
        self.assertEqual(other.view("all", history=True)[1], {"skipped": 1, "pending": len(provider.ids) - 1})
        metadata.write_text(json.dumps([
            {"pmid": pmid, "publication_types": new_types.get(pmid, [])} for pmid in (*new_types, human_with_condition)
        ]), encoding="utf-8")
        self.assertEqual(apply_publication_types(self.path, metadata), {"matched": 8, "updated": 0})
        with reopened.connection() as db:
            observed = {row["id"]: (json.loads(row["publication_types"]), row["automatic_type"])
                        for row in db.execute("SELECT id,publication_types,automatic_type FROM work")}
        self.assertEqual(observed, {
            ids[review]: (["journal article", "review"], "synthesis"),
            ids[imported]: (["review"], "synthesis"),
            ids[updated]: (["review"], "synthesis"),
            ids[unknown]: ([], "unclassified"),
            ids[trial]: (["clinical trial, veterinary", "randomized controlled trial"], "unclassified"),
            ids[statement]: (["consensus development conference", "review"], "consensus"),
            ids[guideline_review]: (["practice guideline", "review"], "synthesis"),
            ids[human]: ([], "clinical"),
            ids[mouse]: ([], "unclassified"),
            ids[adherence]: (["meta-analysis", "systematic review"], "synthesis"),
            ids[human_with_condition]: ([], "clinical"),
            ids[chinese]: (["review"], "consensus"),
            ids[english]: (["review"], "consensus"),
            ids[interpretation]: (["review"], "synthesis"),
        })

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
provider = Provider(BATCH_SIZE + 1)
provider.publication_types = {provider.ids[0]: {"pubtype": ["Review"]}}
collect(store, provider, store.claim())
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
        self.assertEqual(next(p for p in papers if p["pmid"] == provider.ids[0])["literature_type"], "synthesis")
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
        self.assertEqual([row for row in trace if row["window"] == ["2025-01-01", "2025-01-05"]],
                         [{"window": ["2025-01-01", "2025-01-05"], "offset": 0,
                           "count": 10_000, "returned": PAGE_SIZE, "sha256": "window-sha"}])

    def test_rejects_parent_reporting_6001_when_children_only_return_6000(self):
        first, second, end = (date(2025, 1, day) for day in (1, 2, 3))
        provider = WindowProvider({first: 3000, second: 3000})
        provider.reported[first, second, 0] = 6001
        with self.assertRaisesRegex(IncompleteWindow, "唯一编号数 6000 与报告计数 6001 不符"):
            provider.search("fixture", first, end, "incremental")

    def test_rejects_same_count_split_missing_pmid_seen_on_parent_first_page(self):
        first, second, end = (date(2025, 1, day) for day in (1, 2, 3))
        provider = WindowProvider({first: 3000, second: 3001})
        provider.pages[first, second, 0] = ["9001", *provider.ids[1:PAGE_SIZE]]
        with self.assertRaisesRegex(IncompleteWindow, "子窗并集缺少父窗首屏中的 1 个编号"):
            provider.search("fixture", first, end, "incremental")

    def test_worker_rejects_nested_parent_first_page_anomalies_and_retries_overlap(self):
        first, second, third, fourth, end = (date(2025, 1, day) for day in range(1, 6))
        config = dict(DEMO, start=str(first), end=str(first))
        self.store.save(config)
        other = self.store.for_topic(2)
        other.save(dict(config, name="Fixture B"))
        for topic in (self.store, other):
            topic.enqueue("backfill")
            collect(topic, Provider(0), topic.claim())

        provider = WindowProvider({first: 2, second: 1, third: 1, fourth: 1})
        shared = provider.by_day[first][0]
        provider.by_day[second].insert(0, shared)
        run_id = self.store.enqueue("incremental", today=end)
        worker = Worker(self.store, provider, 0, tracking_interval=0)
        parent = (first, second, 0)
        failures = (
            ([shared, "9001"], "子窗并集缺少父窗首屏中的 1 个编号"),
            ([shared, shared], "父窗首屏返回重复编号"),
            ([shared], "父窗首屏返回 1 条，预期 2 条"),
        )
        with (patch("inbox.pubmed.LEAF_LIMIT", 2), patch("inbox.pubmed.PAGE_SIZE", 2),
              patch.object(worker.wake, "wait", side_effect=lambda timeout: worker.stop.set()),
              patch.object(provider, "summaries", wraps=provider.summaries) as summaries):
            for page, message in failures:
                with self.subTest(message=message):
                    provider.pages[parent] = page
                    worker.stop.clear()
                    worker.run()
                    with self.store.connection() as db:
                        run = db.execute("SELECT * FROM run WHERE id=?", (run_id,)).fetchone()
                        self.assertEqual(run["state"], "failed")
                        self.assertEqual(run["error"], f"拆窗 {first} 至 {third}：{message}")
                        self.assertEqual((run["pmids"], run["search_sha"], run["new_count"]), (None, None, None))
                        for table in ("staging", "batch", "work", "identifier", "topic_work", "discovery"):
                            self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
                    self.assertEqual([row["checkpoint"] for row in self.store.overview()[1]], [str(second)] * 2)
                    summaries.assert_not_called()
                    self.store.retry(run_id)

            del provider.pages[parent]
            worker.stop.clear()
            worker.run()
            summaries.assert_called_once_with(provider.ids)

        run = self.store.view("all")[3][0]
        self.assertEqual((run["id"], run["state"], run["new_count"]), (run_id, "complete", 5))
        self.assertEqual(json.loads(run["pmids"]), provider.ids)
        self.assertEqual([row["checkpoint"] for row in self.store.overview()[1]], [str(end), str(second)])
        with self.store.connection() as db:
            for table in ("work", "identifier", "topic_work", "discovery"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 5)
        self.assertEqual([paper["pmid"] for paper in self.store.view("all")[2]].count(shared), 1)
        self.assertEqual(self.store.view("all")[1], {"pending": 5})

    def test_nested_incremental_split_rejects_gaps_and_replays_overlap_once(self):
        first, second, third, fourth, end = (date(2025, 1, day) for day in range(1, 6))
        config = dict(DEMO, start=str(first), end=str(first))
        self.store.save(config)
        other = self.store.for_topic(2)
        other.save(dict(config, name="Fixture B"))
        for topic in (self.store, other):
            topic.enqueue("backfill")
            collect(topic, Provider(0), topic.claim())

        # PMID created on day one, modified on day two. Their union totals three,
        # while the independently counted leaf windows each contain two.
        provider = WindowProvider({first: 2, second: 1, third: 1, fourth: 1})
        shared = provider.by_day[first][0]
        provider.by_day[second].insert(0, shared)
        run_id = self.store.enqueue("incremental", today=end)
        with patch("inbox.pubmed.LEAF_LIMIT", 2), patch("inbox.pubmed.PAGE_SIZE", 2):
            for (last, reported, found) in ((second, 4, 3), (fourth, 6, 5)):
                with self.subTest(parent_end=last):
                    provider.reported[first, last, 0] = reported
                    with self.assertRaisesRegex(IncompleteWindow, f"唯一编号数 {found} 与报告计数 {reported} 不符"):
                        collect(self.store, provider, self.store.claim())
                    self.store.fail(run_id, "synthetic parent mismatch")
                    self.assertEqual(self.store.view("all")[3][0]["state"], "failed")
                    with self.store.connection() as db:
                        self.assertEqual([row[0] for row in db.execute("SELECT end FROM checkpoint ORDER BY version")],
                                         [str(second), str(second)])
                        self.assertIsNone(db.execute("SELECT pmids FROM run WHERE id=?", (run_id,)).fetchone()[0])
                        for table in ("staging", "work", "topic_work", "discovery"):
                            self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
                    del provider.reported[first, last, 0]
                    self.store.retry(run_id)
            collect(self.store, provider, self.store.claim())
            self.assertEqual(self.store.view("all")[3][0]["new_count"], 5)
            self.store.decide(self.store.work_id(shared), "included")
            replay_id = self.store.enqueue("incremental", today=end + ONE_DAY)
            collect(self.store, provider, self.store.claim())
        self.assertTrue(all("[crdt] OR " in row["term"] and "[mdat]" in row["term"] for row in provider.trace))
        self.assertEqual(self.store.view("all")[1], {"included": 1, "pending": 4})
        self.assertEqual(self.store.view("all")[3][0]["new_count"], 0)
        with self.store.connection() as db:
            self.assertEqual([row[0] for row in db.execute("SELECT end FROM checkpoint ORDER BY version")],
                             [str(end + ONE_DAY), str(second)])
            for completed_id in (run_id, replay_id):
                ids = json.loads(db.execute("SELECT pmids FROM run WHERE id=?", (completed_id,)).fetchone()[0])
                self.assertEqual(ids.count(shared), 1)
                self.assertEqual(len(ids), 5)
            for table in ("work", "topic_work"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 5)

    def test_split_keeps_single_day_and_leaf_page_rejections(self):
        start, end = date(2025, 1, 1), date(2025, 1, 2)
        for failure, message in (("single day", "无法再拆窗"), ("drift", "报告计数发生变化"),
                                 ("duplicate", "分页返回重复编号")):
            with self.subTest(failure=failure), patch("inbox.pubmed.PAGE_SIZE", 2):
                provider = WindowProvider({start: 3})
                request = provider.request

                def altered_page(endpoint, params):
                    payload, sha = request(endpoint, params)
                    if params["retstart"] == 2 and failure == "duplicate":
                        payload["esearchresult"]["idlist"] = provider.ids[:1]
                    return payload, sha

                provider.reported[start, start, 2] = 4 if failure == "drift" else 3
                with patch.object(provider, "request", side_effect=altered_page), \
                        patch("inbox.pubmed.LEAF_LIMIT", 2 if failure == "single day" else 3):
                    with self.assertRaisesRegex(IncompleteWindow, message):
                        provider.search("fixture", start, end, "incremental")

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
