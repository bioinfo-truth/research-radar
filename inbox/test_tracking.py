"""Offline regression and reproducible #19 receipts for forward-citation tracking."""

import json
import platform
import re
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing, redirect_stdout
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import sleep, time
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener

from .__main__ import InboxServer
from .citations import CitationError
from .demo import DEMO
from .store import SCHEMA, Store, TRACKING_INTERVAL
from .test_citations import LEGACY, FakeCitations, record
from .test_inbox import Provider
from .trial import ARCHIVE, ISSUE, TRIAL_SEEDS, load, main as trial_main, track_once
from .triage_trial import import_search, snapshot_digest
from .web import effective_tier, page
from .worker import Worker, collect, collect_citations

RECEIPTS = {}
SEED = "900000101"
SECOND = "900000102"


def paged_client(client_type=FakeCitations):
    client = client_type()
    client.add(SEED, "europepmc", "forward", [
        {"records": (record("europepmc", "MED:a", pmid="900000000"),), "total": 3},
        {"records": (record("europepmc", "MED:b", pmid="900001001"),), "total": 3},
        {"records": (record("europepmc", "MED:c", pmid="900001002"),), "total": 3},
    ])
    return client


class TrackingTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "tracking.sqlite3"
        self.store = Store(self.path)
        self.version = self.store.save(DEMO)
        self.seed_id = self.add_seed(SEED)
        self.tick = datetime.now(UTC).timestamp() - 3600
        self.interval = 10

    def add_seed(self, pmid, tracked=True):
        return self.store.add_seed({
            "pmid": pmid, "title": f"Fixture seed {pmid}", "direction": "Synthetic",
            "reason": "Fixture selection", "tracking": int(tracked), "tracking_reason": "Original reason",
        })

    def enqueue_tracking(self):
        self.store.schedule_tracking(self.interval, now=self.tick)
        self.tick += self.interval
        self.store.schedule_tracking(self.interval, now=self.tick)

    def run_tracking(self, client):
        self.enqueue_tracking()
        job = self.store.claim_citation()
        self.assertIsNotNone(job["scheduled_at"])
        collect_citations(self.store, client, job)
        return self.store.citation_runs()[0]

    def run_topic(self, provider=None):
        provider = provider or Provider()
        self.store.enqueue("backfill")
        collect(self.store, provider, self.store.claim())
        return provider

    def test_only_first_arrival_is_new_after_same_round_merges_and_topic_hit(self):
        provider = self.run_topic()
        existing = provider.ids[0]
        new = "900001001"
        self.add_seed(SECOND)
        client = FakeCitations()
        client.add(SEED, "europepmc", "forward", [{"total": 2, "records": (
            record("europepmc", "MED:fixture", pmid=new, date="2010-01-02"),
            record("europepmc", "PPR:alias", doi="10.5555/baseline"),
        )}])
        client.add(SEED, "openalex", "forward", [{"total": 1, "records": (
            record("openalex", "W1", pmid=existing, doi="10.5555/baseline"),
        )}])
        client.add(SECOND, "europepmc", "forward", [{"total": 1, "records": (
            record("europepmc", "PPR:novel", doi="10.5555/novel"),
        )}])
        client.add(SECOND, "openalex", "forward", [{"total": 1, "records": (
            record("openalex", "W2", pmid=new, doi="10.5555/novel"),
        )}])
        receipt = self.run_tracking(client)
        self.assertEqual((receipt["state"], receipt["candidates"], receipt["new_count"]), ("complete", 2, 1))
        provider.ids.append(new)
        provider.count += 1
        self.run_topic(provider)
        _, _, papers, runs, paths, _ = self.store.view("all")
        self.assertEqual(runs[0]["new_count"], 0)
        self.assertEqual({p["pmid"]: p["arrival"] for p in papers}, {existing: "topic", new: "tracking"})
        novel = next(p for p in papers if p["pmid"] == new)
        self.assertEqual((novel["date"], novel["bucket"]), ("2010-01-02", "historical"))
        self.assertEqual(novel["first_observed_at"], receipt["tasks"][0]["finished_at"])
        self.assertEqual({p["kind"] for p in paths[novel["id"]]}, {"pubmed", "citation"})
        self.assertEqual(len(paths[novel["id"]]), 4)
        tracking_html = page(self.store, "all", "test", arrival="tracking")
        topic_html = page(self.store, "all", "test", arrival="topic")
        self.assertEqual(tracking_html.count('<li class="paper">'), 1)
        self.assertIn("发表日期 2010-01-02", tracking_html)
        self.assertIn("首次入题", tracking_html)
        self.assertIn("另有 3 条发现路径", tracking_html)
        self.assertNotIn(f"PMID {existing}", tracking_html)
        self.assertIn(f"PMID {existing}", topic_html)
        self.assertNotIn(f"PMID {new}", topic_html)
        RECEIPTS["same_round_merge_and_dual_discovery"] = {
            "run": receipt, "topic_rerun_new_count": runs[0]["new_count"],
            "arrivals": {p["pmid"]: p["arrival"] for p in papers}, "new_work_paths": paths[novel["id"]],
        }

    def test_late_bridge_recomputes_counts_without_repeating_the_recommendation(self):
        existing = self.run_topic().ids[0]
        client = FakeCitations()
        client.add(SEED, "openalex", "forward", [{"total": 2, "records": (
            record("openalex", "W1", doi="10.5555/existing"),
            record("openalex", "W2", pmid=existing),
        )}])
        original = self.run_tracking(client)
        self.assertEqual((original["candidates"], original["new_count"]), (2, 1))
        client.add(SEED, "openalex", "forward", [{"total": 1, "records": (
            record("openalex", "W1", pmid=existing, doi="10.5555/existing"),
        )}])
        second, reconciled = self.run_tracking(client), self.store.citation_runs()[1]
        self.assertEqual((second["candidates"], second["new_count"]), (1, 0))
        self.assertEqual((reconciled["candidates"], reconciled["new_count"]), (1, 0))
        self.assertEqual(reconciled["finished_counts"], {"candidates": 2, "new_count": 1})
        self.assertEqual([p["arrival"] for p in self.store.view("all")[2]], ["topic"])
        RECEIPTS["late_identity_merge"] = {"first": original, "second": second, "reconciled": reconciled}

    def test_due_check_survives_busy_manual_run_and_reopen_with_frozen_list(self):
        other_id = self.add_seed(SECOND, tracked=False)
        self.assertEqual(Worker(self.store, None, 0).tracking_interval, TRACKING_INTERVAL)
        client = FakeCitations()
        for pmid in (SEED, SECOND):
            client.add(pmid, "europepmc", "forward", [{"total": 0, "records": ()}])
        manual_id = self.store.enqueue_citation()
        self.enqueue_tracking()
        self.assertEqual([r["id"] for r in self.store.citation_runs()], [manual_id])
        self.store = Store(self.path)
        collect_citations(self.store, client, self.store.claim_citation())
        self.assertEqual({call[2] for call in client.calls}, {"forward", "backward"})
        self.store.schedule_tracking(self.interval, now=self.tick + 1)
        frozen = self.store.citation_runs()[0]
        self.assertEqual(frozen["scheduled_at"], datetime.fromtimestamp(self.tick, UTC).isoformat(timespec="milliseconds"))
        self.store.set_tracking(self.seed_id, self.version, False)
        self.store.set_tracking(other_id, self.version, True, "New reason")
        self.version = self.store.save(dict(DEMO, query="new-version[tiab]"))
        client.calls.clear()
        collect_citations(self.store, client, self.store.claim_citation())
        first = self.store.citation_runs()[0]
        self.assertEqual([(s["pmid"], s["tracking_reason"]) for s in first["seeds"]], [(SEED, "Original reason")])
        self.assertEqual({(call[1], call[2]) for call in client.calls}, {(SEED, "forward")})
        self.tick += 1  # The next interval was measured from admission after the busy period.
        second = self.run_tracking(client)
        self.assertEqual((first["version"], second["version"]), (1, 2))
        self.assertEqual([(s["pmid"], s["tracking_reason"]) for s in second["seeds"]], [(SECOND, "New reason")])
        self.store.set_tracking(self.store.seeds()[1]["id"], self.version, False)
        self.enqueue_tracking()
        self.assertIsNone(self.store.claim_citation())
        RECEIPTS["busy_and_frozen_seeds"] = {"manual": self.store.citation_runs()[2],
                                             "due_while_busy": frozen, "first": first, "next": second}

    def test_worker_services_due_tracking_after_a_busy_topic_query(self):
        entered = Event()
        release = Event()

        class BusyProvider(Provider):
            def search(self, *args):
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("fixture was never released")
                return super().search(*args)

        client = FakeCitations()
        client.add(SEED, "openalex", "forward", [{"total": 0, "records": ()}])
        self.store.enqueue("backfill")
        worker = Worker(self.store, BusyProvider(), 0, client, tracking_interval=1)
        completed = []
        thread = Thread(target=lambda: completed.append(worker.run(tracking_once=True)), daemon=True)
        thread.start()
        try:
            self.assertTrue(entered.wait(5))
            with self.store.connection() as db:
                due = db.execute("SELECT next_due FROM citation_schedule WHERE id=1").fetchone()[0]
            sleep(max(0, due - time()) + 0.02)
            self.assertEqual(self.store.citation_runs(), [])
        finally:
            release.set()
            thread.join(timeout=5)
            worker.stop.set()
            worker.wake.set()
        self.assertFalse(thread.is_alive())
        finished = self.store.citation_runs()[0]
        self.assertEqual(completed, [finished["id"]])
        scheduled = datetime.fromtimestamp(due, UTC).isoformat(timespec="milliseconds")
        self.assertEqual(finished["scheduled_at"], scheduled)
        self.assertEqual((finished["state"], finished["new_count"]), ("complete", 0))
        RECEIPTS["busy_topic_worker"] = {"due_during_topic_query": scheduled, "finished": finished}

    def test_worker_restart_honors_overdue_round_before_changing_cadence(self):
        other_id = self.add_seed(SECOND, tracked=False)
        manual_id = self.store.enqueue_citation()
        due = self.store.schedule_tracking(2, now=self.tick)
        restart = due + 3
        self.assertEqual(self.store.schedule_tracking(2, now=restart), due)
        self.assertEqual([r["id"] for r in self.store.citation_runs()], [manual_id])

        self.store = Store(self.path)
        store = self.store
        version = self.version
        seed_id = self.seed_id

        class ChangingClient(FakeCitations):
            def page(self, source, handle, direction, cursor):
                if (source, handle["key"], direction) == ("europepmc", SEED, "forward"):
                    if store.citation_runs()[0]["scheduled_at"]:
                        store.set_tracking(seed_id, version, False)
                        store.set_tracking(other_id, version, True, "Next round")
                return super().page(source, handle, direction, cursor)

        client = ChangingClient()
        for pmid in (SEED, SECOND):
            client.add(pmid, "europepmc", "forward", [{"total": 0, "records": ()}])
        worker = Worker(store, None, 0, client, tracking_interval=TRACKING_INTERVAL)
        schedule = store.schedule_tracking
        with (patch("inbox.worker.time.time", return_value=restart),
              patch.object(store, "schedule_tracking", side_effect=lambda interval: schedule(interval, now=restart)),
              patch.object(worker.wake, "wait", side_effect=lambda _: worker.stop.set())):
            run_id = worker.run(tracking_once=True)

        rounds = store.citation_runs()
        self.assertEqual(len(rounds), 2, "the worker must service the overdue round at restart")
        first, manual = rounds
        self.assertEqual((manual["id"], manual["state"]), (manual_id, "complete"))
        self.assertEqual((run_id, first["version"], first["state"]), (first["id"], version, "complete"))
        self.assertEqual(first["scheduled_at"], datetime.fromtimestamp(due, UTC).isoformat(timespec="milliseconds"))
        self.assertEqual([(seed["pmid"], seed["tracking_reason"]) for seed in first["seeds"]],
                         [(SEED, "Original reason")])
        self.assertEqual([(task["seed_pmid"], task["direction"]) for task in first["tasks"]],
                         [(SEED, "forward")] * 2)
        next_due = restart + TRACKING_INTERVAL
        self.assertEqual(schedule(TRACKING_INTERVAL, now=restart), next_due)
        self.assertEqual(schedule(TRACKING_INTERVAL, now=next_due - 1), next_due)
        self.assertEqual([r["id"] for r in store.citation_runs()], [run_id, manual_id])
        self.assertEqual(schedule(TRACKING_INTERVAL, now=next_due), next_due + TRACKING_INTERVAL)
        self.assertEqual(schedule(TRACKING_INTERVAL, now=next_due), next_due + TRACKING_INTERVAL)
        upcoming, _, _ = store.citation_runs()
        self.assertEqual(upcoming["scheduled_at"],
                         datetime.fromtimestamp(next_due, UTC).isoformat(timespec="milliseconds"))
        self.assertEqual([(seed["pmid"], seed["tracking_reason"]) for seed in upcoming["seeds"]],
                         [(SECOND, "Next round")])
        RECEIPTS["overdue_restart_with_changed_cadence"] = {"old_due": first["scheduled_at"],
                                                            "first": first, "next": upcoming}

    def test_current_arrival_requires_the_first_inbox_version_for_both_routes(self):
        topic_first = self.run_topic().ids[0]
        tracked_first, merge_first, tracked_new, topic_new = ("900001001", "900001002", "900001003", "900001004")
        client = FakeCitations()
        client.add(SEED, "openalex", "forward", [{"total": 2, "records": (
            record("openalex", "W1", pmid=tracked_first),
            record("openalex", "W2", pmid=merge_first),
        )}])
        self.run_tracking(client)
        self.store.save(dict(DEMO, query="v2[tiab]"))
        client.add(SEED, "openalex", "forward", [{"total": 3, "records": (
            record("openalex", "W3", pmid=topic_first),
            record("openalex", "W4", pmid=tracked_new),
            record("openalex", "W5", doi="10.5555/alias"),
        )}])
        alias_round = self.run_tracking(client)
        provider = Provider()
        provider.ids = [tracked_first, tracked_new, topic_new]
        provider.count = len(provider.ids)
        self.run_topic(provider)
        client.add(SEED, "openalex", "forward", [{"total": 2, "records": (
            record("openalex", "W5", pmid=merge_first, doi="10.5555/alias"),
            record("openalex", "W6", pmid=topic_new),
        )}])
        self.assertEqual(self.run_tracking(client)["new_count"], 0)
        _, previous, _ = self.store.citation_runs()
        self.assertEqual((alias_round["new_count"], previous["new_count"]), (2, 1))

        _, _, current, topic_runs, paths, _ = self.store.view("all")
        self.assertEqual(topic_runs[0]["new_count"], 1)
        by_pmid = {p["pmid"]: p for p in current}
        self.assertEqual({pmid: p["arrival"] for pmid, p in by_pmid.items()}, {
            topic_first: None, tracked_first: None, merge_first: None, topic_new: "topic", tracked_new: "tracking",
        })
        for pmid, kinds in ((topic_first, {"citation"}), (tracked_first, {"pubmed"}),
                            (merge_first, {"citation"}), (topic_new, {"citation", "pubmed"}),
                            (tracked_new, {"citation", "pubmed"})):
            trail = paths[by_pmid[pmid]["id"]]
            self.assertEqual({p["version"] for p in trail}, {2})
            self.assertEqual({p["kind"] for p in trail}, kinds)
        _, _, history, _, history_paths, _ = self.store.view("all", history=True)
        self.assertEqual({p["pmid"]: p["arrival"] for p in history}, {
            topic_first: "topic", tracked_first: "tracking", merge_first: "tracking",
            topic_new: "topic", tracked_new: "tracking",
        })
        self.assertEqual({p["version"] for p in history_paths[by_pmid[merge_first]["id"]]}, {1, 2})
        for arrival, pmid, originals, trail in (
            ("topic", topic_new, (topic_first,), "PubMed 检索"),
            ("tracking", tracked_new, (tracked_first, merge_first), "定期跟踪 · OpenAlex"),
        ):
            current_html = page(self.store, "all", "test", arrival=arrival)
            self.assertEqual(current_html.count('<li class="paper">'), 1)
            self.assertIn(f"PMID {pmid}", current_html)
            self.assertIn(trail, current_html)
            self.assertIn("另有 1 条发现路径", current_html)
            historic_html = page(self.store, "all", "test", arrival=arrival, history=True)
            self.assertEqual(historic_html.count('<li class="paper">'), 1 + len(originals))
            for original in originals:
                self.assertNotIn(f"PMID {original}", current_html)
                self.assertIn(f"PMID {original}", historic_html)
        RECEIPTS["first_inbox_version"] = {
            "current": {p["pmid"]: p["arrival"] for p in current},
            "history": {p["pmid"]: p["arrival"] for p in history},
            "merged_paths": history_paths[by_pmid[merge_first]["id"]],
        }

    def test_offline_replay_displays_original_discovery_and_unknown_if_unrecorded(self):
        provider = self.run_topic(Provider(2))
        original, unknown = provider.ids
        with self.store.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at='2026-01-02 05:37:05'")
        replay = Store(self.path.with_name("replay.sqlite3"))
        version = import_search(replay, self.store)
        replay = Store(replay.path)
        self.assertEqual({p["arrival"] for p in replay.view("all")[2]}, {None})
        unknown_id = replay.work_id(unknown)
        with replay.connection(write=True) as db:
            db.execute("UPDATE work SET created_at='2026-01-02 14:40:00'")
            run_id = db.execute("""INSERT INTO run(version,kind,start,end,state,finished_at)
                                    VALUES (?,'backfill','2010-01-01','2026-01-01','complete',NULL)""",
                                (version,)).lastrowid
            db.execute("DELETE FROM discovery WHERE work_id=?", (unknown_id,))
            db.execute("INSERT INTO discovery VALUES (?,?)", (run_id, unknown_id))
        html = page(replay, "all", "test")
        self.assertIn("首次入题 2026-01-02 05:37:05 UTC", html)
        self.assertIn("首次入题 未知", html)
        self.assertNotIn("14:40:00", html)
        self.assertIn("发表日期 2025", html)
        provider.ids, provider.count = [unknown, "900001001"], 2
        replay.enqueue("backfill")
        collect(replay, provider, replay.claim())
        seen = {p["pmid"]: p["first_observed_at"] for p in replay.view("all")[2]}
        self.assertEqual(seen[original], "2026-01-02 05:37:05")
        self.assertIsNone(seen[unknown])
        self.assertEqual(seen["900001001"], replay.view("all")[3][0]["finished_at"])
        RECEIPTS["original_observation_time"] = seen

    def test_legacy_pathless_works_stay_unknown_after_topic_hit_and_replay(self):
        path = self.path.with_name("legacy.sqlite3")
        topic_only, replayed = "900001101", "900001102"
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(LEGACY)
            db.execute("INSERT INTO topic VALUES (1,'Fixture','scope','criteria','q[tiab]',"
                       "'2015-01-01','2025-12-31')")
            db.executemany("INSERT INTO paper VALUES (?,?,'2024','','','included')",
                           ((topic_only, "Migrated book"), (replayed, "Replayed book")))
        self.store = Store(path)
        work_id = self.store.work_id(topic_only)
        self.assertEqual(self.store.view("all")[2], [])
        self.assertIn("首次入题 未知", page(self.store, "all", "test", history=True))
        import_search(Store(self.path), self.store)

        results = {}
        for migrated_path, pmid in ((path, topic_only), (self.path, replayed)):
            with self.subTest(pmid=pmid):
                self.store = Store(migrated_path)
                provider = Provider(2)
                pmid_new = "900001103"
                provider.ids = [pmid, pmid_new]
                self.run_topic(provider)
                self.store = Store(migrated_path)
                for history in (False, True):
                    _, _, papers, runs, paths, _ = self.store.view("all", history=history)
                    by_pmid = {paper["pmid"]: paper for paper in papers}
                    old, new = by_pmid[pmid], by_pmid[pmid_new]
                    self.assertIsNone(old["first_observed_at"])
                    self.assertEqual((old["decision"], old["arrival"]), ("included", None))
                    self.assertEqual([row["kind"] for row in paths[old["id"]]], ["pubmed"])
                    self.assertEqual((new["first_observed_at"], new["arrival"]),
                                     (runs[0]["finished_at"], "topic"))
                    self.assertIn("首次入题 未知", page(self.store, "all", "test", history=history))
                results[pmid] = {"first_observed_at": old["first_observed_at"], "decision": old["decision"],
                                 "path_kinds": [row["kind"] for row in paths[old["id"]]]}
        self.assertEqual(Store(path).work_id(topic_only), work_id)
        RECEIPTS["legacy_pathless_works"] = results

    def test_offline_replay_cli_counts_legacy_pathless_work(self):
        search = self.path.with_name("legacy.sqlite3")
        output = self.path.with_name("combined.sqlite3")
        pathless, control = "900001111", "900001112"
        pathless_title = "Exercise and asthma outcomes"
        control_title = "Exercise in patients with asthma: a clinical trial"
        observed = "2026-01-02 05:37:05"
        with closing(sqlite3.connect(search)) as db, db:
            db.executescript(LEGACY)
            db.execute("INSERT INTO topic VALUES (1,'Synthetic exercise and asthma','Human asthma',"
                       "'Prioritize patient outcomes','exercise[tiab] AND asthma[tiab]',"
                       "'2015-01-01','2025-12-31')")
            db.executemany("INSERT INTO paper VALUES (?,?,'2024','2024-01-01','Synthetic',?)",
                           ((pathless, pathless_title, "included"), (control, control_title, "pending")))
            db.execute("""INSERT INTO run(id,version,kind,start,end,state,created_at,finished_at)
                          VALUES (1,1,'backfill','2015-01-01','2025-12-31','complete',?,?)""",
                       (observed, observed))
            db.execute("INSERT INTO discovery VALUES (1,?)", (control,))

        client = FakeCitations()
        for source, key in (("europepmc", "MED:control"), ("openalex", "Wcontrol")):
            client.add(SEED, source, "forward", [{
                "records": (record(source, key, pmid=control, title=control_title),), "total": 1,
            }])
        citation = self.run_tracking(client)
        self.assertEqual(citation["state"], "complete")
        control_observed = min(observed, *(task["finished_at"] for task in citation["tasks"]))
        inputs = {"pubmed": search, "citations": self.path}
        digests = {name: snapshot_digest(path) for name, path in inputs.items()}
        command = [sys.executable, "-m", "inbox.triage_trial", "--pubmed-snapshot", str(search),
                   "--citation-snapshot", str(self.path), "--db", str(output)]
        runs = []
        for attempt in ("import", "reopen"):
            with self.subTest(attempt=attempt):
                result = subprocess.run(command, capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, f"{result.stderr}\nstdout: {result.stdout!r}")
                self.assertEqual(result.stderr, "")
                receipt = json.loads(result.stdout)
                self.assertEqual(receipt["sha256"], digests)
                self.assertEqual(receipt["active_version"], 2)
                self.assertEqual(receipt["merged"], 2)
                self.assertEqual(receipt["candidates"], {"pubmed": 1, "europepmc": 1, "openalex": 1, "citations": 1})
                self.assertEqual(receipt["paths"], {"discovery": 1, "citation_path": 2})
                for layer in ("rules", "visible"):
                    self.assertEqual(receipt["tiers"][layer], {"priority": 1, "review": 1})

                _, counts, papers, _, paths, _ = Store(output).view("all", history=True)
                self.assertEqual(counts, {"included": 1, "pending": 1})
                self.assertEqual({paper["pmid"] for paper in papers}, {pathless, control})
                works = {paper["pmid"]: {
                    "title": paper["title"], "decision": paper["decision"],
                    "first_observed_at": paper["first_observed_at"], "tier": effective_tier(paper),
                    "path_sources": sorted(row.get("source", "pubmed") for row in paths.get(paper["id"], ())),
                } for paper in papers}
                self.assertEqual(works[pathless], {"title": pathless_title, "decision": "included",
                                                  "first_observed_at": None, "tier": "review", "path_sources": []})
                self.assertEqual(works[control], {"title": control_title, "decision": "pending",
                                                 "first_observed_at": control_observed, "tier": "priority",
                                                 "path_sources": ["europepmc", "openalex", "pubmed"]})
                self.assertEqual({name: snapshot_digest(path) for name, path in inputs.items()}, digests)
                runs.append((receipt, works))
        if len(runs) == 2:
            self.assertEqual(runs[0], runs[1])
            RECEIPTS["legacy_pathless_offline_cli"] = {
                "receipt": runs[0][0], "works": runs[0][1], "reopen_same_result": True, "frozen_inputs_unchanged": True,
            }

    def test_v3_pathless_books_stay_unknown_after_citation_and_late_identity_merge(self):
        path = self.path.with_name("v3.sqlite3")
        known, pathless = "900001201", "900001202"
        doi = "10.5555/book-alias"
        with closing(sqlite3.connect(path)) as db, db:
            for statement in SCHEMA:
                db.execute(statement)
            db.execute("PRAGMA user_version=3")
            db.execute("INSERT INTO topic VALUES (1,'Fixture','scope','criteria','q[tiab]',"
                       "'2015-01-01','2025-12-31')")
            db.execute("""INSERT INTO run(id,version,kind,start,end,state,finished_at)
                          VALUES (1,1,'backfill','2015-01-01','2026-01-01','complete','2026-01-02 05:37:05')""")
            db.executemany("INSERT INTO work(id,title,date,decision,created_at) VALUES (?,?,'2024',?,?)", (
                (1, "Known work", "pending", "2026-01-02 14:40:00"),
                (2, "PMID book", "included", "2026-01-02 14:40:00"),
                (3, "DOI book", "skipped", "2026-01-02 14:40:00"),
            ))
            db.executemany("INSERT INTO identifier VALUES (?,?,?)",
                           (("pmid", known, 1), ("pmid", pathless, 2), ("doi", doi, 3)))
            db.execute("INSERT INTO discovery VALUES (1,1)")
        self.store = Store(path)
        self.add_seed(SEED)
        self.store.revise_triage(3, 1, "background", "Fixture reading note")

        client = FakeCitations()
        client.add(SEED, "openalex", "forward", [{"total": 2, "records": (
            record("openalex", "Book", pmid=pathless), record("openalex", "New"),
        )}])
        first = self.run_tracking(client)
        self.assertEqual(first["new_count"], 1)
        self.store = Store(path)
        with self.subTest(route="citation"):
            papers = {paper["id"]: paper for paper in self.store.view("all", history=True)[2]}
            self.assertEqual(papers[1]["first_observed_at"], "2026-01-02 05:37:05")
            self.assertIsNone(papers[2]["first_observed_at"])
            self.assertEqual(papers[2]["decision"], "included")
            self.assertEqual((papers[4]["first_observed_at"], papers[4]["arrival"]),
                             (first["tasks"][1]["finished_at"], "tracking"))

        client.add(SEED, "openalex", "forward", [{"total": 1, "records": (
            record("openalex", "Bridge", pmid=known, doi=doi),
        )}])
        self.assertEqual(self.run_tracking(client)["new_count"], 0)
        self.store = Store(path)
        _, _, papers, _, paths, _ = self.store.view("all", history=True)
        self.assertEqual(len(papers), 3)
        folded = next(paper for paper in papers if paper["pmid"] == known)
        self.assertEqual((folded["id"], folded["doi"], folded["decision"], folded["arrival"]),
                         (1, doi, "skipped", None))
        self.assertEqual({row["kind"] for row in paths[1]}, {"pubmed", "citation"})
        self.assertEqual(folded["triage"]["revisions"][0]["reason"], "Fixture reading note")
        self.assertIsNone(folded["first_observed_at"])
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT work_id FROM work_alias WHERE old_id=3").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT origin_id,decision FROM reading_event WHERE work_id=1").fetchone()[:],
                             (3, "skipped"))
        RECEIPTS["v3_pathless_works"] = {"citation_new_count": first["new_count"],
                                       "merged_first_observed_at": folded["first_observed_at"],
                                       "merged_paths": [row["kind"] for row in paths[1]],
                                       "merged_decision": folded["decision"]}

    def test_stale_add_and_track_form_cannot_write_to_the_new_version(self):
        with InboxServer(0, self.store, Worker(self.store, None, 0, offline=True)) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            opener = build_opener(ProxyHandler({}))
            base = f"http://127.0.0.1:{server.server_port}"

            def post(path, fields):
                return opener.open(base + path, data=urlencode(fields).encode(), timeout=5)

            def form_version():
                with opener.open(base, timeout=5) as response:
                    html = response.read().decode()
                form = html.split('<form action="/seed" method="post">', 1)[1].split("</form>", 1)[0]
                match = re.search(r'name="version" value="(\d+)"', form)
                return int(match[1]) if match else None

            try:
                old = form_version()
                fields = {"csrf": server.token, "version": self.version}
                with post("/topic", dict(DEMO, **fields, query="edited[tiab]")) as response:
                    self.assertIn("主题已保存", response.read().decode())
                before = [dict(seed) for seed in self.store.seeds()]
                seed = dict(fields, version=old, pmid=SECOND, title="New seed", direction="Synthetic",
                            reason="Candidate", tracking=1, tracking_reason="Track it")
                with self.assertRaises(HTTPError) as rejection:
                    post("/seed", seed)
                with rejection.exception as response:
                    self.assertEqual(response.code, 400)
                    self.assertIn("主题版本已更新", response.read().decode())
                self.assertEqual(old, 1)
                self.assertEqual([dict(seed) for seed in self.store.seeds()], before)
                self.assertEqual([seed["pmid"] for seed in self.store.seeds(old)], [SEED])
                current = form_version()
                self.assertEqual(current, 2)
                with post("/seed", dict(seed, version=current)) as response:
                    self.assertIn("课题种子已保存", response.read().decode())
                self.enqueue_tracking()
                queued = self.store.citation_runs()[0]
                self.assertEqual([(row["pmid"], row["tracking_reason"]) for row in queued["seeds"]],
                                 [(SEED, "Original reason"), (SECOND, "Track it")])
                RECEIPTS["stale_add_seed_form"] = {"stale_status": rejection.exception.code, "current": queued}
            finally:
                server.shutdown()
                thread.join(timeout=5)

    def test_retry_then_process_exit_resumes_committed_page_and_keeps_manual_work(self):
        known = self.run_topic().ids[0]
        work_id = self.store.work_id(known)
        self.store.revise_triage(work_id, self.version, "background", "Fixture manual revision")
        self.store.decide(work_id, "included")

        class FailingClient(FakeCitations):
            def page(self, source, handle, direction, cursor):
                if source == "europepmc" and cursor == 1:
                    raise CitationError("fixture HTTP 503")
                return super().page(source, handle, direction, cursor)

        failed = self.run_tracking(paged_client(FailingClient))
        failed_group, empty_group = failed["tasks"]
        self.assertEqual((failed["state"], failed_group["state"], empty_group["state"]), ("partial", "failed", "empty"))
        self.assertEqual((failed_group["total"], failed_group["fetched"]), (3, 1))
        self.store.retry_citation(failed["id"])
        code = """
import os, sys
from inbox.test_tracking import paged_client
from inbox.store import Store
from inbox.worker import collect_citations
store = Store(sys.argv[1])
stage = store.stage_citation
def stage_then_exit(*args):
    stage(*args)
    os._exit(73)
store.stage_citation = stage_then_exit
collect_citations(store, paged_client(), store.claim_citation())
"""
        process = subprocess.run([sys.executable, "-c", code, str(self.path)], timeout=10)
        self.assertEqual(process.returncode, 73)
        self.store = Store(self.path)
        interrupted = self.store.citation_runs()[0]
        task = interrupted["tasks"][0]
        self.assertEqual((interrupted["state"], task["fetched"], json.loads(task["cursor"])["next"]),
                         ("running", 2, 2))
        client = paged_client()
        collect_citations(self.store, client, self.store.claim_citation())
        self.assertEqual(client.calls, [("europepmc", SEED, "forward", 2)])
        recovered = self.store.citation_runs()[0]
        self.assertEqual((recovered["state"], recovered["candidates"], recovered["new_count"]), ("complete", 3, 2))
        self.assertEqual(recovered["started_at"], failed["started_at"])
        rerun = self.run_tracking(paged_client())
        self.assertEqual((rerun["state"], rerun["candidates"], rerun["new_count"]), ("complete", 3, 0))
        _, _, papers, _, paths, _ = self.store.view("all")
        paper = next(p for p in papers if p["id"] == work_id)
        self.assertEqual((paper["decision"], paper["triage"]["revisions"][0]["reason"]),
                         ("included", "Fixture manual revision"))
        self.assertEqual(len(paths[work_id]), 2)
        RECEIPTS["failure_interruption_recovery_and_replay"] = {
            "failed": failed, "process_exit_code": process.returncode, "interrupted": interrupted,
            "resumed_calls": client.calls, "recovered": recovered, "rerun": rerun,
            "manual_revision": dict(paper["triage"]["revisions"][0]), "reading_decision": paper["decision"],
        }

    def test_partial_coverage_and_truncation_are_not_a_complete_zero(self):
        client = FakeCitations()
        client.add(SEED, "europepmc", "forward", [{"total": None, "records": ()}])
        client.add(SEED, "openalex", "forward", [{"total": 1001, "records": (), "truncated": True}])
        partial = self.run_tracking(client)
        self.assertEqual((partial["state"], partial["new_count"]), ("partial", 0))
        self.assertEqual([task["state"] for task in partial["tasks"]], ["incomplete", "truncated"])
        html = page(self.store, "all", "test")
        self.assertIn("覆盖不足", html)
        self.assertIn("截断", html)
        self.assertNotIn("完整检查，净新增 0", html)
        client.failures[("europepmc", SEED, "forward")] = CitationError("fixture EPMC refusal", "auth")
        client.failures[("openalex", SEED, "forward")] = CitationError("fixture OA refusal", "auth")
        failed = self.run_tracking(client)
        self.assertEqual((failed["state"], failed["new_count"]), ("failed", 0))
        RECEIPTS["coverage_limits"] = {"partial": partial, "failed": failed}

    def test_track_once_returns_the_resumed_round_after_all_current_seeds_are_cancelled(self):
        client = FakeCitations()
        failed = self.run_tracking(client)
        self.assertEqual(failed["state"], "failed")
        client.add(SEED, "europepmc", "forward", [{"total": 0, "records": ()}])
        newer_id = self.store.enqueue_citation()
        collect_citations(self.store, client, self.store.claim_citation())
        self.store.set_tracking(self.seed_id, self.version, False)
        self.store.retry_citation(failed["id"])
        with patch("inbox.worker.CitationClient", return_value=client):
            result = track_once(self.store, self.interval)
        self.assertGreater(newer_id, result["run"]["id"])
        self.assertEqual((result["run"]["id"], result["run"]["state"]), (failed["id"], "complete"))
        self.assertEqual([seed["pmid"] for seed in result["run"]["seeds"]], [SEED])
        self.assertIsNone(self.store.claim_citation())
        RECEIPTS["resume_frozen_round_from_trial_entry"] = {"failed": failed, "resumed": result}

    def test_trial_cli_only_processes_a_while_b_citation_and_pubmed_are_queued(self):
        seed = {"pmid": SEED, "title": "Fixture A", "direction": "Synthetic", "reason": "Fixture selection",
                "tracking": 1, "tracking_reason": "Fixture tracking"}
        for mode in ("--collect", "--track-once"):
            for scheduled in (False, True):
                with self.subTest(mode=mode, b_scheduled=scheduled):
                    db_path = self.path.with_name(f"{mode}-{scheduled}.sqlite3")
                    a = Store(db_path)
                    b = a.for_topic(2)
                    version_b = b.save(dict(DEMO, name="Fixture B"))
                    b.add_seed(dict(seed, pmid=SECOND, title="Fixture B"))
                    b.schedule_tracking(2, now=self.tick)
                    if scheduled:
                        b.schedule_tracking(2, now=self.tick + 2)
                    else:
                        b.enqueue_citation()
                    b.enqueue("backfill")
                    collect(b, Provider(), b.claim(topic_id=2))
                    b.enqueue("backfill")

                    # Exercise migration with an existing B job under the old singleton index.
                    with a.connection(write=True) as db:
                        db.execute("DROP INDEX one_active_citation_run")
                        db.execute("""CREATE UNIQUE INDEX one_active_citation_run ON citation_run ((1))
                                      WHERE state IN ('queued','running')""")
                        db.execute("PRAGMA user_version=7")
                    with patch("inbox.trial.TRIAL_SEEDS", (seed,)):
                        a = Store(db_path)
                        version_a, _ = load(a)

                    if mode == "--track-once":
                        a.schedule_tracking(2, now=self.tick)
                    elif not scheduled:
                        a.enqueue_citation()  # Resume A while an older B round is queued.

                    b_citations = b.citation_runs()
                    b_pubmed = b.view("all")[3]
                    with a.connection() as db:
                        b_schedule = db.execute("SELECT * FROM citation_schedule WHERE id=2").fetchone()
                    self.assertEqual(b_citations[0]["version"], version_b)
                    self.assertEqual((b_citations[0]["state"], b_pubmed[0]["state"]), ("queued", "queued"))

                    client = FakeCitations()
                    client.add(SEED, "europepmc", "forward", [{"total": 0, "records": ()}])
                    output = StringIO()
                    with (patch.object(sys, "argv", ["inbox.trial", "--db", str(db_path), mode]),
                          patch("inbox.trial.TRIAL_SEEDS", (seed,)),
                          patch("inbox.trial.CitationClient", return_value=client),
                          patch("inbox.worker.CitationClient", return_value=client), redirect_stdout(output)):
                        trial_main()
                    raw = output.getvalue()
                    receipt = json.loads(raw[raw.index("{"):])
                    if mode == "--track-once":
                        self.assertEqual(receipt["baseline"],
                                         {"topic_candidates": 0, "citation_candidates": 0, "unique_works": 0})
                        receipt = receipt["run"]
                    self.assertEqual((receipt["state"], receipt["version"]), ("complete", version_a))
                    self.assertEqual(bool(receipt["scheduled_at"]), mode == "--track-once")
                    self.assertEqual(a.citation_runs()[0]["id"], receipt["id"])
                    self.assertEqual({call[1] for call in client.calls}, {SEED})
                    self.assertEqual(b.citation_runs(), b_citations)
                    self.assertEqual(b.view("all")[3], b_pubmed)
                    with a.connection() as db:
                        self.assertEqual(db.execute("SELECT * FROM citation_schedule WHERE id=2").fetchone(),
                                         b_schedule)

    def test_public_trial_load_and_http_tracking_controls_in_offline_mode(self):
        trial = Store(self.path.with_name("trial.sqlite3"))
        version, added = load(trial)
        self.assertEqual(added, [seed["pmid"] for seed in TRIAL_SEEDS])
        self.assertEqual(load(trial), (version, []))
        worker = Worker(trial, None, 0, offline=True, tracking_interval=1)
        with InboxServer(0, trial, worker) as server:
            threads = [Thread(target=server.serve_forever, daemon=True), Thread(target=worker.run, daemon=True)]
            for thread in threads:
                thread.start()
            opener = build_opener(ProxyHandler({}))
            base = f"http://127.0.0.1:{server.server_port}"
            seed = trial.seeds()[0]
            fields = {"csrf": server.token, "version": version, "seed_id": seed["id"],
                      "arrival": "tracking"}
            states = []
            try:
                for tracking, reason in ((0, ""), (1, "Restored by the fixture")):
                    data = urlencode(dict(fields, tracking=tracking, tracking_reason=reason,
                                          tracking_revision=trial.seeds()[0]["tracking_revision"])).encode()
                    with opener.open(base + "/seed-tracking", data=data, timeout=5) as response:
                        html = response.read().decode()
                        self.assertIn("arrival=tracking", response.url)
                        self.assertIn("离线试用已暂停网络采集", html)
                        self.assertIn("定期引文新增", html)
                    states.append(trial.seeds()[0]["tracking"])
                self.assertEqual(states, [0, 1])
                self.assertEqual(trial.seeds()[0]["tracking_reason"], "Restored by the fixture")
                self.assertEqual(trial.citation_runs(), [])
                with trial.connection() as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM citation_schedule").fetchone()[0], 0)
            finally:
                worker.stop.set()
                worker.wake.set()
                server.shutdown()
                for thread in threads:
                    thread.join(timeout=5)
        RECEIPTS["offline_trial_entry"] = {"seed_pmids": added, "tracking_after_http_actions": states,
                                            "citation_runs": trial.citation_runs()}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path, required=True)
    options = parser.parse_args()
    result = unittest.main(argv=[sys.argv[0], "-v"], exit=False).result
    options.receipt.write_text(json.dumps({
        "issue": ISSUE, "archive": ARCHIVE, "completed_at_utc": datetime.now(UTC).isoformat(),
        "environment": f"{platform.system()} {platform.machine()}",
        "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
        "tests_run": result.testsRun, "passed": result.wasSuccessful(),
        "failures": [str(test) for test, _ in result.failures + result.errors],
        "cases": RECEIPTS,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sys.exit(not result.wasSuccessful())
