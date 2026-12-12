"""Isolated publisher replay and existing web/permission contract."""
import io
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

from .monitor import Monitor
from .monitor_cli import main as monitor_cli, serve_mcp
from .standards_review import (
    BSI_FORMAL, BSI_SOURCE_ID, FORMAL, GUT_TESTING_FORMAL, GUT_TESTING_SOURCE_ID, SOURCE_ID,
    MissingFields, check, parse_bsi_directory, parse_directory,
)
from .standards_web import (
    BSI_OFFICIAL, DETAIL_PATH, GUT_TESTING_DETAIL_PATH, GUT_TESTING_NUMBER, GUT_TESTING_OFFICIAL,
    OFFICIAL, PROBIOTICS_DETAIL_PATH, PROBIOTICS_PATH,
)
from .store import Store
from . import test_standards
from .test_standards import ENTRY_LABEL, version_fixture
from .test_classification import counts_and_links

FIXTURE = Path(__file__).parent / "evidence" / "issue87-fixtures" / "directory.html"
BSI_FIXTURE = Path(__file__).parent / "evidence" / "issue97-fixtures" / "bsi-directory.html"
GUT_TESTING_FIXTURE = Path(__file__).parent / "evidence" / "issue103-fixtures" / "bsi-gut-testing-directory.html"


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


