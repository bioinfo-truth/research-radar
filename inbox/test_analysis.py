"""Issue 64 isolation fixture, delivery replay and regenerable public JSON samples."""

import argparse
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from .__main__ import InboxServer
from .analysis import deliver, freeze
from .classification import classification_snapshot
from .store import Store
from .test_citations import FakeCitations, record
from .test_inbox import Provider
from .test_zotero import PDF, FixtureLibrary, LoopbackAPI, run_server
from .worker import collect, collect_citations
from .zotero import ZoteroSync


SHARED = "964000001"
A_PRIVATE = "964000002"
A_PENDING = "964000003"
B_PRIVATE = "964000004"
LIBRARY = "users/42"
STAMP = "2026-01-02 12:00:00"
TITLES = {
    SHARED: "合成共享论文：人群随访",
    A_PRIVATE: "合成甲私有论文：测量新方法",
    A_PENDING: "合成甲待筛论文",
    B_PRIVATE: "合成乙私有论文：系统综述",
}


def search(topic, pmids):
    provider = Provider(len(pmids))
    provider.ids = pmids
    provider.publication_types = {pmid: {"title": TITLES[pmid]} for pmid in pmids}
    run = topic.enqueue("backfill")
    collect(topic, provider, topic.claim())
    return run


def track(topic, source):
    seed = f"96400009{topic.topic_id}"
    topic.add_seed({"pmid": seed, "title": f"合成种子 {topic.topic_id}",
                    "direction": "随访", "reason": "合成引文测试"})
    hits = FakeCitations()
    hit = record(source, "W64001" if source == "openalex" else "MED:" + SHARED,
                 pmid=SHARED, title=TITLES[SHARED])
    hits.add(seed, source, "forward", [{"records": [hit], "total": 1}])
    run = topic.enqueue_citation()
    collect_citations(topic, hits, topic.claim_citation())
    return run


def seed_fixture(path):
    a = Store(path)
    b = a.for_topic(2)
    for store, name in ((a, "合成甲"), (b, "合成乙")):
        store.save({"name": name, "scope": name, "criteria": "合成试验",
                    "query": f"synthetic-{store.topic_id}[tiab]",
                    "start": "2025-01-01", "end": "2025-01-31"})
    search(a, [SHARED, A_PRIVATE, A_PENDING])
    search(a, [SHARED])
    search(b, [SHARED, B_PRIVATE])
    track(a, "openalex")
    track(b, "europepmc")
    shared, private = a.work_id(SHARED), a.work_id(A_PRIVATE)
    a.decide(shared, "included")
    b.decide(shared, "skipped")
    a.decide(private, "included")
    b.decide(b.work_id(B_PRIVATE), "included")

    current = next(work for work in a.catalog(topic_id=1) if work["id"] == shared)
    a.revise_classification(shared, "clinical", ("clinical", "rct"),
                            expected_snapshot=classification_snapshot(current))
    with a.connection(write=True) as db:
        db.execute("INSERT INTO topic_selection(topic_id,work_id,selected_at) VALUES (1,?,?)",
                   (private, STAMP))
        # A historical included membership whose discovery record is unavailable.
        legacy = db.execute("INSERT INTO work(title,journal) VALUES (?,?)",
                            ("合成甲旧书目", "合成资料集")).lastrowid
        db.execute("INSERT INTO topic_work(topic_id,work_id) VALUES (1,?)", (legacy,))
        db.execute("""INSERT INTO zotero_sync(work_id,library,state,item_key,attachment_key,pmid)
                      VALUES (?,?,'ready','SHARED22','SHPDF222',?)""", (shared, LIBRARY, SHARED))
    a.decide(legacy, "included")
    return a, legacy


def human_facts(store):
    """Read original rows including full bindings, event history and manual classification."""
    with store.connection() as db:
        tables = ("topic_work", "reading_event", "classification_revision", "zotero_sync")
        return {table: list(map(tuple, db.execute(f"SELECT * FROM {table} ORDER BY rowid"))) for table in tables}


