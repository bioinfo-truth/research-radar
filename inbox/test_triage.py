import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from .demo import DEMO
from .pubmed import Paper
from .store import Store
from .test_citations import FakeCitations, record
from .triage import VERSION, _concepts, screen
from .triage_model import InvalidJudgment, LocalModel, ModelUnavailable, grounded_result
from .web import effective_tier, page
from .worker import collect_citations

TOPIC = dict(DEMO, name="Exercise for asthma", scope="Human asthma exercise studies",
             criteria="Prioritize patient outcomes. Reviews are background.",
             query='(exercise[tiab] OR "aerobic training"[tiab]) AND asthma[tiab]')
PRIMARY = "Effect of aerobic training in patients with asthma: a pilot trial"
BACKGROUND = "Exercise interventions for asthma: a systematic review"
AMBIGUOUS = "Exercise and asthma outcomes"
RELEVANT = {"r": "D", "c": "A", "h": "Y"}
UNCERTAIN = {"r": "U", "c": "U", "h": "U"}
OUTSIDE = {"r": "N", "c": "U", "h": "U"}


class Model:
    version = "local-chat-test:synthetic"

    def __init__(self, callback=lambda _: RELEVANT):
        self.callback = callback
        self.calls = []

    def screen(self, topic, title):
        self.calls.append(title)
        return grounded_result(topic, title, self.callback(title))


class TriageTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "triage.sqlite3"
        self.store = Store(self.path)
        self.store.save(TOPIC)

    def pubmed(self, *papers):
        run = self.store.enqueue("backfill")
        self.store.claim()
        self.store.snapshot(run, [p.pmid for p in papers], "search")
        self.store.stage(run, 0, papers, "payload")
        self.store.complete(run)

    def paper(self, pmid, title, doi=None):
        return Paper(pmid, title, "2024", "2024-01-01", "Synthetic", doi)

    def read(self, pmid="1", model=None, history=False):
        _, _, papers, _, _, _ = self.store.view("all", history=history,
                                                model_version=model.version if model else None)
        return next(paper for paper in papers if paper["pmid"] == pmid)

    def test_today_cold_inbox_matches_normal_tiers_without_caching(self):
        self.pubmed(self.paper("1", PRIMARY), self.paper("2", BACKGROUND))

        def dump():
            with self.store.connection() as db:
                return list(db.iterdump())

        before = dump()
        for _ in range(2):
            html = page(self.store, "all", "test", history=True, origin="topic=1&group=new&work=1")
            for label, count in (("优先阅读", 1), ("背景", 1), ("待核", 0)):
                self.assertIn(f"{label} <span>{count}</span>", html)
            self.assertEqual(dump(), before)
        cold = self.store.view("all", history=True, refresh=False)[2]
        self.assertEqual(dump(), before)
        warm = self.store.view("all", history=True)[2]
        self.assertEqual({p["id"]: effective_tier(p) for p in cold},
                         {p["id"]: effective_tier(p) for p in warm})

    def test_rules_and_model_distinguish_uncertainty_from_negative(self):
        self.assertEqual(_concepts(TOPIC["query"]), [["exercise", "aerobic training"], ["asthma"]])
        self.assertFalse(_concepts("A AND B OR C"))
        self.assertFalse(_concepts("A NOT B"))
        self.assertEqual([screen(TOPIC, title, "resolved")[0] for title in
                          (PRIMARY, BACKGROUND, AMBIGUOUS)], ["priority", "background", "review"])
        for judgment, reason in ((UNCERTAIN, "模型无法确认"), (OUTSIDE, "模型判断范围外")):
            with self.subTest(judgment=judgment):
                self.pubmed(self.paper("1", PRIMARY))
                model = Model(lambda _: judgment)
                self.store.retry_triage(1, model.version)
                with self.store.connection(write=True) as db:
                    db.execute("DELETE FROM triage_result WHERE engine=?", (model.version,))
                self.assertTrue(self.store.screen_one(model))
                paper = self.read(model=model)
                screening = paper["triage"]
                self.assertEqual((effective_tier(paper), screening["auto"]["engine"]), ("priority", VERSION))
                self.assertEqual(screening["model"]["tier"], "review")
                self.assertIn(reason, screening["model"]["reason"])
                markup = page(self.store, "priority", "test", model_version=model.version)
                self.assertIn(reason, markup)
                self.assertIn("离线题名规则", markup)

    def test_revision_and_reading_survive_new_version_and_late_model_result(self):
        self.pubmed(self.paper("1", PRIMARY))
        work_id = self.store.work_id("1")

        def steer(_):
            self.store.revise_triage(work_id, 1, "background", "Read as context")
            self.store.decide(work_id, "included")
            self.store.save(dict(TOPIC, criteria="Prioritize safety. Human studies."))
            return RELEVANT

        model = Model(steer)
        self.assertTrue(self.store.screen_one(model))
        with self.store.connection() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM triage_result WHERE engine=?", (model.version,)).fetchone())
        self.pubmed(self.paper("1", PRIMARY))
        latest = Model()
        self.assertTrue(self.store.screen_one(latest))
        self.store = Store(self.path)
        self.pubmed(self.paper("1", PRIMARY))
        self.assertFalse(self.store.screen_one(latest))
        paper = self.read(model=latest)
        self.assertEqual((paper["decision"], effective_tier(paper)), ("included", "background"))
        self.assertEqual(paper["triage"]["auto"]["version"], 2)
        self.assertEqual(paper["triage"]["revisions"][0]["version"], 1)
        self.store.revise_triage(work_id, 2, "auto", "")
        self.assertEqual(effective_tier(self.read(model=latest)), "priority")
        self.assertEqual(self.read(model=latest)["decision"], "included")

    def test_candidate_failure_retries_without_recollection_or_repeat_scoring(self):
        self.pubmed(self.paper("1", PRIMARY), self.paper("2", BACKGROUND))

        def invalid(title):
            if title == BACKGROUND:
                raise InvalidJudgment("bad fixture")
            return RELEVANT

        model = Model(invalid)
        self.assertTrue(self.store.screen_one(model))
        self.assertTrue(self.store.screen_one(model))
        self.assertFalse(self.store.screen_one(model))
        self.assertEqual(effective_tier(self.read("2", model)), "background")
        self.assertEqual(self.read("2", model)["triage"]["error"], "bad fixture")
        html = page(self.store, "all", "fixture", model_version=model.version)
        for text in ("bad fixture", "重试失败的初筛", 'action="/decision"', "当前可读题录未提供摘要"):
            self.assertIn(text, html)
        self.store = Store(self.path)
        self.store.retry_triage(1, model.version)
        model = Model(lambda _: {"r": "D", "c": "R", "h": "U"})
        self.assertTrue(self.store.screen_one(model))
        self.assertEqual(model.calls, [BACKGROUND])
        self.assertFalse(self.store.screen_one(model))
        self.assertEqual(self.read("2", model)["triage"]["auto"]["engine"], model.version)
        self.assertEqual(len(self.store.view("all")[3]), 1)

    def test_unavailable_model_pauses_until_explicit_retry(self):
        self.pubmed(self.paper("1", PRIMARY), self.paper("2", AMBIGUOUS))

        def unavailable(_):
            raise ModelUnavailable("offline fixture")

        model = Model(unavailable)
        self.assertTrue(self.store.screen_one(model))
        self.assertFalse(self.store.screen_one(model))
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(effective_tier(self.read("1", model)), "priority")
        self.store.retry_triage(1, model.version)
        self.assertTrue(self.store.screen_one(Model()))

    def test_interruption_resumes_at_last_committed_candidate(self):
        self.pubmed(self.paper("1", PRIMARY), self.paper("2", BACKGROUND))
        fixture = """
import os,sys
from inbox.test_triage import Model, Store
store = Store(sys.argv[1])
store.screen_one(Model())
os._exit(73)
"""
        process = subprocess.run([sys.executable, "-c", fixture, str(self.path)], timeout=10)
        self.assertEqual(process.returncode, 73)
        self.store = Store(self.path)
        model = Model()
        self.assertTrue(self.store.screen_one(model))
        self.assertFalse(self.store.screen_one(model))
        self.assertEqual(len(model.calls), 1)

    def test_pubmed_supplies_late_doi_and_merges_all_user_history(self):
        self.store.add_seed({"pmid": "100", "title": "Synthetic seed", "direction": "Test", "reason": "Test"})
        client = FakeCitations()
        client.add(100, "openalex", "backward", [{"records": (
            record("openalex", "W1", doi="10.1000/bridge", title=PRIMARY),), "total": 1}])
        self.store.enqueue_citation()
        collect_citations(self.store, client, self.store.claim_citation())
        other = self.store.view("all")[2][0]["id"]
        self.pubmed(self.paper("1", PRIMARY))
        pmid_work = self.store.work_id("1")
        self.store.decide(other, "included")
        self.store.decide(pmid_work, "skipped")
        self.store.revise_triage(other, 1, "priority", "Separate candidate A")
        self.store.revise_triage(pmid_work, 1, "background", "Separate candidate B")
        self.pubmed(self.paper("1", PRIMARY, "https://doi.org/10.1000/BRIDGE"))
        _, _, papers, _, paths, _ = self.store.view("all")
        self.assertEqual(len(papers), 1)
        paper = papers[0]
        self.assertEqual({path["kind"] for path in paths[paper["id"]]}, {"citation", "pubmed"})
        self.assertEqual(sum(len(path["run_ids"]) for path in paths[paper["id"]]), 3)
        self.assertEqual({event["decision"] for event in paper["reading_events"]}, {"included", "skipped"})
        self.assertEqual(paper["reading_conflict"], 1)
        self.assertEqual(effective_tier(paper), "review")
        self.assertEqual(len(paper["triage"]["revisions"]), 2)
        self.pubmed(self.paper("2", AMBIGUOUS))
        self.assertNotEqual(self.store.work_id("2"), pmid_work)
        self.store.decide(pmid_work, "skipped")
        self.store.revise_triage(pmid_work, 1, "priority", "Resolved manually")
        self.assertEqual(self.read("1")["reading_conflict"], 0)
        self.assertEqual(self.read("1")["decision"], "skipped")
        self.assertEqual(effective_tier(self.read("1")), "priority")
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM triage_revision").fetchone()[0], 3)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_local_client_rejects_remote_urls(self):
        for endpoint in ("https://127.0.0.1:8000", "http://example.org:8000",
                         "http://user:key@127.0.0.1:8000", "http://127.0.0.1:8000/redirect"):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                LocalModel(endpoint, "fixture")
        self.assertTrue(LocalModel("http://127.0.0.1:8000", "fixture").version.endswith(":fixture"))
