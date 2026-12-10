import os
import sqlite3
import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from .citations import CitationClient, CitationError, Page, Record
from .demo import DEMO
from .pubmed import PubMed
from .store import SCHEMA_VERSION, Store, bucket_for, normalize_doi
from .web import page
from .worker import collect, collect_citations

LEGACY = """
CREATE TABLE topic (
    version INTEGER PRIMARY KEY, name TEXT NOT NULL, scope TEXT NOT NULL, criteria TEXT NOT NULL,
    query TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL);
CREATE TABLE run (
    id INTEGER PRIMARY KEY, version INTEGER NOT NULL REFERENCES topic, kind TEXT NOT NULL,
    start TEXT NOT NULL, end TEXT NOT NULL, state TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, finished_at TEXT, pmids TEXT,
    search_sha TEXT, next_offset INTEGER NOT NULL DEFAULT 0, new_count INTEGER,
    changed_count INTEGER, error TEXT);
CREATE TABLE checkpoint (version INTEGER PRIMARY KEY REFERENCES topic, end TEXT NOT NULL);
CREATE TABLE paper (
    pmid TEXT PRIMARY KEY, title TEXT NOT NULL, date TEXT NOT NULL, sort_date TEXT NOT NULL,
    journal TEXT NOT NULL, decision TEXT NOT NULL DEFAULT 'pending');
CREATE TABLE discovery (
    run_id INTEGER NOT NULL REFERENCES run, pmid TEXT NOT NULL REFERENCES paper,
    PRIMARY KEY (run_id, pmid));
CREATE TABLE batch (
    run_id INTEGER NOT NULL REFERENCES run, offset INTEGER NOT NULL, sha TEXT NOT NULL,
    PRIMARY KEY (run_id, offset));
CREATE TABLE staging (
    run_id INTEGER NOT NULL REFERENCES run, pmid TEXT NOT NULL, title TEXT NOT NULL,
    date TEXT NOT NULL, sort_date TEXT NOT NULL, journal TEXT NOT NULL,
    PRIMARY KEY (run_id, pmid));
"""


def record(source, key, *, pmid=None, doi=None, date="", basis=None, title=None, journal="Journal",
           url=None):
    if basis is None:
        basis = ("openalex:publication_date" if source == "openalex"
                 else "europepmc:firstPublicationDate")
    return Record(source=source, source_key=key, pmid=pmid, doi=normalize_doi(doi),
                  title=title or f"Synthetic {key}", date=date, date_basis=basis,
                  journal=journal, url=url or f"https://example.org/{source}/{key}")


class FakeCitations:
    def __init__(self):
        self.handles = {}
        self.pages = {}
        self.failures = {}
        self.calls = []

    def add(self, seed, source, direction, pages):
        key = str(seed)
        for candidate in ("europepmc", "openalex"):
            self.handles[(candidate, key)] = {"key": key}
        self.pages[(source, key, direction)] = pages

    def handle(self, seed, source, direction):
        key = str(seed["pmid"] or seed["doi"])
        error = self.failures.get((source, key, direction))
        if error:
            raise error
        handle = self.handles.get((source, key))
        if handle is None:
            raise CitationError("来源未收录该种子", "missing")
        return handle

    def page(self, source, handle, direction, cursor):
        key = handle["key"]
        self.calls.append((source, key, direction, cursor))
        error = self.failures.get((source, key, direction))
        if error:
            raise error
        pages = self.pages.get((source, key, direction)) or [{"records": (), "total": 0}]
        index = 0 if cursor is None else int(cursor)
        if index >= len(pages):
            return Page(tuple(), None, pages[-1]["total"])
        spec = pages[index]
        next_cursor = index + 1 if index + 1 < len(pages) else None
        return Page(tuple(spec["records"]), next_cursor, spec["total"],
                    spec.get("truncated", False), spec.get("degraded", False))


