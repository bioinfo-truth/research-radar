"""Isolated publisher replay and existing web/permission contract."""
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

from .monitor import Monitor
from .standards_review import FORMAL, SOURCE_ID, MissingFields, parse_directory
from .standards_web import DETAIL_PATH, OFFICIAL
from .store import Store
from . import test_standards
from .test_standards import ENTRY_LABEL, version_fixture
from .test_classification import counts_and_links

FIXTURE = Path(__file__).parent / "evidence" / "issue87-fixtures" / "directory.html"


def fixtures():
    raw = FIXTURE.read_bytes()
    decoration = raw.replace(b"<b>", b'<b style="color:blue"><span>').replace(b"</b>", b"</span></b>")
    decoration = decoration.replace(b'<span>', b'<span class="decoration">') + b'<!-- footer changed -->'
    changed = raw.replace("现行".encode(), "废止".encode())
    version = raw.replace(b"41910-2022", b"41910-2025")
    missing = raw.replace("发布单位".encode(), "其他字段".encode())
    return raw, decoration, changed, version, missing


def fail_read():
    raise TimeoutError()


def replay_sequence(monitor, *, on_receipt=None):
    raw, decoration, changed, version, missing = fixtures()
    cases = (
        ("baseline", lambda: raw), ("same", lambda: raw), ("decoration", lambda: decoration),
        ("state_change_simulated", lambda: changed), ("state_repeat_simulated", lambda: changed),
        ("version_change_simulated", lambda: version), ("version_repeat_simulated", lambda: version),
        ("read_failure_simulated", fail_read), ("missing_fields_simulated", lambda: missing),
    )
    results = []
    for label, fetch in cases:
        result = monitor.run_standard(SOURCE_ID, replay_fetch=fetch)
        results.append((label, result))
        if on_receipt:
            on_receipt(label, result)
    return results


