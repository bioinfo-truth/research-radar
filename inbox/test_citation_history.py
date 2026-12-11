"""Isolated replay of the public #56 count structure and citation receipts."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.request import ProxyHandler, build_opener

from .__main__ import InboxServer
from .citations import CitationError
from .demo import DEMO
from .store import Store
from .test_citations import FakeCitations, record
from .test_inbox import Provider
from .worker import Worker, collect, collect_citations

SEED = "39530534"
SECOND = "900009999"


class CitationHistoryTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / "isolated.sqlite3")
        self.store.save(DEMO)
        self.add_seed(self.store, SEED)
        self.clock = 1_800_000_000

    @staticmethod
    def add_seed(store, pmid):
        store.add_seed({"pmid": pmid, "title": f"Fixture seed {pmid}", "direction": "Fixture",
                        "reason": "Synthetic selection", "tracking": 1, "tracking_reason": "Fixture tracking"})

    def setup_topic_candidates(self, store, pmids):
        provider = Provider(len(pmids))
        provider.ids = pmids
        store.enqueue("backfill")
        collect(store, provider, store.claim(topic_id=store.topic_id))

    def run_tracking(self, client, store=None):
        store = store or self.store
        store.schedule_tracking(10, now=self.clock)
        self.clock += 10
        store.schedule_tracking(10, now=self.clock)
        run = store.claim_citation(topic_id=store.topic_id)
        collect_citations(store, client, run)
        return store.citation_runs(run_id=run["id"])[0]

    @staticmethod
    def set_results(client, source, seed, pmids, *, degraded=False, direction="forward"):
        records = tuple(record(source, f"fixture:{pmid}", pmid=pmid, date="2025-06-01") for pmid in pmids)
        client.add(seed, source, direction, [{"records": records, "total": len(records), "degraded": degraded}])

    def assert_counts(self, receipt, *, works, intake, baseline, later, confirmed_later=None):
        self.assertEqual((receipt["observed_works"], receipt["first_intakes"]), (works, intake))
        coverage = receipt["coverage"]
        self.assertEqual((coverage["baseline"], coverage["later"]), (baseline, later))
        if confirmed_later is not None:
            self.assertEqual(coverage["confirmed_later"], confirmed_later)

    def test_39530534_count_replay_and_topic_page(self):
        known = [f"90000000{index}" for index in range(6)]
        baseline = known[:5] + [str(900_001_000 + index) for index in range(36)]
        existing, novel = known[-1], "900002001"
        self.setup_topic_candidates(self.store, known)
        self.store.decide(self.store.work_id(existing), "included")
        self.store.revise_triage(self.store.work_id(existing), 1, "background", "Manual fixture decision")
        b = self.store.for_topic(2)
        b.save(dict(DEMO, name="Fixture B"))
        self.setup_topic_candidates(b, [novel])
        b.decide(b.work_id(novel), "skipped")
        self.add_seed(b, SEED)

        client = FakeCitations()
        self.set_results(client, "europepmc", SEED, baseline[:28])
        self.set_results(client, "openalex", SEED, baseline)
        first = self.run_tracking(client)
        self.assertEqual([(task["total"], task["fetched"], task["unique_count"], task["is_baseline"])
                          for task in first["tasks"]], [(28, 28, 28, True), (41, 41, 41, True)])
        self.assert_counts(first, works=41, intake=36, baseline=41, later=None)
        self.store = Store(self.store.path)
        repeated = self.run_tracking(client)
        self.assertEqual(repeated["state"], "complete")
        self.assert_counts(repeated, works=41, intake=0, baseline=0, later=0)

        self.set_results(client, "europepmc", SEED, baseline[:28] + [existing])
        self.set_results(client, "openalex", SEED, baseline + [existing, novel])
        later = self.run_tracking(client)
        self.assert_counts(later, works=43, intake=1, baseline=0, later=2)
        _, _, papers, _, paths, _, receipts = self.store.view("all", with_citations=True, citation_detail=later["id"])
        self.assertEqual(len(papers), 43)
        by_pmid = {paper["pmid"]: paper for paper in papers}
        self.assertEqual(by_pmid[existing]["decision"], "included")
        self.assertEqual(by_pmid[existing]["triage"]["revisions"][0]["reason"], "Manual fixture decision")
        self.assertEqual(by_pmid[novel]["arrival"], "tracking")
        self.assertEqual((b.view("all")[2][0]["decision"], b.citation_runs()), ("skipped", []))
        first_b = self.run_tracking(client, b)
        self.assert_counts(first_b, works=43, intake=42, baseline=43, later=None)

        run = receipts[0]
        self.assertEqual(sum(row["status"] == "later" for work in run["works"] for row in work["relations"]), 2)
        self.assertEqual(sum(work["intake"] == "first" for work in run["works"]), 1)
        for pmid in (existing, novel):
            work_id = by_pmid[pmid]["id"]
            detail = next(work for work in run["works"] if work["id"] == work_id)
            self.assertEqual(detail["relations"][0]["event_run"], later["id"])
            self.assertEqual(detail["first_observed_at"], by_pmid[pmid]["first_observed_at"])
            for path in (path for path in paths[work_id] if path["kind"] == "citation"):
                self.assertEqual(path["relation"]["event_run"], detail["relations"][0]["event_run"])

        with InboxServer(0, self.store, Worker(self.store, None, 0, offline=True)) as server:
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                opener = build_opener(ProxyHandler({}))
                url = f"http://127.0.0.1:{server.server_port}"
                with opener.open(url + "/?filter=all", timeout=5) as response:
                    html = response.read().decode()
                self.assertIn("基线 41 条关系 · 后续首次发现 未知 · 首次入题 36 篇", html)
                self.assertIn("基线 0 条关系 · 后续首次发现 0 条关系 · 首次入题 0 篇", html)
                self.assertIn("基线 0 条关系 · 后续首次发现 2 条关系 · 首次入题 1 篇", html)
                self.assertIn("发表日期 2025-06-01", html)
                self.assertIn("引用建立日期未知", html)
                self.assertIn(f'跟踪后首次看到 #{later["id"]}', html)
                drilldown = f'/?filter=all&scope=history&citation_run={later["id"]}'
                self.assertIn(drilldown.replace("&", "&amp;"), html)
                with opener.open(url + drilldown, timeout=5) as response:
                    detail_html = response.read().decode()
                self.assertIn("本轮首次入题", detail_html)
                self.assertIn("原已在课题", detail_html)
                work_url = f'/?filter=all&amp;scope=history#work-{by_pmid[novel]["id"]}'
                self.assertIn(work_url, detail_html)
                with opener.open(url + f'/?topic=2&citation_run={later["id"]}', timeout=5) as response:
                    other = response.read().decode()
                self.assertIn("基线 43 条关系", other)
                self.assertNotIn("后续首次发现 2 条关系", other)
                self.assertNotIn("<details open><summary>本轮候选明细", other)
            finally:
                server.shutdown()
                thread.join(timeout=5)
        with self.store.connection() as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_new_seed_partial_coverage_and_late_failed_group_retry(self):
        client = FakeCitations()
        existing, source_only, new = "900002011", "900002012", "900002013"
        self.set_results(client, "europepmc", SEED, [existing])
        self.set_results(client, "openalex", SEED, [existing])
        self.run_tracking(client)
        self.store.save(dict(DEMO, name="Fixture revision"))
        self.add_seed(self.store, SECOND)
        key = ("openalex", SECOND, "forward")
        client.failures[key] = CitationError("Synthetic failure")
        self.set_results(client, "europepmc", SECOND, [existing], degraded=True)
        partial = self.run_tracking(client)
        self.assertEqual(partial["state"], "partial")
        self.assert_counts(partial, works=1, intake=0, baseline=0, later=None)
        tasks = [task for task in partial["tasks"] if task["seed_pmid"] == SECOND]
        self.assertEqual([(task["state"], task["baseline_run"]) for task in tasks],
                         [("incomplete", None), ("failed", None)])

        self.set_results(client, "europepmc", SECOND, [existing])
        recovered_source = self.run_tracking(client)
        self.assert_counts(recovered_source, works=1, intake=0, baseline=1, later=None)
        self.set_results(client, "openalex", SECOND, [existing, source_only])
        del client.failures[key]
        self.store.retry_citation(partial["id"])
        client.calls.clear()
        collect_citations(self.store, client, self.store.claim_citation())
        retried = self.store.citation_runs(run_id=partial["id"])[0]
        self.assertEqual(client.calls, [("openalex", SECOND, "forward", None)])
        self.assert_counts(retried, works=2, intake=1, baseline=1, later=None)
        tasks = [task for task in retried["tasks"] if task["seed_pmid"] == SECOND]
        self.assertTrue(tasks[1]["is_baseline"])
        _, _, _, _, _, _, receipts = self.store.view("all", history=True, with_citations=True,
                                                    citation_detail=recovered_source["id"])
        earlier = next(run for run in receipts if run["id"] == recovered_source["id"])
        relation = next(relation for relation in earlier["works"][0]["relations"] if relation["seed"] == SECOND)
        self.assertEqual((relation["kind"], relation["first_run"], relation["event_run"]),
                         ("baseline", partial["id"], recovered_source["id"]))
        self.assert_counts(self.run_tracking(client), works=2, intake=0, baseline=0, later=0)

        self.set_results(client, "europepmc", SECOND, [existing, new], degraded=True)
        client.failures[key] = CitationError("Synthetic failure after baseline")
        incomplete = self.run_tracking(client)
        self.assertEqual(incomplete["state"], "partial")
        self.assert_counts(incomplete, works=2, intake=1, baseline=0, later=None, confirmed_later=1)
        self.set_results(client, "europepmc", SECOND, [existing, new])
        del client.failures[key]
        self.assert_counts(self.run_tracking(client), works=3, intake=0, baseline=0, later=0)

    def test_legacy_first_complete_and_history_with_missing_completion_evidence(self):
        client = FakeCitations()
        self.set_results(client, "openalex", SEED, ["900002020"])
        first = self.run_tracking(client)
        with self.store.connection(write=True) as db:
            db.execute("DROP INDEX topic_work_intake_order")
            db.execute("ALTER TABLE topic_work DROP COLUMN intake_order")
            db.execute("ALTER TABLE topic_work DROP COLUMN first_manual_citation_run")
            db.execute("DROP VIEW reader_intake")
            db.execute("DROP VIEW reader_first_events")
            db.execute("DROP INDEX citation_task_finished_order")
            db.execute("ALTER TABLE citation_task DROP COLUMN finished_order")
            db.execute("UPDATE citation_task SET finished_at='2026-01-05 01:02:03'")
            db.execute("PRAGMA user_version=24")
        self.store = Store(self.store.path)
        self.assert_counts(self.run_tracking(client), works=1, intake=0, baseline=0, later=0)
        with self.store.connection(write=True) as db:
            db.execute("UPDATE citation_task SET finished_at=NULL WHERE run_id=? AND source='openalex'",
                       (first["id"],))
        later = self.run_tracking(client)
        self.assert_counts(later, works=1, intake=0, baseline=0, later=None)
        self.assertEqual(later["coverage"]["unknown"], 1)
        self.assertEqual([(task["coverage_unknown"], task["baseline_run"]) for task in later["tasks"]],
                         [(False, first["id"]), (True, first["id"] + 1)])

    def test_already_seen_before_coverage_is_comparable_after_both_baselines(self):
        client = FakeCitations()
        pmid = "900002022"
        self.set_results(client, "europepmc", SEED, [pmid], degraded=True)
        self.assert_counts(self.run_tracking(client), works=1, intake=1, baseline=0, later=None)
        self.set_results(client, "europepmc", SEED, [])
        self.assert_counts(self.run_tracking(client), works=0, intake=0, baseline=0, later=None)
        self.set_results(client, "europepmc", SEED, [pmid])
        repeated = self.run_tracking(client)
        self.assert_counts(repeated, works=1, intake=0, baseline=0, later=0)
        _, _, _, _, _, _, receipts = self.store.view("all", with_citations=True, citation_detail=repeated["id"])
        self.assertEqual(receipts[0]["works"][0]["relations"][0]["status"], "seen")
        with self.store.connection(write=True) as db:
            db.execute("DELETE FROM citation_task WHERE run_id=? AND source='openalex'", (repeated["id"],))
        missing_check = self.store.citation_runs(run_id=repeated["id"])[0]
        self.assertFalse(missing_check["coverage"]["complete"])
        self.assertIsNone(missing_check["coverage"]["later"])

    def test_manual_direction_and_replayed_page(self):
        client = FakeCitations()
        pmid = "900002030"
        for source in ("europepmc", "openalex"):
            self.set_results(client, source, SEED, [pmid], direction="backward")
        run_id = self.store.enqueue_citation()
        stage = self.store.stage_citation

        def stage_twice(*args):
            stage(*args)
            stage(*args)

        self.store.stage_citation = stage_twice
        collect_citations(self.store, client, self.store.claim_citation())
        del self.store.stage_citation
        manual = self.store.citation_runs(run_id=run_id)[0]
        self.assert_counts(manual, works=1, intake=1, baseline=1, later=None)
        self.assertEqual([task["fetched"] for task in manual["tasks"]], [1, 0, 1, 0])
        self.set_results(client, "openalex", SEED, [pmid])
        scheduled = self.run_tracking(client)
        self.assert_counts(scheduled, works=1, intake=0, baseline=0, later=1)
        _, _, papers, _, paths, _, receipts = self.store.view("all", with_citations=True,
                                                             citation_detail=scheduled["id"])
        self.assertIsNone(papers[0]["arrival"])
        self.assertEqual({(path["direction"], path["relation"]["kind"]) for path in paths[papers[0]["id"]]},
                         {("backward", "baseline"), ("forward", "later")})
        self.assertEqual(receipts[0]["works"][0]["intake"], "existing")

    def test_late_identity_merge_preserves_the_earlier_topic_membership(self):
        doi = "10.5555/fixture-identity"
        pmid = "900002035"
        b = self.store.for_topic(2)
        b.save(dict(DEMO, name="Fixture B"))
        self.add_seed(b, SEED)
        client = FakeCitations()
        client.add(SEED, "openalex", "forward", [{"total": 1, "records": (
            record("openalex", "W1", doi=doi),
        )}])
        self.run_tracking(client, b)
        self.setup_topic_candidates(self.store, [pmid])
        self.store.decide(self.store.work_id(pmid), "included")
        baseline = self.run_tracking(client)
        self.assert_counts(baseline, works=1, intake=1, baseline=1, later=None)
        with self.store.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at='2026-01-05 01:02:03'")
            db.execute("UPDATE citation_task SET finished_at='2026-01-05 01:02:03'")
        client.add(SEED, "europepmc", "forward", [{"total": 1, "records": (
            record("europepmc", "MED:bridge", pmid=pmid, doi=doi),
        )}])
        self.assert_counts(self.run_tracking(client), works=1, intake=0, baseline=0, later=0)
        updated = self.store.citation_runs(run_id=baseline["id"])[0]
        self.assert_counts(updated, works=1, intake=0, baseline=1, later=None)
        self.assertEqual(updated["finished_counts"], {"candidates": 1, "new_count": 1})
        paper, = self.store.view("all")[2]
        self.assertEqual((paper["decision"], paper["arrival"]), ("included", "topic"))


if __name__ == "__main__":
    unittest.main()