def fail_bsi_http():
    raise HTTPError(BSI_OFFICIAL, 403, "Forbidden", None, None)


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
    def test_all_sources_cli_reports_each_attempt_after_one_timeout(self):
        inputs = {SOURCE_ID: FIXTURE.read_bytes, BSI_SOURCE_ID: BSI_FIXTURE.read_bytes,
                  GUT_TESTING_SOURCE_ID: GUT_TESTING_FIXTURE.read_bytes}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "inbox.sqlite3"

            def run(expected_exit):
                output = io.StringIO()
                with (patch("sys.argv", ["monitor_cli", "--db", str(path), "standard-check", "--all"]),
                      patch("inbox.monitor.check_standard", side_effect=lambda store, source, **_: check(
                          store, source, replay_fetch=inputs[source])), redirect_stdout(output)):
                    self.assertEqual(monitor_cli(), expected_exit)
                return json.loads(output.getvalue())

            baseline = run(0)
            self.assertEqual((baseline["status"], baseline["succeeded"], baseline["failed"]),
                             ("succeeded", 3, 0))
            self.assertEqual([row["state"] for row in baseline["results"]], ["baseline"] * 3)
            inputs[BSI_SOURCE_ID] = fail_read
            changed = GUT_TESTING_FIXTURE.read_bytes().replace(b"Current", b"Withdrawn")
            inputs[GUT_TESTING_SOURCE_ID] = lambda: changed
            partial = run(1)
            repeated = run(1)
            for batch in (partial, repeated):
                self.assertEqual((batch["status"], batch["succeeded"], batch["failed"]),
                                 ("partial_failure", 2, 1))
                self.assertEqual([row["source_id"] for row in batch["results"]], list(inputs))
                self.assertEqual([row["detail_path"] for row in batch["results"]],
                                 [DETAIL_PATH, PROBIOTICS_DETAIL_PATH, GUT_TESTING_DETAIL_PATH])
                self.assertEqual([row["state"] for row in batch["results"]],
                                 ["unchanged", "read_failed", "changed"])
                receipts = [row["receipt"] for row in batch["results"]]
                self.assertEqual(receipts[1]["error"], "TimeoutError")
                self.assertEqual(receipts[1]["last_success"], baseline["results"][1]["receipt"]["last_success"])
                for receipt in receipts:
                    self.assertLessEqual(batch["started_at"], receipt["started_at"])
                    self.assertLessEqual(receipt["finished_at"], batch["finished_at"])
            delta = partial["results"][2]["receipt"]
            repeat = repeated["results"][2]["receipt"]
            self.assertIsNotNone(delta["change_id"])
            self.assertEqual(delta["change_id"], repeat["change_id"])
            self.assertNotEqual(delta["id"], repeat["id"])
            current = Monitor(Store(path)).status()["standard_sources"][2]
            self.assertEqual([row["id"] for row in current["changes"]], [delta["change_id"]])

    def test_all_sources_cli_reports_runner_errors_without_fabricating_receipts(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "inbox.sqlite3"
            output = io.StringIO()
            with (patch("sys.argv", ["monitor_cli", "--db", str(path), "standard-check", "--all"]),
                  patch.object(Monitor, "run_standard", side_effect=RuntimeError("private detail")) as check_one,
                  redirect_stdout(output)):
                self.assertEqual(monitor_cli(), 1)
            summary = json.loads(output.getvalue())
            self.assertEqual((summary["status"], summary["succeeded"], summary["failed"]), ("failed", 0, 3))
            self.assertEqual([call.args[0] for call in check_one.call_args_list],
                             [SOURCE_ID, BSI_SOURCE_ID, GUT_TESTING_SOURCE_ID])
            for result in summary["results"]:
                self.assertEqual((result["state"], result["error"], result["receipt"]),
                                 ("check_error", "RuntimeError", None))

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

    def test_bsi_parser_reads_only_the_registered_uk_product_header(self):
        raw = BSI_FIXTURE.read_bytes()
        self.assertEqual(parse_bsi_directory(raw), BSI_FORMAL)
        updated = raw.replace(b"Current", b"<span>Current, Under&nbsp;Review</span>")
        self.assertEqual(parse_bsi_directory(updated), dict(BSI_FORMAL, status="Current, Under Review"))
        updated = raw.replace(b"Quantification", b"Enumeration")
        self.assertEqual(parse_bsi_directory(updated)["name"], BSI_FORMAL["name"].replace(
            "Quantification", "Enumeration"))
        for broken in (
            raw.replace(b"BS ISO 19344:2015", b"ISO 19344:2015"),
            raw.replace(b"BS ISO 19344:2015", b"BS ISO 19344:2026"),
            raw.replace(b"<h2>", b"<p>").replace(b"</h2>", b"</p>"),
            raw.replace(b"<h3>Current", b"<h3>Unavailable"),
            raw.replace(b"<h3>Current", b"<h3>Withdrawn</h3><h3>Current"),
            raw.replace(b"<h3>Current", b"<script>let status = 'Current';</script><h3>"),
            raw.replace(b"<h3>Current", b"<h3>").replace(b"</aside>", b"<h3>Current</h3></aside>"),
            raw.replace(b"</body>", b'<div><h1 data-testid="standard-designator">ISO 19344:2015</h1></div></body>'),
            b"<html><h1>Access Denied</h1></html>",
        ):
            with self.subTest(raw=broken), self.assertRaises(MissingFields):
                parse_bsi_directory(broken)

    def test_bsi_cli_and_detail_replay_interleave_with_gb(self):
        browser = build_opener(ProxyHandler({}))
        bsi_raw = BSI_FIXTURE.read_bytes()
        gb_raw, _, gb_changed, _, _ = fixtures()
        with version_fixture() as (store, _, bases, _):
            def cli(*args, expected_exit=0):
                output = io.StringIO()
                with patch("sys.argv", ["monitor_cli", "--db", str(store.path), *args]), redirect_stdout(output):
                    self.assertEqual(monitor_cli(), expected_exit)
                return json.loads(output.getvalue())

            def run(source_id, fetch, *, expected_exit=0):
                # Keep the CLI selection and JSON output under test, while writing replay receipts.
                with patch("inbox.monitor.check_standard", side_effect=lambda db, selected, **_: check(
                        db, selected, replay_fetch=fetch)):
                    return cli("standard-check", "--source", source_id, expected_exit=expected_exit)

            def get(path, scope=2):
                with browser.open(bases[scope] + path, timeout=5) as response:
                    return response.read().decode()

            def pages(expected_latest, success=None, *, pending=None):
                detail = get(PROBIOTICS_DETAIL_PATH)
                self.assertIn(expected_latest, detail)
                self.assertIn("现行（Current，指英国版 BS ISO 19344:2015）", detail)
                self.assertIn("ISO 19344:2015（未独立核对国际版状态）", detail)
                self.assertNotIn(OFFICIAL, detail)
                if success:
                    self.assertIn(success["raw_sha256"], detail)
                    self.assertIn("隔离回放（测试输入）", detail)
                if pending:
                    self.assertEqual(detail.count("<strong>待复核 #"), 1)
                    self.assertIn(f"待复核 #{pending}", detail)
                    self.assertIn("英国版状态：前值 Current → 观察值 Withdrawn", detail)
                else:
                    self.assertIn("暂无待复核差异", detail)
                return detail

            with store.connection() as db:
                before = tuple(db.iterdump())
            page = get("/")
            self.assertEqual(test_standards.StandardsTest.link(page, "益生菌相关").split("?")[0],
                             PROBIOTICS_PATH)
            direction = get(test_standards.StandardsTest.link(page, "益生菌相关"))
            detail = get(test_standards.StandardsTest.link(direction, "BS ISO 19344:2015 乳及乳制品中的乳酸菌流式计数"))
            self.assertEqual(test_standards.StandardsTest.link(detail, "BSI 官方目录 · BS ISO 19344:2015"),
                             BSI_OFFICIAL)
            pages("未检查")
            self.assertTrue(all(row["latest_attempt"] is None for row in cli("status")["standard_sources"]))
            with store.connection() as db:
                self.assertEqual(tuple(db.iterdump()), before)

            gb = run(SOURCE_ID, lambda: gb_raw)
            pages("未检查")
            bsi = run(BSI_SOURCE_ID, lambda: bsi_raw)
            self.assertEqual((bsi["source_id"], bsi["source_url"], bsi["state"], bsi["observed"]),
                             (BSI_SOURCE_ID, BSI_OFFICIAL, "baseline", BSI_FORMAL))
            pages("建立基线", bsi)
            gb_delta = run(SOURCE_ID, lambda: gb_changed)
            same = run(BSI_SOURCE_ID, lambda: bsi_raw)
            self.assertEqual(same["state"], "unchanged")
            pages("与正式记录一致", same)
            bsi_changed = bsi_raw.replace(b"Current", b"Withdrawn")
            changed = run(BSI_SOURCE_ID, lambda: bsi_changed)
            self.assertEqual(changed["state"], "changed")
            pages("发现待复核差异", changed, pending=changed["change_id"])
            gb_repeat = run(SOURCE_ID, lambda: gb_changed)
            repeated = run(BSI_SOURCE_ID, lambda: bsi_changed)
            self.assertEqual(repeated["state"], "changed")
            self.assertEqual(repeated["change_id"], changed["change_id"])
            self.assertEqual(repeated["last_match"]["id"], same["id"])
            pages("发现待复核差异", repeated, pending=changed["change_id"])

            missing = bsi_raw.replace(b"<h3>Current", b"<h3>")
            for fetch, state, label in ((fail_bsi_http, "read_failed", "HTTP 403"),
                                        (fail_read, "read_failed", "TimeoutError"),
                                        (lambda: missing, "missing_fields", "缺失或无效关键字段")):
                failed = run(BSI_SOURCE_ID, fetch, expected_exit=1)
                self.assertEqual(failed["state"], state)
                self.assertEqual(failed["last_success"]["id"], repeated["id"])
                self.assertIsNone(failed["change_id"])
                pages(label, repeated, pending=changed["change_id"])

            status = {row["source_id"]: row for row in cli("status")["standard_sources"]}
            gb_status, bsi_status = status[SOURCE_ID], status[BSI_SOURCE_ID]
            self.assertEqual(gb_status["last_match"]["id"], gb["id"])
            self.assertEqual(gb_status["latest_attempt"]["id"], gb_repeat["id"])
            self.assertEqual([row["id"] for row in gb_status["changes"]], [gb_delta["change_id"]])
            self.assertEqual(bsi_status["last_success"]["id"], repeated["id"])
            self.assertEqual([row["id"] for row in bsi_status["changes"]], [changed["change_id"]])
            self.assertEqual(bsi_status["changes"][0]["first_check_id"], changed["id"])
            self.assertEqual(bsi_status["changes"][0]["source_url"], BSI_OFFICIAL)
            with store.connection() as db:
                after = tuple(db.iterdump())
            gb_detail = get(DETAIL_PATH)
            self.assertIn(gb_repeat["raw_sha256"], gb_detail)
            self.assertNotIn(repeated["raw_sha256"], gb_detail)
            self.assertNotIn(BSI_OFFICIAL, gb_detail)
            self.assertNotIn(gb_repeat["raw_sha256"], get(PROBIOTICS_DETAIL_PATH))
            self.assertEqual(get(PROBIOTICS_DETAIL_PATH, scope=1), get(PROBIOTICS_DETAIL_PATH))
            with store.connection() as db:
                self.assertEqual(tuple(db.iterdump()), after)
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_gut_testing_bsi_checks_keep_the_two_uk_records_separate(self):
        raw = GUT_TESTING_FIXTURE.read_bytes()
        probiotics_raw = BSI_FIXTURE.read_bytes()
        changed = raw.replace(b"<h3>Current", b"<h3>Withdrawn")
        browser = build_opener(ProxyHandler({}))
        with version_fixture() as (store, _, bases, _):
            monitor = Monitor(store)

            def run(fetch):
                return monitor.run_standard(GUT_TESTING_SOURCE_ID, replay_fetch=fetch)

            def statuses():
                return {row["source_id"]: row for row in monitor.status()["standard_sources"]}

            def get(scope, path):
                with browser.open(bases[scope] + path, timeout=5) as response:
                    return response.read().decode()

            direction = test_standards.StandardsTest.link(get(2, "/"), "肠菌检测")
            detail = test_standards.StandardsTest.link(
                get(2, direction), f"{GUT_TESTING_NUMBER} 人体样本微生物组 DNA 检测前质量控制")
            self.assertEqual(detail.split("?")[0], GUT_TESTING_DETAIL_PATH)
            before = get(2, detail)
            self.assertIn("未检查", before)
            self.assertEqual(test_standards.StandardsTest.link(before, f"BSI 官方目录 · {GUT_TESTING_NUMBER}"),
                             GUT_TESTING_OFFICIAL)

            gb = monitor.run_standard(SOURCE_ID, replay_fetch=FIXTURE.read_bytes)
            probiotics = monitor.run_standard(BSI_SOURCE_ID, replay_fetch=lambda: probiotics_raw)
            # Test the CLI source selection and dispatch; only substitute the isolated input.
            output = io.StringIO()
            args = ["monitor_cli", "--db", str(store.path), "standard-check", "--source", GUT_TESTING_SOURCE_ID]
            with (patch("sys.argv", args), redirect_stdout(output),
                  patch("inbox.monitor.check_standard", side_effect=lambda db, selected, **_: check(
                      db, selected, replay_fetch=lambda: raw))):
                self.assertEqual(monitor_cli(), 0)
            baseline = json.loads(output.getvalue())
            self.assertEqual((baseline["source_id"], baseline["source_url"], baseline["state"],
                              baseline["observed"]), (GUT_TESTING_SOURCE_ID, GUT_TESTING_OFFICIAL,
                                                      "baseline", GUT_TESTING_FORMAL))
            same = run(lambda: raw)
            self.assertEqual(same["state"], "unchanged")
            self.assertEqual(statuses()[GUT_TESTING_SOURCE_ID]["changes"], [])

            delta = run(lambda: changed)
            repeat = run(lambda: changed)
            self.assertEqual([delta["state"], repeat["state"]], ["changed", "changed"])
            self.assertEqual(delta["change_id"], repeat["change_id"])
            failed = run(fail_read)
            self.assertEqual(failed["state"], "read_failed")
            self.assertEqual(failed["last_success"]["id"], repeat["id"])
            self.assertIn("TimeoutError", get(2, detail))

            for wrong_product in (
                probiotics_raw,
                raw.replace(b"PD CEN/TS 17626:2021", b"CEN/TS 17626:2021"),
                raw.replace(b"PD CEN/TS 17626:2021", b"PD CEN/TS 17626:2026"),
            ):
                wrong = run(lambda: wrong_product)
                self.assertEqual(wrong["state"], "missing_fields")
                self.assertIsNone(wrong["observed"])
                self.assertIsNone(wrong["change_id"])
            reverse = monitor.run_standard(BSI_SOURCE_ID, replay_fetch=lambda: raw)
            self.assertEqual(reverse["state"], "missing_fields")
            self.assertEqual(reverse["last_success"]["id"], probiotics["id"])

            status = statuses()
            gut = status[GUT_TESTING_SOURCE_ID]
            self.assertEqual(gut["last_match"]["id"], same["id"])
            self.assertEqual(gut["last_success"]["id"], repeat["id"])
            self.assertEqual([row["first_check_id"] for row in gut["changes"]], [delta["id"]])
            self.assertEqual(status[SOURCE_ID]["latest_attempt"]["id"], gb["id"])
            self.assertEqual(status[BSI_SOURCE_ID]["changes"], [])
            frames = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                 "params": {"name": "monitor_status", "arguments": {}}},
            ]
            requests = io.StringIO("\n".join(map(json.dumps, frames)))
            replies = io.StringIO()
            serve_mcp(monitor, reader=requests, writer=replies)
            result = json.loads(replies.getvalue().splitlines()[1])["result"]
            self.assertFalse(result["isError"])
            self.assertEqual(json.loads(result["content"][0]["text"])["standard_sources"], list(status.values()))

            page = get(2, detail)
            panel = '<section class="panel standard-review">'
            self.assertEqual(page.split(panel)[0], before.split(panel)[0])
            self.assertIn("文件类别</dt><dd>技术规范", page)
            self.assertIn(f"现行（Current，指 BSI 目录中的 {GUT_TESTING_NUMBER}）", page)
            self.assertIn("微生物组 DNA 检测前的质量控制", page)
            self.assertIn("缺失或无效关键字段", page)
            self.assertIn(repeat["raw_sha256"], page)
            self.assertIn("英国版状态：前值 Current → 观察值 Withdrawn", page)
            self.assertIn("隔离回放（测试输入）", page)
            self.assertEqual(page.count("<strong>待复核 #"), 1)
            self.assertEqual(test_standards.StandardsTest.link(page, "返回收件箱"), "/")
            scoped = get(2, detail + "?topic=2&type=standard")
            self.assertEqual(test_standards.StandardsTest.link(scoped, "返回原课题"),
                             "/?filter=all&topic=2&type=standard")
            self.assertIn(repeat["raw_sha256"], scoped)
            self.assertEqual(get(1, GUT_TESTING_DETAIL_PATH), get(2, GUT_TESTING_DETAIL_PATH))
            self.assertNotIn(repeat["raw_sha256"], get(2, PROBIOTICS_DETAIL_PATH))
            self.assertNotIn(repeat["raw_sha256"], get(2, DETAIL_PATH))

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
                    with self.assertRaisesRegex(ValueError, "separate databases"):
                        monitor.run_standard(BSI_SOURCE_ID)
                    bsi = monitor.run_standard(BSI_SOURCE_ID, replay_fetch=BSI_FIXTURE.read_bytes)
                    self.assertEqual(bsi["state"], "baseline")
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
            self.assertEqual(monitor.status()["standard_sources"][1]["latest_attempt"]["id"], bsi["id"])


if __name__ == "__main__":
    unittest.main()