class StandardReviewTest(unittest.TestCase):
    def test_replay_and_read_only_paths(self):
        browser = build_opener(ProxyHandler({}))
        with version_fixture() as (store, _, bases, _):
            monitor = Monitor(store)
            def get(scope, route):
                with browser.open(bases[scope] + route, timeout=5) as response:
                    return response.read().decode()

            self.assertIn("未检查", get(2, DETAIL_PATH))
            self.assertIsNone(monitor.status()["standard_sources"][0]["latest_attempt"])
            # Warm the existing owner topic navigation before proving no writes.
            for topic in (1, 2):
                get(None, f"/?topic={topic}")
            with store.connection() as db:
                before = tuple(line for line in db.iterdump() if "standard_check" not in line and "standard_change" not in line)
            def check_page(label, receipt):
                page = get(2, DETAIL_PATH)
                expected = {"baseline": "建立基线", "unchanged": "与正式记录一致",
                            "changed": "发现待复核差异", "read_failed": "读取失败",
                            "missing_fields": "缺失或无效关键字段"}
                self.assertIn(expected[receipt["state"]], page)
                self.assertIn(receipt["last_success"]["raw_sha256"], page)
                if label in ("baseline", "same", "decoration"):
                    self.assertIn("暂无待复核差异", page)

            results = replay_sequence(monitor, on_receipt=check_page)
            rows = [result for _, result in results]
            self.assertEqual([row["state"] for row in rows],
                             ["baseline", "unchanged", "unchanged", "changed", "changed", "changed",
                              "changed", "read_failed", "missing_fields"])
            self.assertNotEqual(rows[1]["raw_sha256"], rows[2]["raw_sha256"])
            self.assertEqual(rows[1]["observed"], rows[2]["observed"])
            self.assertEqual(rows[3]["change_id"], rows[4]["change_id"])
            self.assertEqual(rows[5]["change_id"], rows[6]["change_id"])
            self.assertNotEqual(rows[3]["change_id"], rows[5]["change_id"])
            self.assertEqual(rows[7]["last_success"], rows[8]["last_success"])
            self.assertEqual(rows[8]["last_success"]["id"], 7)
            self.assertEqual(rows[8]["last_match"]["id"], 3)
            status = monitor.status()["standard_sources"][0]
            self.assertEqual(status["formal"], FORMAL)
            self.assertEqual(len(status["changes"]), 2)
            self.assertEqual(status["latest_attempt"]["state"], "missing_fields")
            with store.connection() as db:
                after_checks = tuple(db.iterdump())
                self.assertEqual(tuple(line for line in after_checks if "standard_check" not in line and "standard_change" not in line), before)
            for scope in (None, 2):
                filtered = counts_and_links(get(scope, "/?topic=2"))["标准"][1]
                detail = get(scope, test_standards.StandardsTest.link(get(scope, filtered), ENTRY_LABEL))
                for label in ("正式目录核对日期", "缺失或无效关键字段", "最近成功检查", "隔离回放（测试输入）",
                              "前值 现行 → 观察值 废止", "前值 GB/T 41910-2022 → 观察值 GB/T 41910-2025",
                              "现行（中国国家标准 GB/T 41910-2022）", OFFICIAL, rows[6]["raw_sha256"],
                              rows[3]["raw_sha256"]):
                    self.assertIn(label, detail)
                self.assertEqual(test_standards.StandardsTest.link(detail, "返回原课题"), filtered)
                self.assertNotIn("<form", detail)
            self.assertEqual(get(1, DETAIL_PATH), get(2, DETAIL_PATH))
            with self.assertRaises(HTTPError) as exc:
                get(1, DETAIL_PATH + "?topic=2")
            with exc.exception as response:
                self.assertEqual(response.code, 404)
            with self.assertRaises(HTTPError) as exc:
                browser.open(bases[2] + DETAIL_PATH, data=b"test", timeout=5)
            with exc.exception as response:
                self.assertEqual(response.code, 403)
            with store.connection() as db:
                self.assertEqual(tuple(db.iterdump()), after_checks)
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            with self.assertRaises(ValueError):
                monitor.run_standard(SOURCE_ID)

    def test_parser_rejects_ambiguous_unrelated_or_missing_records(self):
        raw, decorated, _, _, missing = fixtures()
        self.assertEqual(parse_directory(raw), FORMAL)
        self.assertEqual(parse_directory(decorated), FORMAL)
        self.assertEqual(parse_directory(raw.replace(b"<table>", b"<table class>")), FORMAL)
        self.assertEqual(parse_directory(raw.replace(b"</h1>", b"</h1><span>EN</span>")), FORMAL)
        for broken in (missing, raw.replace(b"41910", b"12345"),
                       raw.replace(b"2022-10-12", b"2022-99-12"),
                       raw + b"<h1>" + "标准号：GB/T 41910-2025".encode() + b"</h1>"):
            with self.assertRaises(MissingFields):
                parse_directory(broken)

    def test_concurrent_attempts_and_initial_difference(self):
        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "replay.sqlite3")
            monitor = Monitor(store)
            raw, _, changed, _, _ = fixtures()
            started, release = Event(), Event()
            def stalled():
                started.set()
                if not release.wait(5):
                    raise TimeoutError()
                return raw
            with ThreadPoolExecutor(max_workers=1) as pool:
                prior = pool.submit(monitor.run_standard, SOURCE_ID, replay_fetch=stalled)
                try:
                    self.assertTrue(started.wait(5))
                    self.assertEqual(monitor.status()["standard_sources"][0]["latest_attempt"]["state"], "running")
                    result = monitor.run_standard(SOURCE_ID, replay_fetch=lambda: changed)
                    self.assertEqual(result["state"], "changed")
                    self.assertIsNone(result["last_match"])
                finally:
                    release.set()
                self.assertEqual(prior.result(timeout=5)["state"], "superseded")
            self.assertEqual(monitor.status()["standard_sources"][0]["last_success"]["id"], result["id"])
            recovered = monitor.run_standard(SOURCE_ID, replay_fetch=lambda: raw)
            self.assertEqual(recovered["state"], "unchanged")
            self.assertEqual(len(monitor.status()["standard_sources"][0]["changes"]), 1)


if __name__ == "__main__":
    unittest.main()
