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

from .analysis import canonical, digest
from .monitor import Monitor
from .monitor_windows import _coverage, _hits
from .store import SCHEMA, SCHEMA_VERSION, Store
from .test_citations import record
from .test_read_scope import publish_fixture
from .test_standard_review import SOURCE_ID, replay_sequence
from .test_today import fixture, journal_record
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

    def test_journal_zero_needs_verified_completion(self):
        self.check_journal_week(False)

    def test_journal_hit_needs_verified_completion(self):
        self.check_journal_week(True)

    def check_journal_week(self, hit):
        week = self.week - 7 * DAY
        last = self.week - DAY
        monitor = Monitor(self.store)
        monitor.save_source(id="extra", name="Extra Journal", kind="journal", locator="2345-6789",
                            start=str(week), expected_revision=0)
        for n in range(1, 8):
            end = week + n * DAY
            items = [journal_record(pmid="900000003")] if n == 7 and hit else []
            run = monitor.run_source("extra", until=str(end), today=end, fetch=lambda *_: items)
            self.assertEqual(run["state"], "succeeded")
        with self.store.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at=?", (f"{week} 02:00:00",))
            db.execute("""UPDATE monitor_run SET started_at=start||' 00:01:00',
                          finished_at=start||' 01:00:00' WHERE source_id='extra'""")
            rid = db.execute("SELECT max(id) FROM monitor_run WHERE source_id='extra'").fetchone()[0]
            now = datetime.fromisoformat(f"{self.week}T12:00:00+00:00")
            for stamp in (None, "unknown", str(last), f"{self.week} 12:00:01"):
                db.execute("UPDATE monitor_run SET finished_at=? WHERE id=?", (stamp, rid))
                report = freeze(db, self.store, self.store.topic(db), week, now)
                title, lines = next(c for c in report["coverage"] if "Extra Journal" in c[0])
                self.assertIn("部分成功或漏窗", title)
                self.assertIn(f"漏窗 [{last}, {self.week})", lines)
                self.assertEqual(sum("未核实" in line for line in lines), int(stamp != f"{self.week} 12:00:01"))
                self.assertFalse(any(p.get("source") == "Extra Journal"
                                     for p in report["papers"][str(self.shared)]["paths"]))
                # M9 without a snapshot cutoff retains its original window semantics.
                self.assertTrue(next(s["complete"] for s in _coverage(db, str(last)) if s["id"] == "extra"))
                self.assertEqual(sum(r["run_id"] == rid for r in _hits(db, str(last))), int(hit))
            db.execute("UPDATE monitor_run SET finished_at=NULL WHERE id=?", (rid,))
        params = {"week": [str(week)], "work": [str(self.shared)]}
        nav = Navigation.for_store(self.store)
        original = generate(self.store, week)
        self.assertEqual(generate(self.store, week), original)
        old = history(self.store, week)[1][0]
        self.assertIn("完成时间未核实", page(self.store, nav, params))
        with self.store.connection(write=True) as db:
            db.execute("UPDATE monitor_run SET finished_at=? WHERE id=?", (f"{last} 01:00:00", rid))
        corrected = generate(self.store, week)
        self.assertEqual(generate(self.store, week), corrected)
        self.assertEqual(corrected[1], original[1])
        before, after = history(self.store, week)[1]
        self.assertEqual(before, old)
        self.assertIn("完成时间未核实", page(self.store, nav, dict(params, revision=["1"])))
        html = page(self.store, nav, params)
        self.assertIn("Extra Journal · M9 v1 · " + ("覆盖完整" if hit else "已核实零命中"), html)
        self.assertEqual(html.count("Extra Journal v1 · 窗口"), int(hit))
        self.assertNotIn("Extra Journal", page(self.reader, Navigation.for_store(self.reader), params))

    def test_running_standard_belongs_only_to_started_week_after_cutoff(self):
        past = self.week - 14 * DAY
        original = generate(self.store, past)

        def interrupt():
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            Monitor(self.store).run_standard(SOURCE_ID, replay_fetch=interrupt)
        self.assertEqual(generate(self.store, past), original)
        generate(self.store, self.week)
        for scope in (self.store, self.reader):
            nav = Navigation.for_store(scope)
            self.assertNotIn("最近尝试 运行中", page(scope, nav, {"week": [str(past)]}))
            self.assertIn("最近尝试 运行中", page(scope, nav, {"week": [str(self.week)]}))
        noon = datetime.fromisoformat(f"{self.day}T12:00:00+00:00")
        with self.store.connection(write=True) as db:
            db.execute("UPDATE standard_check SET started_at=?", (f"{self.day} 12:00:01",))
            report = freeze(db, self.store, self.store.topic(db), self.week, noon)
            self.assertFalse(any(s["checks"] for s in report["standards"]))

    def test_missing_or_malformed_search_finish_keeps_unverified_receipts(self):
        for finish in (None, "unknown"):
            with self.store.connection(write=True) as db:
                db.execute("UPDATE run SET finished_at=? WHERE id IN (1,2)", (finish,))
            generate(self.store, self.week)
            for scope in (self.store, self.reader):
                with self.subTest(reader=scope.read_only, finish=finish):
                    report = history(scope, self.week)[1][-1]
                    self.assertFalse(report["papers"][str(self.a)]["new"])
                    title, attempts = report["coverage"][0]
                    self.assertNotIn("未运行", title)
                    self.assertEqual(sum("时间未知 · 未核实" in line for line in attempts), 2)
                    self.assertTrue(any("漏窗" in line for line in attempts))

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

    def test_confirmed_alias_retains_snapshot_but_not_revoked_access(self):
        for pmid in (None, "900000001"):
            hit = record("openalex", "W601", doi="10.1000/merge", pmid=pmid)
            publish_fixture(self.store, ("openalex", "forward", hit))
            generate(self.store, self.week)
        for scope in (self.store, self.reader):
            old, new = history(scope, self.week)[1]
            self.assertEqual([sum(p["new"] for p in v["papers"].values()) for v in (old, new)], [3, 2])
            alias, = old["aliases"]
            self.assertEqual(old["aliases"][alias], str(self.a))
            nav = Navigation.for_store(scope)
            self.assertIn(f"#{alias} 已归并至 #{self.a}", page(scope, nav, {}))
            self.assertIn("当前归并依据", page(scope, nav, {"revision": ["1"], "work": [alias]}))
        with self.store.connection(write=True) as db:
            db.execute("UPDATE citation_path SET confirmed=0 WHERE run_id=5")
        self.assertFalse(history(self.reader, self.week)[1])

    def test_backward_only_summary_requires_current_access(self):
        with self.store.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at=?", (f"{self.week - DAY} 11:59:59",))
        hit = record("europepmc", "MED:900000001", pmid="900000001")
        run = publish_fixture(self.store, ("europepmc", "backward", hit))
        generate(self.store, self.week)
        old, = history(self.reader, self.week)[1]
        self.assertNotIn(str(self.a), old["papers"])
        self.assertIn("有新增关系", str(old["coverage"]))
        with self.store.connection(write=True) as db:
            db.execute("UPDATE work SET reader_merge_review=1 WHERE id=?", (self.a,))
        self.assertFalse(history(self.reader, self.week)[1])
        with self.assertRaises(ValueError):
            page(self.reader, Navigation.for_store(self.reader), {"revision": ["1"]})
        generate(self.store, self.week)
        latest, = history(self.reader, self.week)[1]
        label, = [title for title, _ in latest["coverage"] if title.startswith(f"引文 #{run} ·")]
        self.assertIn("证据不足", label)

    def test_queue_scoped_to_attempt_week(self):
        past = self.week - 14 * DAY
        first = generate(self.store, past)
        self.store.enqueue_citation()
        self.assertEqual(generate(self.store, past), first)
        generate(self.store, self.week)
        for scope in (self.store, self.reader):
            self.assertEqual(len(history(scope, past)[1]), 1)
            self.assertIn("排队中", str(history(scope, self.week)[1][0]["coverage"]))

    def test_cutoff_limits_paths_and_window_receipts_independently_of_week(self):
        noon = datetime.fromisoformat(f"{self.day}T12:00:00+00:00")
        past = self.week - 7 * DAY
        future = f"{self.day} 12:00:01"
        with self.store.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at=? WHERE id=1", (f"{past} 12:00:00",))
            db.execute("UPDATE run SET finished_at=? WHERE id=2", (future,))
            db.execute("UPDATE monitor_run SET finished_at=?", (future,))
            db.execute("UPDATE citation_task SET finished_at=?", (future,))
            db.execute("UPDATE citation_run SET finished_at=?", (future,))
            for scope in (self.store, self.reader):
                topic = scope.topic(db)
                report = freeze(db, scope, topic, past, noon)
                self.assertTrue(report["papers"][str(self.shared)]["new"])
                self.assertNotIn(future, str(report))
                current = freeze(db, scope, topic, self.week, noon)
                self.assertNotIn(future, str(current))
                self.assertNotIn("#2 · v1", str(current["coverage"][0]))
                db.execute("UPDATE run SET finished_at=? WHERE id=2", (f"{self.day} 11:59:59",))
                amended = freeze(db, scope, topic, past, noon)
                self.assertEqual(len(amended["papers"][str(self.a)]["paths"]), 2)
                db.execute("UPDATE run SET finished_at=? WHERE id=2", (future,))

    def test_legacy_reader_report_hides_unverifiable_summary(self):
        generate(self.store, self.week)
        with self.store.connection(write=True) as db:
            data = json.loads(db.execute("SELECT payload FROM weekly_report WHERE reader=1").fetchone()[0])
            data["format"] = 1
            del data["summary_paths"]
            db.execute("UPDATE weekly_report SET payload=?,input_id=? WHERE reader=1",
                       (canonical(data), digest(data)))
        html = page(self.reader, Navigation.for_store(self.reader), {})
        self.assertIn("旧版缺少授权依据", html)
        self.assertNotIn("已核实零新增", html)
        self.assertIn("首次入题 · 2", html)
