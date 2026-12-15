"""Synthetic, offline registration → collection → screening CSV checks."""

import csv
import io
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from research.m0.collection.verify import IncompleteWindow

from .backfill_export import export_backfills
from .pubmed import BATCH_SIZE, PubMed
from .store import Store
from .worker import collect

TOPIC = dict(name="菌群移植文献练习", query="FMT", start="2025-01-01", end="2025-01-03")
A, B, C = "900111001", "900111002", "900111003"


class Fixture(PubMed):
    """Exercise real date formatting and response parsing without a network client."""

    def __init__(self):
        self.records = {
            A: ("2025/01/01", "FMT 练习甲", "2024 Dec", "https://doi.org/10.1234/TEST"),
            B: ("2025/01/02", "FMT 随访练习乙", "2025", ""),
            C: ("2025/01/03", "菌群移植随访练习丙", "2025", ""),
        }
        self.truncate = False

    def request(self, endpoint, params):
        if endpoint == "esearch.fcgi":
            term = re.fullmatch(r"\((.*)\) AND ([0-9/]+):([0-9/]+)\[crdt\]", params["term"])
            query, first, last = term.groups()
            ids = [key for key, (day, title, _, _) in self.records.items()
                   if first <= day <= last and query in title]
            return {"esearchresult": dict(count=str(len(ids)), idlist=ids, retstart="0")}, "search"
        assert endpoint == "esummary.fcgi"
        ids = params["id"].split(",")
        result = {"uids": ids[:-1] if self.truncate else ids}
        for key in ids:
            _, title, year, doi = self.records[key]
            result[key] = dict(uid=key, title=title, pubdate=year, source="虚构期刊",
                               articleids=[dict(idtype="doi", value=doi)])
        return {"result": result}, "summary"


class BackfillExportTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Store(Path(directory.name) / "synthetic.db")
        self.receipt = self.root.register_topic("exercise", TOPIC)
        self.topic = self.root.for_topic(self.receipt["topic_id"])
        self.version = self.receipt["version"]
        self.client = Fixture()

    def search(self, **changes):
        self.version = self.topic.save(dict(TOPIC, **changes), expected_version=self.version)
        batch = self.topic.enqueue("backfill", expected_version=self.version)
        job = self.topic.claim(topic_id=self.topic.topic_id)
        self.assertEqual(job["id"], batch)
        collect(self.topic, self.client, job)
        return batch

    def read(self, *ids):
        return tuple(list(csv.DictReader(io.StringIO(data.decode("utf-8"), newline="")))
                     for data in export_backfills(self.topic, ids))

    def test_overlap_versions_replay_and_single_day(self):
        first = self.search()
        self.topic.decide(self.topic.work_id(A), "skipped")
        second = self.search(query="随访")
        self.assertEqual(self.root.register_topic("exercise", TOPIC), self.receipt)
        with self.assertRaises(ValueError):
            self.topic.enqueue("backfill", expected_version=self.receipt["version"])
        papers, runs = self.read(first, second, first)
        self.assertEqual(list(papers[0]), "title authors year journal pmid doi source batch_ids".split())
        self.assertEqual(list(runs[0]), ("topic_id version batch_id source query date_basis start end "
                                         "executed_at state hit_count unique_count").split())
        self.assertEqual([r["query"] for r in runs], ["FMT", "随访"])
        self.assertEqual([int(r["version"]) for r in runs], [self.receipt["version"], self.version])
        for row in runs:
            self.assertEqual((row["state"], row["hit_count"], row["unique_count"]), ("complete", "2", "2"))
            self.assertEqual((row["date_basis"], row["start"], row["end"]), ("crdt", TOPIC["start"], TOPIC["end"]))
            self.assertTrue(row["executed_at"].endswith("Z"))
            self.assertIn("合成", row["source"])
        self.assertEqual([(r["pmid"], r["batch_ids"]) for r in papers],
                         [(A, str(first)), (B, f"{first}|{second}"), (C, str(second))])
        self.assertEqual(papers[0]["year"], "2024")
        self.assertEqual(papers[0]["doi"], "10.1234/test")
        self.assertEqual(papers[1]["doi"], "")
        self.assertTrue(all(not p["authors"] and "合成" in p["source"] for p in papers))
        replay = self.search()
        self.assertEqual(len(self.read(first, second, replay)[0]), 3)
        day = self.search(start="2025-01-02", end="2025-01-02")
        self.assertEqual([p["pmid"] for p in self.read(day)[0]], [B])
        self.assertEqual(self.read(first, second), (papers, runs))
        with self.topic.connection() as db:
            self.assertEqual(db.execute("SELECT decision FROM topic_work WHERE topic_id=? AND work_id=?",
                                        (self.topic.topic_id, self.topic.work_id(A))).fetchone()[0], "skipped")

    def test_zero_failed_retry_and_missing_evidence(self):
        zero = self.search(query="无匹配")
        batch = self.topic.enqueue("backfill", expected_version=self.topic.save(TOPIC, self.version))
        self.assertEqual(self.read(batch)[1][0]["state"], "queued")
        job = self.topic.claim(topic_id=self.topic.topic_id)
        self.client.truncate = True
        with self.assertRaises(IncompleteWindow):
            collect(self.topic, self.client, job)
        self.assertEqual(self.read(batch)[1][0]["state"], "running")
        self.topic.fail(batch, "synthetic")
        papers, runs = self.read(zero, batch)
        self.assertEqual(papers, [])
        self.assertEqual([(r["state"], r["hit_count"], r["unique_count"]) for r in runs],
                         [("complete", "0", "0"), ("failed", "", "")])
        self.client.truncate = False
        self.topic.retry(batch)
        collect(self.topic, self.client, self.topic.claim(topic_id=self.topic.topic_id))
        self.assertEqual(len(self.read(batch)[0]), 2)
        with self.topic.connection(write=True) as db:
            db.execute("DELETE FROM batch WHERE run_id=?", (batch,))
        papers, runs = self.read(batch)
        self.assertEqual(papers, [])
        self.assertEqual((runs[0]["state"], runs[0]["hit_count"]), ("incomplete", ""))

    def test_missing_second_page_or_discovery_excludes_only_affected_run(self):
        first = self.search()
        for i in range(BATCH_SIZE):
            self.client.records[str(900112000 + i)] = ("2025/01/01", f"FMT 合成 {i}", "", "")
        second = self.search()
        self.assertEqual(len(self.read(second)[0]), BATCH_SIZE + 2)
        with self.topic.connection(write=True) as db:
            db.execute("DELETE FROM batch WHERE run_id=? AND offset=?", (second, BATCH_SIZE))
        papers, runs = self.read(first, second)
        self.assertEqual([p["batch_ids"] for p in papers], [str(first), str(first)])
        self.assertEqual([r["state"] for r in runs], ["complete", "incomplete"])
        with self.topic.connection(write=True) as db:
            db.execute("DELETE FROM discovery WHERE run_id=?", (first,))
        self.assertEqual(self.read(first)[1][0]["state"], "incomplete")

    def test_owner_topic_and_batch_scope(self):
        batch = self.search()
        other = self.root.for_topic(self.root.register_topic("another", TOPIC)["topic_id"])
        foreign = other.enqueue("backfill")
        collect(other, self.client, other.claim(topic_id=other.topic_id))
        incremental = self.topic.enqueue("incremental", manual=True)
        for ids in [[], [True], [batch, foreign], [batch, 999], [incremental]]:
            with self.assertRaises(ValueError):
                export_backfills(self.topic, ids)
        with self.assertRaises(PermissionError):
            export_backfills(Store(self.root.path, read_only=True).for_topic(self.topic.topic_id), [batch])

    def test_conflicting_identifiers_and_csv(self):
        self.client.records[B] = ("2025/01/02", '=@FMT,"乙"\n第二行', "", "doi:10.1234/test")
        papers, _ = self.read(self.search())
        self.assertEqual(len(papers), 2)
        self.assertTrue(all("待核" in p["source"] and not p["doi"] for p in papers))
        self.assertEqual(papers[1]["title"], """'=@FMT,"乙"\n第二行""")
        self.assertEqual(papers[1]["year"], "")
        for query in ("=1", "+1", "-1", "@x", "\ufeff =1", "\u200b=1"):
            self.assertEqual(self.read(self.search(query=query))[1][0]["query"], "'" + query)
