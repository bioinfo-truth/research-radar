"""Offline A/B discovery receipts with a replayed shared paper."""
import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
from html import unescape
import re

from tests.test_monitor import RULES, record as journal_record
from .monitor import Monitor
from .store import Store
from .test_citations import record
from .test_inbox import Provider
from .test_read_scope import publish_fixture
from .today import DAY, snapshot
from .today_web import page
from .web import Navigation, page as inbox_page
from .worker import collect


def fixture(path):
    store = Store(path)
    day = datetime.now(UTC).date()
    shared = "900000003"
    for i, label in enumerate(("A", "B"), 1):
        topic = store.for_topic(i)
        topic.save(dict(name=f"课题 {label}", query=f"fixture-{label}", scope="合成样本",
                        criteria="核对阅读决定", start=str(day), end=str(day)))
        provider = Provider(2)
        provider.ids = [shared, f"90000000{i}"]
        provider.title_prefix = "Synthetic cohort study"
        for _ in range(2):
            topic.enqueue("backfill")
            collect(store, provider, store.claim())
        topic.decide(store.work_id(shared), "included" if i == 1 else "skipped")
        topic.add_seed(dict(pmid=f"91000000{i}", title="Synthetic seed", direction="forward", reason="fixture"))
        for _ in range(2):
            publish_fixture(topic, ("europepmc", "forward", record("europepmc", "MED:" + shared, pmid=shared)))
    monitor = Monitor(store)
    monitor.save_profile(name="Synthetic", rules=RULES, expected_version=0)
    monitor.save_source(id="journal", name="Synthetic Journal", kind="journal", locator="1234-5678",
                        start=str(day - DAY), expected_revision=0)
    for end in (day, day + DAY):
        result = monitor.run_source("journal", until=str(end), today=end,
                                    fetch=lambda *_: [journal_record(pmid=shared)])
        assert result["state"] == "succeeded"
    return store


class TodayTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = fixture(Path(tmp.name) / "today.db")
        self.day = datetime.now(UTC).date()
        self.a, self.b, self.shared = [self.store.work_id(str(900000000 + i)) for i in (1, 2, 3)]

    def test_groups_and_drilldown(self):
        for key, expected in [(1, {self.a, self.shared}), (2, {self.b, self.shared}),
                              (None, {self.a, self.b, self.shared})]:
            store = self.store.for_topic(key or 1)
            data = snapshot(store, self.day, combined=not key)
            groups = dict(new=expected, reviewed={self.shared}, included=set() if key == 2 else {self.shared},
                          search=expected, citation={self.shared}, journal={self.shared},
                          selection=set(), exclusive=set(), unknown=set())
            groups.update({str(self.day - DAY * n): set() if n else expected for n in range(7)})
            self.assertEqual(data["groups"], groups)
            self.assertEqual(len(data["paths"][self.shared]), 6 if key else 10)
            for group, works in groups.items():
                params = {"group": [group]}
                if not key:
                    params["combined"] = ["1"]
                html = page(store, Navigation.for_store(store), params, False)
                links = re.findall('href="([^"]+)#evidence"', html)
                self.assertEqual([int(parse_qs(urlsplit(unescape(link)).query)["work"][0])
                                  for link in links], sorted(works))

    def test_same_topic_filters_preserve_origin(self):
        origin = f"topic=1&day={self.day}&group=citation&work={self.shared}&returning=1"
        with self.store.connection() as db:
            before = list(db.iterdump())
        html = inbox_page(self.store, "all", "test", history=True, origin=origin)
        links = [parse_qs(urlsplit(unescape(href)).query) for href in re.findall(r'href="(/\?[^"]+)"', html)]
        self.assertTrue(links)
        analysis = re.search(r'href="(/analysis[^"]*)"', html)[1]
        self.assertNotIn("origin", parse_qs(urlsplit(unescape(analysis)).query))
        for params in links:
            if params.get("topic", ["1"]) == ["1"]:
                self.assertEqual(params.get("origin"), [origin], params)
            else:
                self.assertNotIn("origin", params)
        with self.store.connection() as db:
            self.assertEqual(list(db.iterdump()), before)

    def test_replay_and_unknown(self):
        with self.store.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at=? WHERE id=1", (f"{self.day-DAY} 23:59:59",))
            db.execute("UPDATE work SET date='' WHERE id=?", (self.a,))
            db.execute("UPDATE topic_work SET observation_unknown=1 WHERE topic_id=1 AND work_id=?", (self.a,))
        groups = snapshot(self.store, self.day)["groups"]
        self.assertEqual(groups["new"], set())
        self.assertEqual(groups[str(self.day-DAY)], {self.shared})
        self.assertEqual(groups["unknown"], {self.a})
        self.assertIn("发表 未知", page(self.store, Navigation.for_store(self.store), {"group": ["unknown"]}, False))

    def test_scope(self):
        reader = Store(self.store.path, read_only=True)
        with self.assertRaises(PermissionError):
            snapshot(reader, self.day, combined=True)
        nav = Navigation.for_store(reader)
        html = page(reader, nav, {"work": [str(self.shared)]}, False)
        for secret in ("900000002", "课题 B", "略过", "Synthetic Journal"):
            self.assertNotIn(secret, html)
        with self.assertRaises(ValueError):
            page(reader, nav, {"work": [str(self.b)]}, False)

    def test_status_evidence(self):
        nav = Navigation.for_store(self.store)
        html = page(self.store, nav, {}, False)
        self.assertIn("成功 · 新增 0", html)
        self.assertIn("未运行", html)
        with self.store.connection(write=True) as db:
            db.execute("INSERT OR REPLACE INTO citation_schedule VALUES(1,60,100)")
            db.execute("UPDATE run SET state='failed',error='private error' WHERE id=2")
            db.execute("UPDATE citation_run SET state='partial' WHERE id=2")
        html = page(self.store, nav, {}, True)
        for evidence in ("失败", "最近成功 #1", "逾期", "部分成功"):
            self.assertIn(evidence, html)
        self.assertNotIn("private error", html)
        with self.store.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at='invalid' WHERE id=2")
        self.assertIn("未知</b>", page(self.store, nav, {}, False))

    def test_distinct_intake_and_journal_clock(self):
        with self.store.connection(write=True) as db:
            db.execute("UPDATE monitor_run SET finished_at=? WHERE id=1", (f"{self.day-DAY} 23:58:00",))
            db.execute("UPDATE run SET finished_at=? WHERE id=3", (f"{self.day-DAY} 23:59:00",))
        report = snapshot(self.store, self.day, combined=True)
        self.assertEqual(report["first"][self.shared], f"{self.day-DAY} 23:58:00")
        self.assertEqual(report["trend"][str(self.day-DAY)], {self.shared, self.b})
        self.assertEqual(report["groups"]["new"], {self.shared, self.a})
        self.assertEqual(report["groups"]["included"], {self.shared})
        reader = snapshot(Store(self.store.path, read_only=True), self.day)
        self.assertEqual(reader["first"][self.shared][:10], str(self.day))
