"""Synthetic weekly receipts, scope changes, upgrade and recovery."""
import json
import sqlite3
import subprocess
import sys
import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from .monitor import Monitor
from .store import SCHEMA, SCHEMA_VERSION, Store
from .test_citations import record
from .test_read_scope import publish_fixture
from .test_standard_review import replay_sequence
from .test_today import fixture
from .today import DAY, snapshot
from .web import Navigation
from .weekly import freeze, generate, history, monday
from .weekly_web import page


class WeeklyTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = fixture(Path(directory.name) / "synthetic.db")
        self.day = datetime.now(UTC).date()
        self.week = monday(self.day)
        self.a, self.b, self.shared = [self.store.work_id(str(900000000+i)) for i in (1, 2, 3)]
        self.reader = Store(self.store.path, read_only=True)

    def dump(self):
        with self.store.connection() as db:
            return list(db.iterdump())

    def test_union_paths_and_decisions(self):
        for key, private, decision in ((1, self.a, "included"), (2, self.b, "skipped")):
            store = self.store.for_topic(key)
            generate(store, self.week)
            papers = history(store, self.week)[1][0]["papers"]
            days = [self.week + n * DAY for n in range(7) if self.week + n * DAY <= self.day]
            daily = [snapshot(store, day) for day in days]
            union = set().union(*(d["groups"]["new"] for d in daily))
            self.assertEqual(union, {private, self.shared})
            self.assertEqual(union, {p["id"] for p in papers.values() if p["new"]})
            for work in union:
                item = papers[str(work)]
                self.assertEqual(item["decision"], daily[-1]["rows"][work][key]["decision"])
                self.assertCountEqual([(p["kind"], p["observed"]) for p in item["paths"]],
                                      [(k, t) for k, _, t in daily[-1]["paths"][work]])
            self.assertEqual(papers[str(self.shared)]["decision"], decision)
            self.assertEqual(len(papers[str(self.shared)]["paths"]), 6)

    def test_boundaries_old_publication_and_unknown(self):
        week = self.week - DAY * 14
        for stamp, expected in ((f"{week-DAY} 23:59:59", False), (f"{week} 00:00:00", True),
                                (f"{week+6*DAY} 23:59:59", True), (f"{week+7*DAY} 00:00:00", False),
                                ("unknown", False)):
            with self.store.connection(write=True) as db:
                db.execute("UPDATE run SET finished_at=?", (stamp,))
                db.execute("UPDATE work SET date='1999-01-02' WHERE id=?", (self.a,))
            generate(self.store, week)
            data = history(self.store, week)[1][-1]
            self.assertEqual({i["id"] for i in data["papers"].values() if i["new"]},
                             {self.a, self.shared} if expected else set())
            if stamp == "unknown":
                self.assertIsNone(data["papers"][str(self.a)]["observed"])

    def test_verified_later_and_standard_replay(self):
        novel = "900000001"
        for _ in range(2):
            publish_fixture(self.store, ("europepmc", "forward", record("europepmc", "MED:"+novel, pmid=novel)))
        replay_sequence(Monitor(self.store))
        generate(self.store, self.week)
        report = history(self.store, self.week)[1][-1]
        self.assertEqual([p["id"] for p in report["papers"].values()
                          for r in p["relations"] if r["kind"] == "later"], [self.a])
        self.assertEqual(sum(c["change"] for s in report["standards"] for c in s["checks"]), 2)
        html = page(self.store, Navigation.for_store(self.store), {"work": [str(self.a)]})
        for text in ("新增引用 · 1", "合并 · 2 篇", "已核实零新增", "已核实变化 2", "读取失败", "废止"):
            self.assertIn(text, html)

    def test_versions_and_scope(self):
        generate(self.store.for_topic(2), self.week)
        first = generate(self.store, self.week)
        before = self.dump()
        self.assertEqual(first, generate(self.store, self.week))
        self.assertEqual(before, self.dump())
        self.store.decide(self.shared, "pending")
        self.store.revise_triage(self.shared, 1, "priority", "A only")
        generate(self.store, self.week)
        nav = Navigation.for_store(self.reader)
        before = self.dump()
        for version, state in (("1", "收录"), ("2", "收录 → 待处理")):
            html = page(self.reader, nav, {"work": [str(self.shared)], "revision": [version]})
            self.assertIn(state, html)
            self.assertEqual("A only" in html, version == "2")
            for secret in ("课题 B", "略过", "Synthetic Journal", first[0][1]):
                self.assertNotIn(secret, html)
        self.assertEqual(before, self.dump())
        with self.assertRaises(PermissionError):
            generate(self.reader, self.week)
        with self.assertRaises(ValueError):
            page(self.reader, nav, {"work": [str(self.b)]})
        with self.store.connection(write=True) as db:
            db.execute("UPDATE citation_path SET confirmed=0 WHERE work_id=?", (self.shared,))
        self.assertFalse(history(self.reader, self.week)[1])
        with self.assertRaises(ValueError):
            page(self.reader, nav, {"revision": ["1"]})

    def test_undated_changes_and_corrected_time(self):
        replay_sequence(Monitor(self.store))
        with self.store.connection(write=True) as db:
            db.execute("UPDATE standard_check SET finished_at=NULL WHERE change_id IS NOT NULL")
            db.execute("UPDATE work SET identity='review',date='' WHERE id=?", (self.a,))
            db.execute("UPDATE run SET finished_at=NULL WHERE id=1")
        generate(self.store, self.week)
        nav = Navigation.for_store(self.store)
        html = page(self.store, nav, {"work": [str(self.a)]})
        for label in ("身份未定", "时间未知，未计入", "发表时间未知", "入题时间未知", "已核实变化 0"):
            self.assertIn(label, html)
        with self.store.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at=CURRENT_TIMESTAMP WHERE id=1")
        generate(self.store, self.week)
        old, new = history(self.store, self.week)[1]
        self.assertFalse(old["papers"][str(self.a)]["new"])
        self.assertTrue(new["papers"][str(self.a)]["new"])

    def test_transaction_and_cutoff(self):
        before = self.dump()
        with patch("inbox.weekly.freeze", side_effect=[{"partial": True}, RuntimeError]):
            with self.assertRaises(RuntimeError):
                generate(self.store, self.week)
        self.assertEqual(before, self.dump())
        with self.store.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at=?", (f"{self.week} 12:00:01",))
            noon = datetime.fromisoformat(f"{self.week}T12:00:00+00:00")
            data = freeze(db, self.store, self.store.topic(db), self.week, noon)
            self.assertNotIn(str(self.a), data["papers"])
        with self.assertRaises(ValueError):
            generate(self.store, self.week + DAY)

    def test_failure_then_backfill(self):
        week = self.week - DAY * 7
        with self.store.connection(write=True) as db:
            db.execute("""INSERT INTO run(version,kind,start,end,state) VALUES(1,'backfill',?,?,'failed')""",
                       (str(week), str(self.week)))
        generate(self.store, week)
        with self.store.connection(write=True) as db:
            db.execute("""INSERT INTO run(version,kind,start,end,state,pmids,finished_at)
                          VALUES(1,'backfill',?,?,'complete','[]',CURRENT_TIMESTAMP)""", (str(week), str(self.week)))
        generate(self.store, week)
        old, new = history(self.store, week)[1]
        self.assertIn("失败", old["coverage"][0][0])
        self.assertIn("已核实零命中", new["coverage"][0][0])
        self.assertIn("failed", new["coverage"][0][1][0])
        self.assertNotEqual(old["input_id"], new["input_id"])

    def test_migration_rollback_and_cli(self):
        with self.store.connection(write=True) as db:
            db.execute("DROP TABLE weekly_report")
            db.execute("PRAGMA user_version=33")
        old = self.dump()
        with patch("inbox.store.SCHEMA", (*SCHEMA, "INVALID SQL")):
            with self.assertRaises(sqlite3.OperationalError):
                Store(self.store.path)
        self.assertEqual(old, self.dump())
        command = [sys.executable, "-m", "inbox", "--db", str(self.store.path), "--offline",
                   "--weekly", "1", str(self.week)]
        output = subprocess.check_output(command)
        self.assertEqual(json.loads(output)["owner"][0], 1)
        self.assertEqual(subprocess.check_output(command), output)
        with self.store.connection() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