class CitationParsingTest(unittest.TestCase):
    def test_missing_reported_totals_are_unknown(self):
        client = CitationClient(enrich_europepmc=False)

        def respond(payload):
            client._get = lambda url, label: payload

        respond({"referenceList": {"reference": [
            {"source": "MED", "id": "1", "title": "A", "pubYear": 2020}]}})
        page = client._europe_page({"epmc_source": "MED", "epmc_id": "1"}, "backward", None)
        self.assertIsNone(page.total)
        self.assertEqual(len(page.records), 1)

        respond({"meta": {"next_cursor": None}, "results": [
            {"id": "https://openalex.org/W1", "ids": {}, "title": "B",
             "publication_date": "2020-01-01"}]})
        page = client._openalex_page({"work": "W1"}, "forward", None)
        self.assertIsNone(page.total)
        self.assertEqual(len(page.records), 1)
        work = {"id": "https://openalex.org/W1", "primary_location": {
            "landing_page_url": "https://example.org/paper", "source": {"display_name": "Fixture"}}}
        self.assertEqual(CitationClient._openalex_record(work).url, "https://example.org/paper")
        work["primary_location"]["landing_page_url"] = "javascript:invalid"
        self.assertEqual(CitationClient._openalex_record(work).url, "https://openalex.org/W1")


class CitationTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.sqlite3"
        self.store = Store(self.path)
        self.store.save(dict(DEMO, name="Synthetic citation topic", query="synthetic[tiab]",
                             start="2020-01-01", end="2024-12-31"))

    def add_seed(self, pmid, title=None):
        return self.store.add_seed({
            "pmid": str(pmid), "title": title or f"Seed {pmid}",
            "direction": "Synthetic direction", "reason": "Synthetic reason",
            "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
        })

    def run_citations(self, client):
        self.store.enqueue_citation()
        collect_citations(self.store, client, self.store.claim_citation())
        return self.store.citation_runs()[0]

    def test_legacy_pmid_library_migrates_with_decisions_and_paths(self):
        legacy_path = Path(self.path.parent) / "legacy.sqlite3"
        db = sqlite3.connect(legacy_path)
        db.executescript(LEGACY)
        db.execute("INSERT INTO topic VALUES (1,'Legacy topic','scope','criteria','q[tiab]',"
                   "'2015-01-01','2025-12-31')")
        db.execute("""INSERT INTO run(id,version,kind,start,end,state,finished_at,pmids,next_offset,new_count,changed_count)
                      VALUES (1,1,'backfill','2015-01-01','2026-01-01','complete',
                              '2026-01-02 00:00:00','["900000001"]',1,1,0)""")
        db.execute("""INSERT INTO paper VALUES ('900000001','Legacy title','2024','2024-05-01',
                      'Legacy Journal','included')""")
        db.execute("INSERT INTO discovery VALUES (1,'900000001')")
        db.execute("INSERT INTO checkpoint VALUES (1,'2026-01-01')")
        db.commit()
        db.close()

        store = Store(legacy_path)
        work_id = store.work_id("900000001")
        self.assertIsNotNone(work_id)
        topic, counts, papers, runs, paths, collected = store.view("all")
        self.assertEqual((topic["version"], counts["included"], len(papers), collected), (1, 1, 1, True))
        self.assertEqual(papers[0]["title"], "Legacy title")
        self.assertEqual(papers[0]["pmid"], "900000001")
        self.assertEqual(papers[0]["created_at"], "2026-01-02 00:00:00")
        self.assertEqual(papers[0]["first_observed_at"], "2026-01-02 00:00:00")
        self.assertIsNone(papers[0]["arrival"])
        self.assertEqual(papers[0]["triage"]["auto"]["tier"], "review")
        self.assertEqual(paths[work_id][0]["kind"], "pubmed")
        store.decide(work_id, "skipped")
        self.assertEqual(store.view("all")[1], {"skipped": 1})
        self.assertEqual(Store(legacy_path).work_id("900000001"), work_id)
        with store.connection() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)

    def test_seeds_follow_topic_revision_and_pin_citation_tasks(self):
        seed_id = self.store.add_seed({
            "pmid": "100", "doi": "https://doi.org/10.1000/Seed", "title": "Seed one",
            "direction": "Crohn", "reason": "Key trial", "tracking": "1",
            "tracking_reason": "Track forward citations",
        })
        seed = self.store.seeds()[0]
        self.assertEqual((seed["id"], seed["doi"], seed["tracking"], seed["tracking_reason"]),
                         (seed_id, "10.1000/seed", 1, "Track forward citations"))
        self.assertEqual(self.store.save(dict(DEMO, name="Renamed topic")), 2)
        self.assertEqual([row["version"] for row in self.store.seeds()], [2])
        self.assertEqual(self.store.seeds()[0]["pmid"], "100")
        self.add_seed(200)
        run = self.store.enqueue_citation()
        self.assertEqual(run, 1)
        tasks = self.store.citation_tasks(run)
        self.assertEqual(len(tasks), 8)
        self.assertEqual({task["seed_id"] for task in tasks},
                         {row["id"] for row in self.store.seeds()})
        with self.assertRaisesRegex(ValueError, "http"):
            self.store.add_seed({"pmid": "999", "title": "Bad link", "direction": "D",
                                 "reason": "R", "url": "javascript:alert(1)"})
        with self.assertRaisesRegex(ValueError, "已在当前主题版本"):
            self.add_seed(100)
        with self.assertRaisesRegex(ValueError, "已有采集任务"):
            self.store.enqueue_citation()

    def test_cross_source_seed_and_identifier_merge_keeps_every_path(self):
        self.add_seed(100)
        self.add_seed(200)
        client = FakeCitations()
        # Same work found by Europe PMC and OpenAlex, and by two different seeds.
        client.add(100, "europepmc", "backward", [{"records": (
            record("europepmc", "MED:1000", pmid="1000"),
            record("europepmc", "PPR:7", doi="10.1000/b"),
        ), "total": 2}])
        client.add(100, "openalex", "backward", [{"records": (
            record("openalex", "W1", pmid="1000", doi="10.1000/a"),
            record("openalex", "W2", doi="10.1000/b"),
        ), "total": 2}])
        client.add(200, "europepmc", "backward", [{"records": (
            record("europepmc", "MED:2000", pmid="2000", doi="10.1000/b"),
            record("europepmc", "PPR:9", title="Identifier-only work"),
        ), "total": 2}])
        run = self.run_citations(client)
        self.assertEqual((run["state"], run["candidates"], run["new_count"]), ("complete", 3, 3))
        _, counts, papers, _, paths, _ = self.store.view("all")
        self.assertEqual((len(papers), counts), (3, {"pending": 3}))
        by_pmid = {paper["pmid"]: paper for paper in papers}
        self.assertEqual(by_pmid["1000"]["doi"], "10.1000/a")
        self.assertEqual(len(paths[by_pmid["1000"]["id"]]), 2)
        self.assertEqual(len(paths[by_pmid["2000"]["id"]]), 3)
        self.assertEqual(by_pmid["2000"]["doi"], "10.1000/b")
        identifier_only = [paper for paper in papers if not paper["pmid"] and not paper["doi"]]
        self.assertEqual(len(identifier_only), 1)
        self.assertEqual(identifier_only[0]["source_key"], "europepmc:PPR:9")

        kept = by_pmid["1000"]["id"]
        self.store.decide(kept, "included")
        replay = self.run_citations(client)
        self.assertEqual((replay["state"], replay["candidates"], replay["new_count"]), ("complete", 3, 0))
        _, counts, papers, _, paths, _ = self.store.view("all")
        self.assertEqual((len(papers), counts["included"]), (3, 1))
        self.assertEqual(len(paths[kept]), 2)  # repeated EPMC runs collapse; OpenAlex stays
        with self.store.connection() as db:
            self.assertEqual(db.execute(
                "SELECT count(*) FROM citation_path WHERE work_id=?", (kept,)).fetchone()[0], 4)
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM work").fetchone()[0], 3)

    def test_identity_conflict_is_visible_and_not_merged(self):
        seed_a = self.add_seed(100)
        seed_b = self.add_seed(200)
        client = FakeCitations()
        client.add(100, "europepmc", "backward", [{"records": (
            record("europepmc", "MED:1000", pmid="1000"),
        ), "total": 1}])
        client.add(200, "openalex", "backward", [{"records": (
            record("openalex", "W2", pmid="2000", doi="10.1000/conflict"),
        ), "total": 1}])
        # A third path asserts PMID 1000 and the DOI that already belongs to PMID 2000.
        seed_c = self.add_seed(300)
        client.add(300, "europepmc", "backward", [{"records": (
            record("europepmc", "MED:3000", pmid="1000", doi="10.1000/conflict"),
        ), "total": 1}])
        run = self.run_citations(client)
        self.assertEqual((run["state"], run["candidates"], run["new_count"]), ("complete", 2, 2))
        self.assertEqual(run["conflict_count"], 1)
        _, _, papers, _, paths, _ = self.store.view("all")
        self.assertEqual(len(papers), 2)
        self.assertTrue(all(paper["identity"] == "review" for paper in papers))
        self.assertTrue(all("指向不同记录" in paper["identity_note"] for paper in papers))
        by_pmid = {paper["pmid"]: paper for paper in papers}
        self.assertIsNone(by_pmid["1000"]["doi"])
        self.assertEqual(by_pmid["2000"]["doi"], "10.1000/conflict")
        first, second = by_pmid["1000"]["id"], by_pmid["2000"]["id"]
        self.assertEqual({path["seed_id"] for path in paths[first]}, {seed_a, seed_c})
        self.assertEqual({path["seed_id"] for path in paths[second]}, {seed_b, seed_c})
        with self.store.connection() as db:
            owner = db.execute(
                "SELECT work_id FROM identifier WHERE kind='source' AND value='europepmc:MED:3000'"
            ).fetchone()
            self.assertEqual(owner["work_id"], first)
        self.assertEqual(self.run_citations(client)["new_count"], 0)
        self.assertIn("身份冲突待核", page(self.store, "all", "csrf"))

    def test_conflicting_doi_for_one_existing_pmid_is_counted(self):
        self.add_seed(100)
        client = FakeCitations()
        client.add(100, "europepmc", "backward", [{"records": (
            record("europepmc", "MED:1", pmid="1", doi="10.1000/original"),
        ), "total": 1}])
        client.add(100, "openalex", "backward", [{"records": (
            record("openalex", "W1", pmid="1", doi="10.1000/conflict"),
        ), "total": 1}])
        run = self.run_citations(client)
        self.assertEqual((run["conflict_count"], run["candidates"]), (1, 1))
        paper = self.store.view("all")[2][0]
        self.assertEqual((paper["identity"], paper["doi"]), ("review", "10.1000/original"))
        self.assertIn("10.1000/conflict", paper["identity_note"])

    def test_doi_variants_merge_across_sources(self):
        self.add_seed(100)
        self.add_seed(200)
        client = FakeCitations()
        client.add(100, "europepmc", "backward", [{"records": (
            record("europepmc", "MED:1", pmid="1", doi="https://doi.org/10.1000/ABC"),
        ), "total": 1}])
        client.add(200, "openalex", "backward", [{"records": (
            record("openalex", "W1", doi="doi:10.1000/abc"),
        ), "total": 1}])
        run = self.run_citations(client)
        self.assertEqual((run["candidates"], run["new_count"]), (1, 1))
        _, _, papers, _, paths, _ = self.store.view("all")
        self.assertEqual((len(papers), papers[0]["doi"]), (1, "10.1000/abc"))
        self.assertEqual(len(paths[papers[0]["id"]]), 2)

    def test_window_boundaries_and_insufficient_dates(self):
        self.add_seed(100)
        client = FakeCitations()
        rows = (
            record("europepmc", "MED:1", pmid="1", date="2019-12-31"),
            record("europepmc", "MED:2", pmid="2", date="2020-01-01"),
            record("europepmc", "MED:3", pmid="3", date="2024-12-31"),
            record("europepmc", "MED:4", pmid="4", date="2025-01-01"),
            record("europepmc", "MED:5", pmid="5", date="", basis="europepmc:none"),
            record("europepmc", "MED:6", pmid="6", date="2022", basis="europepmc:pubYear=2022"),
            record("europepmc", "MED:7", pmid="7", date="2022-05",
                   basis="europepmc:firstPublicationDate"),
        )
        client.add(100, "europepmc", "backward", [{"records": rows, "total": len(rows)}])
        self.run_citations(client)
        _, _, papers, _, _, _ = self.store.view("all")
        buckets = {paper["pmid"]: paper["bucket"] for paper in papers}
        self.assertEqual(buckets, {"1": "historical", "2": "window", "3": "window",
                                  "4": "after", "5": "unknown", "6": "unknown", "7": "unknown"})
        bases = {paper["pmid"]: (paper["date"], paper["date_basis"]) for paper in papers}
        self.assertEqual(bases["6"], ("2022", "europepmc:pubYear=2022"))
        self.assertEqual(bases["2"], ("2020-01-01", "europepmc:firstPublicationDate"))
        self.assertEqual(bucket_for("2024-12-31", date(2020, 1, 1), date(2024, 12, 31)), "window")
        self.assertEqual(bucket_for("2025-01-01", date(2020, 1, 1), date(2024, 12, 31)), "after")

    def test_partial_failure_and_auth_stop_are_recorded_not_complete(self):
        self.add_seed(100)
        self.add_seed(200)
        client = FakeCitations()
        client.add(100, "europepmc", "backward", [{"records": (
            record("europepmc", "MED:1", pmid="1"),), "total": 1}])
        for source in ("europepmc", "openalex"):
            client.handles[(source, "200")] = {"key": "200"}
        client.failures[("europepmc", "100", "forward")] = CitationError("HTTP 503", "auth")
        client.failures[("openalex", "100", "backward")] = CitationError("HTTP 503", "http")
        run = self.run_citations(client)
        self.assertEqual(run["state"], "partial")
        self.assertIsNotNone(run["error"])
        self.assertEqual(run["candidates"], 1)
        tasks = {(task["seed_pmid"], task["source"], task["direction"]): task for task in run["tasks"]}
        self.assertEqual(tasks[("100", "europepmc", "forward")]["state"], "failed")
        self.assertEqual(tasks[("200", "europepmc", "backward")]["state"], "failed")
        self.assertIn("已停止", tasks[("200", "europepmc", "backward")]["error"])
        self.assertEqual(tasks[("100", "openalex", "backward")]["state"], "failed")
        self.assertEqual(tasks[("200", "openalex", "backward")]["state"], "empty")
        _, _, papers, _, _, _ = self.store.view("all")
        self.assertEqual([paper["pmid"] for paper in papers], ["1"])

    def test_truncation_and_coverage_shortfall_keep_partial_results(self):
        self.add_seed(100)
        client = FakeCitations()
        client.add(100, "europepmc", "backward", [{"records": (
            record("europepmc", "MED:1", pmid="1"),), "total": 5}])
        client.add(100, "openalex", "backward", [{"records": (
            record("openalex", "W1", pmid="2"),), "total": 2000, "truncated": True}])
        run = self.run_citations(client)
        self.assertEqual(run["state"], "partial")
        tasks = {(task["source"], task["direction"]): task for task in run["tasks"]}
        self.assertEqual(tasks[("europepmc", "backward")]["state"], "incomplete")
        self.assertEqual(tasks[("openalex", "backward")]["state"], "truncated")
        self.assertEqual(run["new_count"], 2)

    def test_truncated_openalex_reference_list_fetches_all_available_batches(self):
        self.add_seed(100)
        references = [f"W{n}" for n in range(80)]

        class TruncatedReferences(FakeCitations):
            def handle(self, seed, source, direction):
                return {"work": "W100", "references": references, "ref_count": 100}

            def page(self, source, handle, direction, cursor):
                if (source, direction) != ("openalex", "backward"):
                    return Page((), None, 0)
                return adapter.page(source, handle, direction, cursor)

        def respond(url, label):
            from urllib.parse import parse_qs, urlsplit

            requested = parse_qs(urlsplit(url).query)["filter"][0].split(":", 1)[1]
            return {"results": [{"id": f"https://openalex.org/{key}"}
                                for key in requested.split("|")]}

        adapter = CitationClient(enrich_europepmc=False)
        adapter._get = respond
        run = self.run_citations(TruncatedReferences())
        task = next(t for t in run["tasks"] if (t["source"], t["direction"]) == ("openalex", "backward"))
        self.assertEqual((task["state"], task["total"], task["fetched"], task["unique_count"]),
                         ("truncated", 100, 80, 80))

    def test_interrupted_page_resumes_without_duplicates(self):
        self.add_seed(100)
        code = """
import os, sys
from inbox.test_citations import FakeCitations, record
from inbox.store import Store
from inbox.worker import collect_citations
store = Store(sys.argv[1])
client = FakeCitations()
client.add(100, "europepmc", "backward", [
    {"records": (record("europepmc", "MED:1", pmid="1", date="2021-01-01"),), "total": 2},
    {"records": (record("europepmc", "MED:2", pmid="2", date="2021-01-02"),), "total": 2},
])
stage = store.stage_citation
def stage_then_exit(*args, **kwargs):
    stage(*args, **kwargs)
    os._exit(73)
store.stage_citation = stage_then_exit
store.enqueue_citation()
collect_citations(store, client, store.claim_citation())
"""
        result = subprocess.run([sys.executable, "-c", code, str(self.path)], cwd=Path.cwd(), timeout=20)
        self.assertEqual(result.returncode, 73)
        store = Store(self.path)
        run = store.claim_citation()
        self.assertEqual(run["state"], "running")
        client = FakeCitations()
        client.add(100, "europepmc", "backward", [
            {"records": (record("europepmc", "MED:1", pmid="1", date="2021-01-01"),), "total": 2},
            {"records": (record("europepmc", "MED:2", pmid="2", date="2021-01-02"),), "total": 2},
        ])
        collect_citations(store, client, run)
        self.assertEqual(client.calls[0], ("europepmc", "100", "backward", 1))
        finished = store.citation_runs()[0]
        self.assertEqual((finished["state"], finished["candidates"], finished["new_count"]),
                         ("complete", 2, 2))
        task = finished["tasks"][0]
        self.assertEqual((task["state"], task["fetched"], task["unique_count"]), ("complete", 2, 2))
        with store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM citation_staging").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM citation_path").fetchone()[0], 2)

    def test_missing_reported_total_is_incomplete_not_complete_or_empty(self):
        self.add_seed(100)
        client = FakeCitations()
        client.add(100, "europepmc", "backward", [{"records": (
            record("europepmc", "MED:1", pmid="1"),), "total": None}])
        client.add(100, "europepmc", "forward", [{"records": (), "total": None}])
        run = self.run_citations(client)
        self.assertEqual(run["state"], "partial")
        tasks = {(task["source"], task["direction"]): task for task in run["tasks"]}
        self.assertEqual(tasks[("europepmc", "backward")]["state"], "incomplete")
        self.assertEqual(tasks[("europepmc", "backward")]["new_count"], 1)
        self.assertEqual(tasks[("europepmc", "forward")]["state"], "incomplete")

    def test_duplicate_source_rows_on_separate_pages_do_not_hide_coverage_shortfall(self):
        self.add_seed(100)
        client = FakeCitations()
        duplicate = record("openalex", "W1")
        client.add(100, "openalex", "forward", [{"records": (duplicate,), "total": 2}] * 2)
        run = self.run_citations(client)
        task = next(t for t in run["tasks"] if (t["source"], t["direction"]) == ("openalex", "forward"))
        self.assertEqual((run["state"], task["state"], task["fetched"], task["unique_count"]),
                         ("partial", "incomplete", 2, 1))

    def test_changing_source_total_during_pagination_is_incomplete(self):
        self.add_seed(100)
        client = FakeCitations()
        client.add(100, "openalex", "forward", [
            {"records": (record("openalex", "W1"),), "total": 3},
            {"records": (record("openalex", "W2"),), "total": 2},
        ])
        run = self.run_citations(client)
        task = next(t for t in run["tasks"] if (t["source"], t["direction"]) == ("openalex", "forward"))
        self.assertEqual((run["state"], task["state"], task["unique_count"]), ("partial", "incomplete", 2))
        self.assertIn("分页期间变化", task["error"])

    def test_repeating_pagination_cursor_is_stopped(self):
        class Looping(FakeCitations):
            def page(self, source, handle, direction, cursor):
                self.calls.append((source, handle["key"], direction, cursor))
                return Page((record("europepmc", "MED:1", pmid="1"),), 0, 1)

        self.add_seed(100)
        client = Looping()
        client.add(100, "europepmc", "backward", [])
        run = self.run_citations(client)
        self.assertEqual(run["state"], "partial")
        task = [task for task in run["tasks"]
                if task["source"] == "europepmc" and task["direction"] == "backward"][0]
        self.assertEqual(task["state"], "truncated")
        self.assertIn("游标重复", task["error"])
        back_calls = [call for call in client.calls
                      if call[0] == "europepmc" and call[2] == "backward"]
        self.assertEqual(len(back_calls), 2)

    def test_history_bucket_uses_the_discovering_runs_window(self):
        self.add_seed(100)
        client = FakeCitations()
        client.add(100, "europepmc", "backward", [{"records": (
            record("europepmc", "MED:1", pmid="1", date="2021-06-01"),), "total": 1}])
        self.run_citations(client)
        self.store.save(dict(DEMO, name="Window v2", start="2022-01-01", end="2022-12-31"))
        _, _, papers, _, _, _ = self.store.view("all", history=True)
        self.assertEqual(papers[0]["bucket"], "window")
        self.assertEqual(self.store.view("all")[2], [])

    def test_merge_keeps_a_precise_date_from_the_folded_work(self):
        self.add_seed(100)
        self.add_seed(200)
        self.add_seed(300)
        client = FakeCitations()
        client.add(100, "europepmc", "backward", [{"records": (
            record("europepmc", "MED:1", pmid="1", date="", basis="europepmc:none"),
        ), "total": 1}])
        client.add(200, "openalex", "backward", [{"records": (
            record("openalex", "W1", doi="10.1000/merge", date="2021-05-01"),
            record("openalex", "W2", doi="10.1000/merge"),
        ), "total": 2}])
        client.add(300, "europepmc", "backward", [{"records": (
            record("europepmc", "MED:3", pmid="1", doi="10.1000/merge", date="",
                   basis="europepmc:none"),
        ), "total": 1}])
        run = self.run_citations(client)
        self.assertEqual((run["candidates"], run["new_count"]), (1, 2))
        task = next(t for t in run["tasks"] if t["seed_pmid"] == "200" and t["source"] == "openalex"
                    and t["direction"] == "backward")
        self.assertEqual((task["state"], task["fetched"], task["unique_count"]), ("complete", 2, 1))
        paper = self.store.view("all")[2][0]
        self.assertEqual((paper["date"], paper["date_basis"]),
                         ("2021-05-01", "openalex:publication_date"))
        with self.store.connection() as db:
            source_ids = {row[0] for row in db.execute(
                "SELECT value FROM identifier WHERE kind='source' AND work_id=?", (paper["id"],))}
        self.assertEqual(source_ids, {"europepmc:MED:1", "europepmc:MED:3", "openalex:W1", "openalex:W2"})
        self.assertEqual(self.run_citations(client)["new_count"], 0)

    def test_degraded_metadata_keeps_records_but_reports_incomplete(self):
        self.add_seed(100)
        client = FakeCitations()
        client.add(100, "europepmc", "backward", [{"records": (
            record("europepmc", "MED:1", pmid="1", date="2021-01-01"),
            record("europepmc", "MED:2", pmid="2", date="2022-01-01"),
        ), "total": 2, "degraded": True}])
        run = self.run_citations(client)
        self.assertEqual(run["state"], "partial")
        task = [task for task in run["tasks"] if task["source"] == "europepmc"
                and task["direction"] == "backward"][0]
        self.assertEqual((task["state"], task["new_count"]), ("incomplete", 2))
        self.assertIn("书目补全", task["error"])
        self.assertEqual(len(self.store.view("all")[2]), 2)

    def test_pubmed_and_citation_share_one_work_and_keep_the_decision(self):
        from .test_inbox import Provider

        provider = Provider(1)
        self.store.enqueue("backfill")
        collect(self.store, provider, self.store.claim())
        work_id = self.store.work_id(provider.ids[0])
        self.store.decide(work_id, "included")

        self.add_seed(100)
        client = FakeCitations()
        client.add(100, "europepmc", "backward", [{"records": (
            record("europepmc", "MED:1", pmid=provider.ids[0], doi="10.1000/shared"),), "total": 1}])
        self.run_citations(client)
        _, counts, papers, _, paths, _ = self.store.view("all")
        self.assertEqual((len(papers), counts["included"]), (1, 1))
        self.assertEqual(papers[0]["id"], work_id)
        self.assertEqual(papers[0]["doi"], "10.1000/shared")
        self.assertEqual({path["kind"] for path in paths[work_id]}, {"pubmed", "citation"})
        self.assertEqual(self.store.citation_runs()[0]["new_count"], 0)

    def test_cross_topic_citation_paths_merge_into_one_work(self):
        self.add_seed(100)
        client = FakeCitations()
        client.add(100, "europepmc", "backward", [{"records": (
            record("europepmc", "MED:1", pmid="1", doi="10.1000/topic"),), "total": 1}])
        first = self.run_citations(client)
        work_id = self.store.view("all")[2][0]["id"]
        self.store.decide(work_id, "skipped")

        self.assertEqual(self.store.save(dict(DEMO, name="Second revision")), 2)
        second = self.run_citations(client)
        self.assertEqual((first["version"], second["version"]), (1, 2))
        self.assertEqual((second["candidates"], second["new_count"]), (1, 0))
        _, counts, papers, _, paths, _ = self.store.view("all")
        self.assertEqual((len(papers), counts["skipped"]), (1, 1))
        self.assertEqual([path["version"] for path in paths[work_id]], [2])
        history = self.store.view("all", history=True)
        self.assertEqual(len(history[2]), 1)
        self.assertEqual(sorted(path["version"] for path in history[4][work_id]), [1, 2])

    def test_identifier_only_record_enters_and_replays_idempotently(self):
        self.add_seed(100)
        client = FakeCitations()
        source_only = record("europepmc", "PPR:42", title="Preprint without persistent ids")
        client.add(100, "europepmc", "backward", [{"records": (source_only,), "total": 1}])
        self.run_citations(client)
        _, _, papers, _, paths, _ = self.store.view("all")
        self.assertEqual(len(papers), 1)
        self.assertIsNone(papers[0]["pmid"])
        self.assertIsNone(papers[0]["doi"])
        self.assertEqual(papers[0]["source_key"], "europepmc:PPR:42")
        self.assertEqual(len(paths[papers[0]["id"]]), 1)
        replay = self.run_citations(client)
        self.assertEqual((replay["candidates"], replay["new_count"]), (1, 0))


if __name__ == "__main__":
    unittest.main()