def write_samples(directory):
    with TemporaryDirectory() as tmp:
        store, _ = seed_fixture(Path(tmp) / "fixture.sqlite3")
        before = human_facts(store)
        input_id = freeze(store, LIBRARY)
        receipts = []
        documents = {}
        for mode in ("type", "source"):
            result, receipt = deliver(store, input_id, mode)
            assert deliver(store, input_id, mode) == (result, receipt)
            documents[mode] = result
            receipts.append(receipt)
        assert human_facts(store) == before
        documents["receipts"] = receipts
        directory.mkdir(parents=True, exist_ok=True)
        for name, document in documents.items():
            (directory / f"issue64-{name}.json").write_text(
                json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )


class TopicAnalysisTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_path = Path(tmp.name) / "synthetic.sqlite3"
        self.a, self.legacy = seed_fixture(self.db_path)
        self.b = self.a.for_topic(2)
        self.shared = self.a.work_id(SHARED)
        self.private = self.a.work_id(A_PRIVATE)
        self.peer = self.b.work_id(B_PRIVATE)
        self.before = human_facts(self.a)

    def check_result(self, store, input_id, mode, expected):
        result, receipt = deliver(store, input_id, mode)
        self.assertEqual(result["input_id"], input_id)
        self.assertEqual(result["topic_id"], store.topic_id)
        self.assertEqual(result["mode"], mode)
        refs = {w["work_id"]: w for w in result["references"]}
        ids = {i for members in expected.values() for i in members}
        self.assertEqual(set(refs), ids)
        self.assertEqual(len(result["references"]), len(ids))
        self.assertEqual(result["work_count"], len(ids))
        self.assertEqual(len(result["groups"]), len(expected))
        self.assertEqual({(g["dimension"], g["key"]): (g["count"], g["work_ids"])
                          for g in result["groups"]},
                         {key: (len(members), sorted(members)) for key, members in expected.items()})
        for key in ("delivery_id", "input_id", "mode", "topic_id", "work_count"):
            self.assertEqual(result[key], receipt[key])
        self.assertTrue(receipt["notification_id"])
        return result, refs

    def test_both_topics_types_sources_and_traceable_citations(self):
        a = freeze(self.a, LIBRARY)
        b = freeze(self.b, LIBRARY)
        self.assertEqual(freeze(self.a, LIBRARY), a)
        expected_types = {("type", "clinical"): [self.shared], ("type", "technology"): [self.private],
                          ("type", "unclassified"): [self.legacy], ("tag", "clinical"): [self.shared],
                          ("tag", "rct"): [self.shared], ("tag", "unknown"): [self.private, self.legacy]}
        data, refs = self.check_result(self.a, a, "type", expected_types)
        expected_sources = {("source", "pubmed"): [self.shared, self.private], ("source", "openalex"): [self.shared],
                            ("source", "recommendation"): [self.private], ("source", "unknown"): [self.legacy]}
        other, other_refs = self.check_result(self.a, a, "source", expected_sources)
        self.assertEqual(refs, other_refs)
        self.assertNotEqual(data["delivery_id"], other["delivery_id"])
        for result in (data, other):
            self.assertNotIn(B_PRIVATE, json.dumps(result))
            self.assertNotIn(A_PENDING, json.dumps(result))
        shared = refs[self.shared]
        self.assertEqual(shared["title"], TITLES[SHARED])
        self.assertEqual(shared["pmid"], SHARED)
        self.assertEqual(shared["classification_revision"], 1)
        self.assertEqual(set(shared["tags"]), {"clinical", "rct"})
        self.assertEqual(shared["zotero"]["item_key"], "SHARED22")
        self.assertEqual(shared["zotero"]["attachment_key"], "SHPDF222")
        self.assertEqual(shared["zotero"]["library"], LIBRARY)
        discoveries = shared["discoveries"]
        self.assertEqual(sorted((e["source"], e["run_id"]) for e in discoveries),
                         [("openalex", 1), ("pubmed", 1), ("pubmed", 2)])
        self.assertEqual({e["version"] for e in discoveries}, {1})
        citation = next(e for e in discoveries if e["source"] == "openalex")
        self.assertEqual((citation["direction"], citation["seed_id"]), ("forward", 1))
        self.assertEqual(refs[self.private]["title"], TITLES[A_PRIVATE])
        self.assertEqual(refs[self.private]["pmid"], A_PRIVATE)
        self.assertIsNone(refs[self.private]["zotero"])
        self.assertEqual(refs[self.legacy]["discoveries"], [])
        self.assertEqual(refs[self.legacy]["journal"], "合成资料集")

        data, refs = self.check_result(self.b, b, "type", {("type", "synthesis"): [self.peer],
                                                           ("tag", "unknown"): [self.peer]})
        other, other_refs = self.check_result(self.b, b, "source", {("source", "pubmed"): [self.peer]})
        self.assertEqual(refs, other_refs)
        for result in (data, other):
            self.assertNotIn(A_PRIVATE, json.dumps(result))
            self.assertNotIn(SHARED, json.dumps(result))
        self.assertEqual(refs[self.peer]["discoveries"][0]["run_id"], 3)
        for store, foreign_id in ((self.a, b), (self.b, a)):
            with self.assertRaises(LookupError):
                deliver(store, foreign_id, "source")
        self.assertEqual(human_facts(self.a), self.before)

    def test_timeout_resume_and_concurrent_delivery_replay(self):
        input_id = freeze(self.a, LIBRARY)
        # At least one real batch commits; the next transaction sees an expired clock.
        with patch("inbox.analysis.BATCH_SIZE", 1), patch("inbox.analysis.time.monotonic", side_effect=[0, 0, 2]):
            with self.assertRaises(TimeoutError):
                deliver(self.a, input_id, "source", timeout=1)
        with self.a.connection() as db:
            self.assertEqual(tuple(db.execute("SELECT next_index,receipt FROM analysis_delivery").fetchone()),
                             (1, None))
            self.assertEqual(db.execute("SELECT count(*) FROM analysis_notification").fetchone()[0], 0)

        before_resume = human_facts(self.a)
        self.assertEqual(before_resume, self.before)
        restarted = Store(self.db_path)
        barrier = Barrier(3)

        def replay():
            barrier.wait(timeout=10)
            return deliver(restarted, input_id, "source")

        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = [pool.submit(replay) for _ in range(3)]
            deliveries = [job.result(timeout=15) for job in jobs]
        self.assertEqual(deliveries, [deliveries[0]] * 3)
        self.assertEqual(deliver(self.a, input_id, "source"), deliveries[0])
        result, receipt = deliveries[0]
        self.assertEqual({e["key"]: sorted(e["work_ids"]) for e in result["groups"]},
                         {"pubmed": [self.shared, self.private], "openalex": [self.shared],
                          "recommendation": [self.private], "unknown": [self.legacy]})
        with self.a.connection() as db:
            notifications = [row[0] for row in db.execute("SELECT delivery_id FROM analysis_notification")]
            self.assertEqual(notifications, [receipt["notification_id"]])
            deliveries = list(db.execute("SELECT next_index,receipt FROM analysis_delivery"))
            self.assertEqual(len(deliveries), 1)
            self.assertEqual(deliveries[0]["next_index"], 3)
            self.assertEqual(json.loads(deliveries[0]["receipt"]), receipt)
        self.assertEqual(human_facts(self.a), self.before)

    def test_single_topic_reader_preview_pdf_and_revocation(self):
        library = FixtureLibrary()
        library.parent(key="SHARED22", doi=None, pmid=SHARED)
        library.attachment(key="SHPDF222", parentItem="SHARED22")
        self.addCleanup(run_server(library))
        ports = {}
        for topic in (1, 2):
            reader = Store(self.db_path, read_only=True).for_topic(topic)
            sync = ZoteroSync(reader, LoopbackAPI(library.base, library_type="user"))
            server = InboxServer(0, reader, None, zotero=sync, read_only_topic=topic)
            self.addCleanup(run_server(server))
            ports[topic] = server.server_port
            with self.assertRaises(PermissionError):
                freeze(reader, LIBRARY)
            with self.assertRaises(PermissionError):
                deliver(reader, "unknown", "type")

        def request(topic, path):
            with closing(HTTPConnection("127.0.0.1", ports[topic], timeout=5)) as client:
                client.request("GET", path)
                response = client.getresponse()
                return response.status, response.read()

        a = freeze(self.a, LIBRARY)
        deliver(self.a, a, "type")
        for topic, expected in ((1, {self.shared, self.private}), (2, {self.peer})):
            status, body = request(topic, f"/analysis?topic={topic}")
            self.assertEqual(status, 200)
            page = body.decode()
            self.assertEqual(request(topic, "/analysis"), (status, body))
            self.assertEqual({int(i) for i in re.findall(r'id="ref-(\d+)"', page)}, expected)
            self.assertEqual({int(i) for i in re.findall(r'href="#ref-(\d+)"', page)}, expected)
            self.assertIn('id="type"', page)
            self.assertIn('id="source"', page)
            self.assertNotIn(TITLES[A_PENDING], page)
            self.assertNotIn("合成甲旧书目", page)
            missing = request(topic, "/analysis?topic=99")
            self.assertEqual(missing[0], 404)
            for params in (f"topic={3-topic}", f"topic={topic}&topic={topic}", f"input_id={a}"):
                self.assertEqual(request(topic, "/analysis?" + params), missing)
            if topic == 1:
                self.assertIn(TITLES[A_PRIVATE], page)
                self.assertIn(TITLES[SHARED], page)
                self.assertNotIn(TITLES[B_PRIVATE], page)
                self.assertIn(f'href="/fulltext/{self.shared}?topic=1"', page)
                self.assertNotIn(f'/fulltext/{self.private}', page)
            else:
                self.assertIn(TITLES[B_PRIVATE], page)
                self.assertNotIn(TITLES[SHARED], page)
                self.assertNotIn(TITLES[A_PRIVATE], page)
                self.assertNotIn("/fulltext/", page)
                self.assertEqual(request(topic, f"/fulltext/{self.shared}?topic=2"), missing)
        self.assertEqual(library.calls, [])
        if shutil.which("pdfinfo"):
            self.assertEqual(request(1, f"/fulltext/{self.shared}?topic=1"), (200, PDF))
        self.assertEqual(human_facts(self.a), self.before)
        self.a.decide(self.shared, "skipped")
        self.assertNotIn(TITLES[SHARED], request(1, "/analysis")[1].decode())
        self.assertEqual(request(1, f"/fulltext/{self.shared}?topic=1")[0], 404)

    def test_empty_freeze_has_two_empty_deliveries(self):
        self.b.decide(self.peer, "skipped")
        before = human_facts(self.a)
        b = freeze(self.b, LIBRARY)
        for mode in ("type", "source"):
            self.check_result(self.b, b, mode, {})
        self.assertEqual(human_facts(self.a), before)

    def test_cli_rejects_unrelated_database_before_migration(self):
        other = self.db_path.with_name("other.sqlite3")
        with closing(sqlite3.connect(other)) as db:
            db.execute("CREATE TABLE unrelated(id INTEGER)")
        before = other.read_bytes()
        attempt = subprocess.run([sys.executable, "-m", "inbox.analysis", "--db", str(other),
                                  "--topic", "1", "freeze"], capture_output=True)
        self.assertNotEqual(attempt.returncode, 0)
        self.assertEqual(other.read_bytes(), before)

    def test_cli_delivery_is_byte_identical_on_replay(self):
        command = [sys.executable, "-m", "inbox.analysis", "--db", str(self.db_path), "--topic", "1"]
        input_id = subprocess.check_output([*command, "freeze", "--library", LIBRARY], text=True).strip()
        deliver_command = [*command, "deliver", input_id, "type"]
        first = subprocess.check_output(deliver_command)
        self.assertEqual(first, subprocess.check_output(deliver_command))
        self.assertEqual(json.loads(first)["receipt"]["input_id"], input_id)
        self.assertEqual(human_facts(self.a), self.before)

    def test_frozen_input_survives_later_decision_and_same_input_switch(self):
        original = freeze(self.a, LIBRARY)
        first, _ = deliver(self.a, original, "type")
        self.a.decide(self.private, "skipped")
        revised_facts = human_facts(self.a)
        updated = freeze(self.a, LIBRARY)
        self.assertNotEqual(updated, original)
        second, _ = deliver(self.a, original, "source")
        self.assertEqual(first["references"], second["references"])
        self.assertEqual({r["pmid"] for r in second["references"]}, {SHARED, A_PRIVATE, None})
        fresh, _ = deliver(self.a, updated, "source")
        self.assertEqual({r["pmid"] for r in fresh["references"]}, {SHARED, None})
        self.assertEqual(human_facts(self.a), revised_facts)


if __name__ == "__main__":
    if "--samples" in sys.argv:
        parser = argparse.ArgumentParser()
        parser.add_argument("--samples", type=Path, required=True)
        write_samples(parser.parse_args().samples)
    else:
        unittest.main()
