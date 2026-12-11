"""M3 business invariants with isolated SQLite databases and synthetic providers."""

import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Thread
from time import monotonic, sleep
from unittest.mock import Mock

from .demo import DEMO
from .maintenance import status
from .pubmed import BATCH_SIZE, Paper
from .store import Store
from .test_citations import FakeCitations, record
from .test_inbox import Provider
from .test_triage import Model
from .triage_model import ModelUnavailable
from .worker import Worker, collect, collect_citations


CRASH_AFTER_BATCH = """
import os
import sys
from inbox.pubmed import BATCH_SIZE
from inbox.store import Store
from inbox.test_inbox import Provider
from inbox.worker import collect

store = Store(sys.argv[1])
stage = store.stage
def commit_then_exit(*args):
    stage(*args)
    os._exit(73)
store.stage = commit_then_exit
collect(store, Provider(BATCH_SIZE + 1), store.claim())
"""


class TopicsTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "topics.sqlite3"
        self.a = Store(self.path)
        self.b = self.a.for_topic(2)
        self.a.save(dict(DEMO, name="Synthetic A", query="fixture-a", start="2020-01-01", end="2020-01-02"))
        self.b.save(dict(DEMO, name="Synthetic B", query="fixture-b", start="2020-01-02", end="2020-01-03"))

    def finish(self, topic, provider):
        run = topic.enqueue("backfill")
        job = self.a.claim()
        self.assertEqual(job["id"], run)
        collect(self.a, provider, job)
        return run

    def run_screening(self, sizes, *, unavailable=None):
        submissions = []

        class TopicModel(Model):
            def screen(self, topic, title):
                topic_id = topic["topic_id"]
                submissions.append((topic_id, title))
                if topic_id == unavailable:
                    raise ModelUnavailable("synthetic pause")
                return super().screen(topic, title)

        topics = (self.a, self.b)
        for topic, size in zip(topics, sizes):
            if size:
                self.finish(topic, Provider(size))
        if all(sizes):
            work_id = self.a.work_id(Provider().ids[0])
            self.a.decide(work_id, "included")
            self.b.decide(work_id, "skipped")

        model = TopicModel()
        worker = Worker(self.a, None, 0, model=model, offline=True)
        worker.wake.wait = Mock(side_effect=lambda _: worker.stop.set())
        worker.run()
        worker.wake.wait.assert_called_once_with(1)
        self.assertEqual(len(submissions), len(set(submissions)))

        remaining = []
        for topic, size in zip(topics, sizes):
            with topic.connection() as db:
                version = topic.topic(db)["version"]
                rows = db.execute("SELECT title FROM triage_result WHERE version=? AND engine=?",
                                  (version, model.version))
                titles = {row["title"] for row in rows}
            self.assertEqual(titles, {title for topic_id, title in submissions if topic_id == topic.topic_id})
            remaining.append(size - len(titles))
        if all(sizes):
            self.assertEqual(self.a.view("all")[1].get("included"), 1)
            self.assertEqual(self.b.view("all")[1].get("skipped"), 1)
        return [topic_id for topic_id, _ in submissions], remaining

    def test_screening_rotates_after_success_with_long_first_queue(self):
        self.assertEqual(self.run_screening((12, 1)), ([1, 2] + [1] * 11, [0, 0]))

    def test_screening_drains_long_second_queue(self):
        self.assertEqual(self.run_screening((1, 12)), ([1] + [2] * 12, [0, 0]))

    def test_screening_waits_when_both_queues_are_empty(self):
        self.assertEqual(self.run_screening((0, 0)), ([], [0, 0]))

    def test_screening_continues_when_peer_is_paused(self):
        self.assertEqual(self.run_screening((3, 2), unavailable=2), ([1, 2, 1, 1], [0, 1]))

    def test_admission_and_decision_are_safe_across_concurrent_topic_requests(self):
        barrier = Barrier(4)

        def submit(topic):
            barrier.wait(timeout=3)
            try:
                return topic.enqueue("backfill")
            except ValueError as failure:
                self.assertIn("正在运行", str(failure))
                return None

        with ThreadPoolExecutor(max_workers=4) as threads:
            admitted = list(threads.map(submit, (self.a, self.b, self.a, self.b)))
        self.assertEqual(sum(run is not None for run in admitted[::2]), 1)
        self.assertEqual(sum(run is not None for run in admitted[1::2]), 1)
        provider = Provider()
        first = self.a.claim()
        collect(self.a, provider, first)
        work_id = self.a.work_id(provider.ids[0])
        topic = self.a.for_topic(first["topic_id"])
        job = self.a.claim()
        barrier = Barrier(2)

        def decide():
            barrier.wait(timeout=3)
            topic.decide(work_id, "included")

        with ThreadPoolExecutor(max_workers=2) as threads:
            decision = threads.submit(decide)
            barrier.wait(timeout=3)
            collect(self.a, provider, job)
            decision.result(timeout=3)
        peer = self.a.for_topic(job["topic_id"])
        peer.decide(work_id, "skipped")
        self.assertEqual(topic.view("all")[1], {"included": 1})
        self.assertEqual(peer.view("all")[1], {"skipped": 1})
        unique, summaries = self.a.overview()
        self.assertEqual(unique, 1)
        self.assertEqual([r["total"] for r in summaries], [1, 1])
        self.assertEqual([r["new_count"] for r in summaries], [1, 1])
        a_status, b_status = (status(self.path, topic_id=topic_id) for topic_id in (1, 2))
        self.assertEqual([a_status["runs"], b_status["runs"]], [1, 1])
        self.assertEqual([a_status["global_works"], b_status["global_works"]], [1, 1])
        self.assertEqual([a_status["decisions"], b_status["decisions"]],
                         [self.a.view("all")[1], self.b.view("all")[1]])
        with self.a.connection() as db:
            self.assertEqual(list(map(tuple, db.execute(
                "SELECT version,end FROM checkpoint ORDER BY version"))), [(1, "2020-01-03"), (2, "2020-01-04")])
        self.assertIsNone(self.a.claim())

    def test_failed_publication_is_atomic_and_a_zero_success_advances_only_its_topic(self):
        provider = Provider()
        self.finish(self.a, provider)
        self.finish(self.b, provider)
        work_id = self.a.work_id(provider.ids[0])
        self.a.decide(work_id, "included")
        self.b.decide(work_id, "skipped")
        a_run = self.a.enqueue("incremental", today=date(2020, 1, 5))
        b_run = self.b.enqueue("incremental", today=date(2020, 1, 6))
        with self.a.connection(write=True) as db:
            db.execute("""CREATE TRIGGER test_a_failure BEFORE INSERT ON checkpoint WHEN NEW.version=1
                          BEGIN SELECT RAISE(ABORT, 'synthetic A publication fault'); END""")

        class ByTopic(Provider):
            def search(self, query, start, end, kind):
                return (["900000099"] if query == "fixture-a" else []), "test-search"

        worker = Worker(self.a, ByTopic(), 0, tracking_interval=0)
        thread = Thread(target=worker.run, daemon=True)
        thread.start()
        try:
            self.assertTrue(self._wait_for(lambda: self.b.view("all")[3][0]["state"] == "complete"))
        finally:
            worker.stop.set()
            worker.wake.set()
            thread.join(timeout=3)

        _, overview = self.a.overview()
        self.assertEqual([r["checkpoint"] for r in overview], ["2020-01-03", "2020-01-06"])
        self.assertEqual(self.a.view("all")[3][0]["state"], "failed")
        self.assertEqual(self.b.view("all")[3][0]["new_count"], 0)
        self.assertIsNone(self.a.work_id("900000099"))
        self.assertEqual(self.a.view("all")[1], {"included": 1})
        self.assertEqual(self.b.view("all")[1], {"skipped": 1})
        with self.a.connection(write=True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM staging WHERE run_id=?", (a_run,)).fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM discovery WHERE run_id=?", (b_run,)).fetchone()[0], 0)
            db.execute("DROP TRIGGER test_a_failure")
        with self.assertRaisesRegex(ValueError, "找不到"):
            self.b.retry(a_run)
        self.a.retry(a_run)
        replay = Provider(0)
        collect(self.a, replay, self.a.claim())
        self.assertEqual(replay.calls, [])
        self.assertEqual(self.a.view("all")[1], {"included": 1, "pending": 1})
        self.assertEqual([r["checkpoint"] for r in self.a.overview()[1]], ["2020-01-05", "2020-01-06"])

    @staticmethod
    def _wait_for(condition):
        deadline = monotonic() + 5
        while monotonic() < deadline:
            if condition():
                return True
            sleep(.01)
        return False

    def test_abrupt_exit_and_same_window_replay_preserve_other_topic(self):
        provider = Provider(BATCH_SIZE + 1)
        original = self.finish(self.a, Provider())
        work_id = self.a.work_id(provider.ids[0])
        self.a.decide(work_id, "included")
        run = self.b.enqueue("backfill")
        process = subprocess.run([sys.executable, "-c", CRASH_AFTER_BATCH, str(self.path)],
                                 capture_output=True, timeout=8)
        self.assertEqual(process.returncode, 73, process.stderr)
        self.a = Store(self.path)
        self.b = self.a.for_topic(2)
        self.assertEqual(self.a.view("all")[1], {"included": 1})
        _, interim = self.a.overview()
        self.assertEqual([r["checkpoint"] for r in interim], ["2020-01-03", None])
        self.assertEqual([r["total"] for r in interim], [1, 0])
        job = self.a.claim()
        self.assertEqual((job["id"], job["next_offset"]), (run, BATCH_SIZE))
        collect(self.a, provider, job)
        self.assertEqual([operation for operation, _ in provider.calls], ["esummary.fcgi"])
        self.b.decide(work_id, "skipped")
        self.finish(self.b, provider)
        self.assertEqual(self.b.view("all")[3][0]["new_count"], 0)
        self.assertEqual(self.a.view("all")[3][0]["id"], original)
        self.assertEqual(self.a.view("all")[1], {"included": 1})
        self.assertEqual(self.b.view("all")[1], {"pending": BATCH_SIZE, "skipped": 1})
        unique, totals = self.a.overview()
        self.assertEqual(unique, BATCH_SIZE + 1)
        self.assertEqual([r["total"] for r in totals], [1, BATCH_SIZE + 1])
        with self.a.connection() as db:
            self.assertFalse(list(db.execute("PRAGMA foreign_key_check")))

    def test_identity_merge_reuses_topic_path_and_dates_new_by_first_topic_entry(self):
        a_run = self.finish(self.a, Provider())
        self.a.decide(1, "included")
        self.b.add_seed({"pmid": "910000000", "title": "Seed", "direction": "Synthetic", "reason": "Synthetic"})
        citations = FakeCitations()
        doi = "10.5555/topics-fixture"
        citations.add("910000000", "europepmc", "forward", [
            {"records": [record("europepmc", "fixture-two", doi=doi)], "total": 1}])
        self.b.enqueue_citation()
        collect_citations(self.a, citations, self.a.claim_citation())
        other_id = self.b.view("all")[2][0]["id"]
        self.b.decide(other_id, "skipped")
        with self.a.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at='2020-01-02 12:00:00' WHERE id=?", (a_run,))
        next_run = self.a.enqueue("backfill")
        self.a.claim()
        self.a.snapshot(next_run, ["900000000"], "test-search")
        self.a.stage(next_run, 0, [Paper("900000000", "Synthetic link", "2020", "", "Fixture", doi)], "test-page")
        self.a.complete(next_run)

        self.assertEqual(self.a.view("all")[2][0]["first_observed_at"], "2020-01-02 12:00:00")
        b = self.b.view("all", history=True)
        self.assertEqual((b[2][0]["id"], b[2][0]["decision"], b[2][0]["reading_conflict"]), (1, "skipped", 0))
        self.assertEqual([path["kind"] for path in b[4][1]], ["citation"])
        _, yesterday = self.a.overview(day=date(2020, 1, 2))
        _, today = self.a.overview(day=datetime.now(UTC).date())
        self.assertEqual([r["new_count"] for r in yesterday], [1, 0])
        self.assertEqual([r["new_count"] for r in today], [0, 1])
        self.b.decide(other_id, "pending")
        self.assertEqual(self.a.view("all")[1], {"included": 1})
        self.assertEqual(self.b.view("all")[1], {"pending": 1})
