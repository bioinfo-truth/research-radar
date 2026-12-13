"""Acceptance scenarios for bounded subscription checks and the local inbox."""

import json
import re
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen
from unittest.mock import patch

from inbox.__main__ import Handler, InboxServer
from inbox.demo import DEMO
from inbox.maintenance import copy_database, reconcile
from inbox.monitor import Monitor
from inbox.monitor_sources import journal_window
from inbox.store import Store
from inbox.test_classification import offline_inbox

START = "2026-05-01"
NEXT = "2026-05-02"
AFTER = "2026-05-03"
TODAY = date.fromisoformat("2026-05-05")
DOI = "10.5555/radar32"
PMID = "900000032"
RULES = [{"all": ["microbiota", "donor"], "reason": "Donor evidence"}]


def record(external_id=DOI, **changes):
    return dict({"kind": "paper", "external_id": external_id, "doi": DOI, "pmid": "",
                 "title": "Microbiota donor outcomes", "summary": "", "url": "https://doi.org/" + DOI,
                 "date": START, "journal": "Synthetic journal", "stage": "online",
                 "online_date": START, "print_date": "", "volume": "", "issue": ""}, **changes)


def crossref(number, *, stamp="2026-05-01T11:00:00Z", **metadata):
    return {"DOI": f"10.5555/radar32-{number}", "title": ["Microbiota donor outcomes"],
            "indexed": {"date-time": stamp}, **metadata}


@contextmanager
def serve(server):
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    with server:
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


class MonitorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "monitor.sqlite3")
        self.monitor = Monitor(self.store)
        self.monitor.save_profile(name="Cross topic", rules=RULES, expected_version=0)
        self.register("journal", "journal", "1234-5678")

    def register(self, id, kind, locator, **changes):
        return self.monitor.save_source(**(dict(
            id=id, kind=kind, name=id, locator=locator, start=START, expected_revision=0) | changes))

    def run_journal(self, *rows, until=str(TODAY)):
        return self.monitor.run_source("journal", today=TODAY, until=until, fetch=lambda *_: list(rows))

    def check_window_source(self, source, end, *records):
        return self.monitor.run_source(source, today=TODAY, until=end, fetch=lambda *_: records)

    def populate_journal_window_fixture(self):
        self.register("second", "journal", "1111-2222", name="Second journal")
        self.store.save(dict(DEMO, name="Topic A"), expected_version=0)
        self.store.for_topic(2).save(dict(DEMO, name="Topic B"), expected_version=0)
        reeval_doi = DOI + "-reeval"
        reeval = record(reeval_doi, doi=reeval_doi, url="https://doi.org/" + reeval_doi, title="Orbital subject")
        repeat = record(pmid=PMID)
        self.run_journal(repeat, reeval, until=NEXT)
        self.check_window_source("second", NEXT)
        self.action("select", 1)
        self.action("select", 2)
        self.action("retain")
        repeat_work = self.monitor.recommendations()[0][0]["work_id"]
        self.store.decide(repeat_work, "included")
        self.store.for_topic(2).decide(repeat_work, "skipped")
        self.monitor.save_profile(name="V2", rules=[*RULES, {"all": ["orbital"], "reason": "New interest"}],
                                  expected_version=1, exclusions=[{"all": ["excluded"], "reason": "Out of scope"}])
        rec = next(rec for rec in self.monitor.recommendations()[0] if rec["work_id"] != repeat_work)
        self.assertEqual(rec["first_match_origin"], "profile")
        reeval_work = rec["work_id"]
        cross_doi = DOI + "-cross"
        cross = record(cross_doi, doi=cross_doi, url="https://doi.org/" + cross_doi,
                       title="Cross-listed microbiota donor paper", online_date="2019-03")
        other_hit = dict(cross, title="Second journal microbiota donor paper", print_date="2019-04")
        second = self.check_window_source("second", AFTER, other_hit, repeat)
        journal = self.run_journal(cross, repeat, reeval,
                                   record("excluded", doi=DOI + "-excluded", title="Excluded microbiota donor paper"),
                                   until=AFTER)
        self.assertEqual((journal["matched"], journal["excluded"], second["matched"]), (3, 1, 2))
        cross_work = next(rec["work_id"] for rec in self.monitor.recommendations()[0]
                          if rec["first"]["payload"]["doi"] == cross_doi)
        return cross, cross_work, repeat_work, reeval_work

    def test_journal_window_counts_links_replay_and_reading_decisions(self):
        cross, cross_work, repeat_work, reeval_work = self.populate_journal_window_fixture()
        cross_doi = cross["doi"]
        with offline_inbox(self.store.path) as base:
            def read(path):
                with urlopen(base + path) as response:
                    return response.read().decode()

            recommendations = read("/recommendations")
            entry = re.search(r'<a href="([^"]+)">期刊窗口回执</a>', recommendations)[1]
            monitor_page = read(entry)
            url = re.search(rf'<a href="([^"]+)">{NEXT} UTC</a>', monitor_page)[1]
            page = read(url)
            self.assertIn("成功 · 唯一命中文献 3 篇", page)
            self.assertIn("各刊回执与历史覆盖", page)
            groups = {}
            for key, label in (("first", "首次命中"), ("repeat", "此前已命中"), ("unknown", "历史不足")):
                link, number = re.search(rf'<a href="(#{key})">{label} <span>(\d+)</span></a>', page).groups()
                linked = read(url + link)
                group = re.search(rf'<section class="panel" id="{key}">(.*?)</section>', linked, re.S)[1]
                ids = re.findall(r'id="window-work-(\d+)"', group)
                self.assertEqual(len(ids), int(number))
                groups[key] = {int(value) for value in ids}
            self.assertEqual(groups, {"first": {cross_work, reeval_work}, "repeat": {repeat_work}, "unknown": set()})
            self.assertTrue(groups["first"].isdisjoint(groups["repeat"]))
            self.assertEqual(sum(map(len, groups.values())), 3)
            for label in (f"DOI {cross_doi}", f"PMID {PMID}", "Cross-listed microbiota donor paper",
                          "Second journal microbiota donor paper", "在线发表 2019-03", "卷期出版 2019-04",
                          "推荐已保留", "推荐操作历史"):
                self.assertIn(label, page)
            self.assertIn(f'<a href="https://doi.org/{cross_doi}">Cross-listed microbiota donor paper</a>', page)
            self.assertNotIn("Excluded microbiota donor paper", page)
            for label in ("Topic A · 收录", "Topic B · 略过"):
                link = unescape(re.search(rf'<a href="([^"]+)">{label}</a>', page)[1])
                self.assertIn(f'id="work-{repeat_work}"', read(link))
            self.assertEqual(self.monitor.run_source("journal", until=AFTER, today=TODAY,
                                                     fetch=self.fail)["state"], "up_to_date")
            self.assertEqual(self.monitor.run_source("second", until=AFTER, today=TODAY,
                                                     fetch=self.fail)["state"], "up_to_date")
            self.assertEqual(read(url), page)
            self.monitor.save_source(id="second", kind="journal", name="Renamed journal",
                                     locator="1111-2222", start=START, expected_revision=1)
            self.check_window_source("second", str(TODAY), dict(cross, title="New microbiota donor title"))
            self.assertEqual(read(url), page)

    def test_journal_window_coverage_failure_zero_and_missing_history(self):
        self.register("second", "journal", "1111-2222")

        def unavailable(*_):
            raise OSError("synthetic transport failure")

        failed = self.monitor.run_source("second", today=TODAY, until=NEXT, fetch=unavailable)
        self.assertEqual((failed["state"], failed["matched"], failed["watermark"]), ("failed", None, None))
        with offline_inbox(self.store.path) as base:
            def read(day):
                with urlopen(base + f"/monitoring/journal-window?day={day}") as response:
                    return response.read().decode()

            failure = read(START)
            self.assertIn("本窗暂无成功回执", failure)
            self.assertIn("second · 读取或提交失败", failure)
            self.assertNotIn("成功 · 零命中", failure)
            self.assertNotIn("窗口命中分组", failure)
            recoverable = self.run_journal(record(), until=NEXT)
            partial = read(START)
            self.assertIn("窗口数据不全 · 已核实唯一命中文献 1 篇", partial)
            self.assertIn("second · 读取或提交失败", partial)
            self.assertEqual(self.check_window_source("second", NEXT)["matched"], 0)
            mixed = read(START)
            self.assertIn("second · 成功 · 零命中", mixed)
            self.assertIn("成功 · 唯一命中文献 1 篇", mixed)
            # Another older success still proves a repeat even after one archive loses rows.
            self.check_window_source("second", AFTER, record())
            self.run_journal(until=AFTER)
            next_doi = DOI + "-history"
            self.check_window_source("second", str(TODAY), record(next_doi, doi=next_doi), record())
            self.run_journal()
            self.assertIn('href="#first">首次命中 <span>1</span>', read(AFTER))
            with self.store.connection(write=True) as db:
                db.execute("DELETE FROM monitor_run_item WHERE run_id=?", (recoverable["id"],))
            gap = read(AFTER)
            self.assertIn(f"缺少完整回执 [{START}, {NEXT})", gap)
            self.assertIn('href="#first">首次命中 <span>0</span>', gap)
            self.assertIn('href="#repeat">此前已命中 <span>1</span>', gap)
            self.assertIn('href="#unknown">历史不足 <span>1</span>', gap)
            unknown = re.search(r'<section class="panel" id="unknown">(.*?)</section>', gap, re.S)[1]
            self.assertIn(f"DOI {next_doi}", unknown)
            self.assertNotIn(f"DOI {DOI} ·", unknown)
            self.assertIn("成功回执存档不全", read(START))

    def test_journal_window_all_sources_zero_and_late_earlier_match(self):
        self.register("second", "journal", "1111-2222")
        self.run_journal(until=NEXT)
        self.run_journal(record(), until=AFTER)
        self.check_window_source("second", NEXT, record())
        self.check_window_source("second", AFTER)
        self.run_journal()
        self.check_window_source("second", str(TODAY))
        with offline_inbox(self.store.path) as base:
            with urlopen(base + f"/monitoring/journal-window?day={NEXT}") as response:
                page = response.read().decode()
            self.assertIn('href="#repeat">此前已命中 <span>1</span>', page)
            self.assertIn(f"最早可证命中窗口 {START} UTC", page)
            with urlopen(base + f"/monitoring/journal-window?day={AFTER}") as response:
                zero = response.read().decode()
            self.assertIn(f"[{AFTER}, 2026-05-04) UTC · 成功 · 零命中", zero)
            self.assertEqual(re.findall(r'<span>(\d+)</span>', zero), ["0", "0", "0"])

    def test_journal_window_conflicting_receipt_keeps_its_own_identity(self):
        repeat = record(pmid=PMID)
        self.run_journal(repeat, until=NEXT)
        self.action("retain")
        self.register("second", "journal", "1111-2222", start=NEXT)
        self.run_journal(dict(repeat, pmid="900000099", title="Conflicting microbiota donor identity"), until=AFTER)
        self.check_window_source("second", AFTER, repeat)
        with offline_inbox(self.store.path) as base:
            with urlopen(base + f"/monitoring/journal-window?day={NEXT}") as response:
                page = response.read().decode()
            self.assertIn("窗口数据不全 · 已核实唯一命中文献 1 篇", page)
            self.assertIn('href="#repeat">此前已命中 <span>1</span>', page)
            repeat_group = re.search(r'<section class="panel" id="repeat">(.*?)</section>', page, re.S)[1]
            self.assertIn("推荐已保留", repeat_group)
            self.assertNotIn("900000099", repeat_group)
            unresolved = re.search(r'<section class="panel"><h2>书目标识待核(.*?)</section>', page, re.S)[1]
            self.assertIn("PMID 900000099", unresolved)
            self.assertNotIn("推荐已保留", unresolved)

    def action(self, action, topic=None, expected=None):
        rec = self.monitor.recommendations()[0][0]
        event = rec["events"][-1]["id"] if rec["events"] else 0
        self.monitor.act(rec["id"], action, expected_event=event if expected is None else expected,
                         expected_profile=rec["profile_version"], expected_assessment=rec["assessment_token"],
                         topic_id=topic)

    def check_journals(self, reply):
        class CrossrefHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                params = parse_qs(urlsplit(self.path).query)
                issn = self.path.split("/")[2]
                start = params["filter"][0].split("from-index-date:")[1][:10]
                body, failure = reply(issn, start)
                self.send_response(200)
                if failure == "chunked":
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    self.wfile.write(b"20\r\n{}")
                else:
                    self.send_header("Content-Length", str(len(body) + (10 if failure else 0)))
                    self.end_headers()
                    self.wfile.write(body)

            def log_message(self, *_):
                pass

        with serve(ThreadingHTTPServer(("127.0.0.1", 0), CrossrefHandler)) as base:
            # Use the workflow's CLI entry point with a loopback HTTP source in place of Crossref.
            process = subprocess.run([sys.executable, "-c", """
import runpy, sys
from urllib.parse import urlsplit
from urllib.request import urlopen
from inbox import monitor_sources
base = sys.argv.pop(1)
monitor_sources.urlopen = lambda request, **kwargs: urlopen(base + urlsplit(request.full_url).path
    + '?' + urlsplit(request.full_url).query, **kwargs)
runpy.run_module('inbox.monitor_cli', run_name='__main__')
""", base, "--db", str(self.store.path), "check", "--kind", "journal"],
                text=True, capture_output=True, timeout=15)
        self.assertEqual(process.stderr, "")
        return process.returncode, {row["source_id"]: row for row in json.loads(process.stdout)}

    @staticmethod
    def crossref_body(*items):
        return json.dumps({"status": "ok", "message": {"total-results": len(items), "items": items}}).encode()

    def test_http_read_failures_are_terminal_and_batch_retry_preserves_window(self):
        self.register("b-length", "journal", "0000-1111")
        self.register("c-chunked", "journal", "0000-2222")
        self.register("z-next", "journal", "0000-3333")
        attempts = []

        def reply(issn, start):
            attempts.append((issn, start))
            failure = {"0000-1111": "length", "0000-2222": "chunked"}.get(issn)
            return self.crossref_body(), failure

        code, rows = self.check_journals(reply)
        self.assertEqual(code, 1)
        for source in ("b-length", "c-chunked"):
            row = rows[source]
            self.assertEqual((row["state"], row["start"], row["end"], row["watermark"]),
                             ("failed", START, NEXT, None))
            self.assertIsNotNone(row["finished_at"])
            self.assertIn("transport", row["error"])
        self.assertEqual(attempts[-1], ("0000-3333", START))
        self.assertEqual((rows["z-next"]["state"], rows["z-next"]["watermark"]), ("succeeded", NEXT))
        code, retried = self.check_journals(lambda *_: (self.crossref_body(), None))
        self.assertEqual(code, 0)
        for source in ("b-length", "c-chunked"):
            self.assertEqual((retried[source]["state"], retried[source]["start"], retried[source]["watermark"]),
                             ("succeeded", START, NEXT))
        self.assertEqual(retried["z-next"]["start"], NEXT)

    def test_cli_requires_committed_success_for_the_exact_superseded_window(self):
        self.register("other", "journal", "0000-3333")
        self.run_journal(record(), record())  # A failed same-window receipt.

        def stale(issn, start):
            if issn == "1234-5678":
                self.monitor.save_profile(name="Revision 2", rules=RULES, expected_version=1)
            return self.crossref_body(), None

        code, rows = self.check_journals(stale)
        row = rows["journal"]
        self.assertEqual((code, row["state"], row["watermark"], row["committed_run_id"]),
                         (1, "superseded", None, None))
        self.assertEqual(rows["other"]["state"], "succeeded")

        def winner(issn, start):
            if issn == "1234-5678":
                self.monitor.save_source(id="journal", kind="journal", name="Renamed",
                                         locator="1234-5678", start=START, expected_revision=1)
                committed = self.run_journal(record())
                self.assertEqual((committed["state"], committed["start"], committed["end"]),
                                 ("succeeded", START, NEXT))
            return self.crossref_body(), None

        code, rows = self.check_journals(winner)
        row = rows["journal"]
        self.assertEqual((code, row["state"], row["watermark"], row["start"]), (0, "superseded", NEXT, START))
        runs = next(source["runs"] for source in self.monitor.status()["sources"] if source["id"] == "journal")
        self.assertEqual(row["committed_run_id"], runs[0]["id"])
        self.assertEqual(runs[0]["state"], "succeeded")
        self.assertEqual(self.run_journal(until=NEXT)["state"], "up_to_date")
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM monitor_run_item").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM discovery_recommendation").fetchone()[0], 1)

    def test_concurrent_stale_profile_source_and_duplicate_runs(self):
        def competing(update):
            waiting, finish = Event(), Event()

            def fetch(*_):
                waiting.set()
                self.assertTrue(finish.wait(8))
                return [record()]

            with ThreadPoolExecutor() as pool:
                pending = pool.submit(self.monitor.run_source, "journal", today=TODAY, fetch=fetch)
                try:
                    self.assertTrue(waiting.wait(8))
                    update()
                finally:
                    finish.set()
                self.assertEqual(pending.result(timeout=8)["state"], "superseded")

        competing(lambda: self.monitor.save_profile(name="Revision 2", rules=RULES, expected_version=1))
        competing(lambda: self.monitor.save_source(id="journal", kind="journal", name="Journal renamed",
                                                     locator="12345678", start=START, expected_revision=1))
        competing(lambda: self.assertEqual(self.run_journal(record())["state"], "succeeded"))
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT watermark FROM monitor_source").fetchone()[0], NEXT)
            self.assertEqual(db.execute("SELECT count(*) FROM monitor_run_item").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM discovery_recommendation").fetchone()[0], 1)
        self.assertEqual(self.run_journal(until=NEXT)["state"], "up_to_date")

    def test_failed_publish_rolls_back_and_retry_never_skips_day(self):
        with self.store.connection(write=True) as db:
            db.execute("""CREATE TRIGGER fail_run BEFORE INSERT ON monitor_run_item
                          BEGIN SELECT raise(ABORT,'synthetic fault'); END""")
        failed = self.run_journal(record())
        self.assertEqual((failed["state"], failed["start"], failed["end"]), ("failed", START, NEXT))
        self.assertEqual(self.store.catalog(), [])
        self.assertIsNone(self.monitor.status()["sources"][0]["watermark"])
        with self.store.connection(write=True) as db:
            db.execute("DROP TRIGGER fail_run")
        duplicate = self.run_journal(record(), record())
        self.assertEqual(duplicate["state"], "failed")
        rec = self.run_journal(record())
        self.assertEqual((rec["state"], rec["start"], rec["end"], rec["checked"]), ("succeeded", START, NEXT, 1))
        rec = self.run_journal()
        self.assertEqual((rec["state"], rec["start"], rec["end"], rec["matched"]), ("succeeded", NEXT, AFTER, 0))

    def test_process_exit_before_publish_can_resume_same_window(self):
        run = subprocess.run([sys.executable, "-c", """
import os, sys
from datetime import UTC, date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from inbox.maintenance import copy_database, reconcile
from inbox.monitor import Monitor
from inbox.store import Store
Monitor(Store(sys.argv[1])).run_source("journal", today=date(2026,5,5), fetch=lambda *_: os._exit(73))
""", str(self.store.path)], check=False)
        self.assertEqual(run.returncode, 73)
        self.assertEqual(self.monitor.status()["sources"][0]["runs"][0]["state"], "running")
        received = self.run_journal(record())
        self.assertEqual((received["start"], received["end"], received["state"]), (START, NEXT, "succeeded"))
        self.assertEqual([row["state"] for row in self.monitor.status()["sources"][0]["runs"]],
                         ["succeeded", "superseded"])

    def test_wechat_authorized_manifest_and_journal_issue_update(self):
        self.run_journal(record())
        first = self.monitor.recommendations()[0][0]
        self.action("retain")
        # A late issue deposit omits the title and online date.
        self.run_journal(record(title="", stage="issue", date=NEXT, print_date=NEXT,
                                online_date="", volume="13", issue="4"))
        self.register("account", "wechat", "synthetic-account")
        self.register("paused", "wechat", "paused-account", enabled=False)
        refused = self.monitor.run_source("account", today=TODAY, wechat_root=self.root)
        self.assertEqual(refused["state"], "failed")
        account = self.root / "synthetic-account"
        account.mkdir()
        manifest = account / f"{START}_{NEXT}.json"
        data = {"account": "synthetic-account", "start": START, "end": NEXT, "complete": False,
                "items": [{"id": "notice", "date": START, "title": "Microbiota donor webinar",
                           "url": "https://example.invalid/webinar"}]}
        manifest.write_text(json.dumps(data))
        self.assertEqual(self.monitor.run_source("account", today=TODAY, wechat_root=self.root)["state"], "failed")
        manifest.write_text(json.dumps(dict(data, complete=True)))
        success = self.monitor.run_source("account", today=TODAY, wechat_root=self.root)
        self.assertEqual((success["checked"], success["matched"], success["start"]), (1, 1, START))
        self.assertEqual(len(self.store.catalog()), 1)
        recs, _ = self.monitor.recommendations()
        journal = next(row for row in recs if row["work_id"])
        self.assertEqual((journal["id"], journal["first_reason"], journal["first_found_at"]),
                         (first["id"], first["first_reason"], first["first_found_at"]))
        self.assertEqual(journal["first"]["payload"]["title"], "Microbiota donor outcomes")
        self.assertEqual((journal["first"]["payload"]["volume"], journal["first"]["payload"]["issue"]), ("13", "4"))
        self.assertEqual(journal["state"], "retained")
        with offline_inbox(self.store.path) as base:
            self.assertIn("全局唯一书目 1", urlopen(base + "/catalog").read().decode())
            related = urlopen(base + "/recommendations").read().decode()
            self.assertIn("Microbiota donor webinar", related)
            self.assertIn("卷 13 · 期 4", related)
            self.assertIn("未检查", related)
            self.assertIn("失败", related)
            self.assertIn("期刊列表", urlopen(base + "/monitoring").read().decode())

    def test_crossref_complete_pages_precision_and_bad_inputs(self):
        first = [crossref(i) for i in range(200)]
        boundary = crossref(200, stamp="2026-05-02T00:00:00Z")
        last = crossref(201, stamp="2026-05-01T23:59:59.850Z")
        seen = []

        def request(url):
            params = parse_qs(urlsplit(url).query)
            self.assertEqual(params["filter"], [
                "type:journal-article,from-index-date:2026-05-01T00:00:00,until-index-date:2026-05-02T00:00:00"])
            seen.extend(params["cursor"])
            return {"status": "ok", "message": {"total-results": 202, "next-cursor": "page+2",
                    "items": first if params["cursor"] == ["*"] else [boundary, last]}}

        rows = journal_window("1234-5678", START, NEXT, request=request)
        self.assertEqual(seen, ["*", "page+2"])
        self.assertEqual((len(rows), rows[-1]["external_id"]), (201, "10.5555/radar32-201"))
        last["DOI"] = first[0]["DOI"]
        with self.assertRaisesRegex(ValueError, "repeated"):
            journal_window("1234-5678", START, NEXT, request=request)
        with self.assertRaisesRegex(ValueError, "page length"):
            journal_window("1234-5678", START, NEXT, request=lambda _: {
                "status": "ok", "message": {"total-results": 3, "items": []}})

    def test_volume_and_online_date_wait_for_explicit_issue_publication(self):
        def publish(stamp, **metadata):
            raw = crossref(32, stamp=f"{stamp}T11:00:00Z", volume="75", **metadata)
            result = self.monitor.run_source("journal", today=TODAY,
                fetch=lambda source, start, end: journal_window(source["locator"], start, end, request=lambda _: {
                    "status": "ok", "message": {"total-results": 1, "items": [raw]}}))
            self.assertEqual(result["state"], "succeeded")
            return self.monitor.recommendations()[0][0]

        first = publish(START, **{"published-online": {"date-parts": [[2025, 11, 26]]},
                                  "issued": {"date-parts": [[2025, 11, 26]]}})
        payload = first["first"]["payload"]
        self.assertEqual((payload["stage"], payload["volume"], payload["online_date"], payload["print_date"]),
                         ("online", "75", "2025-11-26", ""))
        with self.store.connection() as db:
            self.assertEqual(self.store._work(db, first["work_id"])["date_basis"], "subscription:online")
        with offline_inbox(self.store.path) as base:
            page = urlopen(base + "/recommendations").read().decode()
            self.assertIn("在线发表 2025-11-26", page)
            self.assertNotIn("卷期出版 2025-11-26", page)
        updated = publish(NEXT, issue="3", **{"published-print": {"date-parts": [[2026, 3]]}})
        payload = updated["first"]["payload"]
        self.assertEqual((payload["stage"], payload["online_date"], payload["print_date"]),
                         ("issue", "2025-11-26", "2026-03"))
        with self.store.connection() as db:
            self.assertEqual([tuple(row) for row in db.execute("SELECT date,date_basis FROM work")],
                             [("2026-03", "subscription:print")])
        self.assertEqual([updated[key] for key in ("work_id", "first_observation", "first_match")],
                         [first[key] for key in ("work_id", "first_observation", "first_match")])
        with offline_inbox(self.store.path) as base:
            self.assertIn("在线发表 2025-11-26 · 卷期出版 2026-03 · 卷 75 · 期 3",
                          urlopen(base + "/recommendations").read().decode())

    def test_inbox_abstract_uses_saved_recommendation_without_exposing_monitor_to_reader(self):
        self.store.save(dict(DEMO, name="Topic A"), expected_version=0)
        self.run_journal(record("10.5555/fixture", doi="10.5555/fixture", title="Microbiota donor study",
                                summary="Synthetic <abstract>"))
        rec, = self.monitor.recommendations()[0]
        self.monitor.act(rec["id"], "select", expected_event=0, expected_profile=rec["profile_version"],
                         expected_assessment=rec["assessment_token"], topic_id=1)
        with offline_inbox(self.store.path) as base:
            self.assertIn("Synthetic &lt;abstract&gt;", urlopen(base + "/").read().decode())
        reader = Store(self.store.path, read_only=True)
        self.assertIsNone(reader.view("all")[2][0]["abstract"])

    def test_topic_priority_groups_keep_order_and_reader_decisions(self):
        self.store.save(dict(DEMO, name="Topic A"), expected_version=0)
        self.store.for_topic(2).save(dict(DEMO, name="Topic B"), expected_version=0)
        titles = [
            "Microbiota donor screening and stool banking",
            "Microbiota donor study: strain engraftment after FMT",
            "Microbiota donor review and tissue transplantation in colitis",
            "Microbiota study of colitis",
            "Patient–donor similarity after fecal microbiota transplantation for ulcerative colitis",
            "Microbiota donor study of strain engraftment after FMT and colitis",
        ]
        summaries = {3: "We performed faecal microbiota transplantation in donor experiments.",
                     4: "The study examines a possible association."}
        papers = []
        for i, title in enumerate(titles):
            doi = f"10.5555/priority-{i}"
            papers.append(record(doi, doi=doi, title=title, summary=summaries.get(i, "")))
        self.run_journal(*papers)
        initial = {rec["first"]["payload"]["title"]: rec for rec in self.monitor.recommendations()[0]}
        for title, action, topic in ((titles[1], "select", 2), (titles[2], "retain", None),
                                     (titles[5], "remove", None)):
            rec = initial[title]
            self.monitor.act(rec["id"], action, expected_event=0, expected_profile=rec["profile_version"],
                             expected_assessment=rec["assessment_token"], topic_id=topic)
        self.store.for_topic(2).decide(initial[titles[1]]["work_id"], "included")

        before, _ = self.monitor.recommendations()
        by_title = {rec["first"]["payload"]["title"]: rec for rec in before}
        priority_ids = sorted((by_title[titles[i]]["id"] for i in (1, 3, 4)), reverse=True)
        ordinary_ids = sorted((by_title[titles[i]]["id"] for i in (0, 2)), reverse=True)
        removed_id = by_title[titles[5]]["id"]
        self.assertEqual([rec["id"] for rec in before if rec["state"] != "removed"], priority_ids + ordinary_ids)
        self.assertEqual(by_title[titles[3]]["topic_priority"][0]["terms"],
                         (("summary", "faecal microbiota transplantation"), ("title", "colitis")))
        self.assertEqual(len(by_title[titles[4]]["topic_priority"]), 2)
        self.assertEqual(by_title[titles[2]]["state"], "retained")
        self.assertEqual(by_title[titles[1]]["memberships"][2]["decision"], "included")
        with offline_inbox(self.store.path) as base:
            for _ in range(2):
                page = urlopen(base + "/recommendations").read().decode()
                self.assertEqual([int(i) for i in re.findall(r'id="recommendation-(\d+)"', page)],
                                 priority_ids + ordinary_ids + [removed_id])
                self.assertLess(page.index("<h2>课题优先</h2>"), page.index("<h2>研究画像</h2>"))
                self.assertIn("仅题名（缺摘要）提及「FMT」与「strain engraftment」", page)
                self.assertIn("摘要提及「faecal microbiota transplantation」，题名提及「colitis」", page)
                self.assertIn("题名提及「fecal microbiota transplantation」与「Patient–donor similarity」", page)
                self.assertIn("查看课题 · 收录", page)
                self.assertIn("<summary>已移出推荐</summary>", page)
        self.assertEqual(self.monitor.recommendations()[0], before)

    def test_topic_priority_uses_one_current_matching_observation(self):
        self.register("another", "journal", "1234-5679")
        self.register("excluded", "journal", "1234-5680")
        self.run_journal(record(title="Microbiota donor and fecal microbiota transplantation"))
        for source, title in (("another", "Microbiota donor and colitis"),
                              ("excluded", "Excluded microbiota donor trial of FMT for colitis")):
            self.monitor.run_source(source, today=TODAY, until=str(TODAY), fetch=lambda *_: [record(title=title)])
        self.assertTrue(self.monitor.recommendations()[0][0]["topic_priority"])
        self.monitor.save_profile(name="Cross topic", rules=RULES,
                                  exclusions=[{"all": ["excluded"], "reason": "Exclude this observation"}],
                                  expected_version=1)
        rec, = self.monitor.recommendations()[0]
        self.assertEqual(len(rec["items"]), 3)
        self.assertTrue(rec["matched"])
        self.assertEqual(rec["topic_priority"], [])

    def test_topic_priority_distinguishes_drug_associated_and_ulcerative_colitis(self):
        self.monitor.save_profile(name="Microbiota", rules=[{"all": ["microbiota"], "reason": "Microbiota"}],
                                  expected_version=1)
        drug_doi = "10.1038/s41591-018-0238-9"
        uc_doi = "10.1093/ecco-jcc/jjaf054"
        self.run_journal(
            record(drug_doi, doi=drug_doi, url="https://doi.org/" + drug_doi,
                   title="Fecal microbiota transplantation for refractory immune checkpoint inhibitor-associated colitis"),
            record(uc_doi, doi=uc_doi, url="https://doi.org/" + uc_doi,
                   title="Patient–donor similarity and donor-derived species contribute to the outcome "
                         "of fecal microbiota transplantation for ulcerative colitis"),
        )
        priority, ordinary = self.monitor.recommendations()[0]
        self.assertEqual(priority["first"]["payload"]["doi"], uc_doi)
        self.assertEqual([evidence["topic"] for evidence in priority["topic_priority"]],
                         ["菌群移植与炎症性肠病", "菌群移植供受体配型算法"])
        self.assertEqual(ordinary["first"]["payload"]["doi"], drug_doi)
        self.assertTrue(ordinary["matched"])
        self.assertEqual(ordinary["topic_priority"], [])
        with offline_inbox(self.store.path) as base:
            page = urlopen(base + "/recommendations").read().decode()
            preferred, others = page.split("<h2>其他候选</h2>", 1)
            self.assertIn(f'id="recommendation-{priority["id"]}"', preferred)
            self.assertIn("「ulcerative colitis」", preferred)
            self.assertIn(f'id="recommendation-{ordinary["id"]}"', others)
            self.assertIn("仅题名（缺摘要）", others)

    def test_topic_actions_protect_decisions_and_aliases(self):
        self.store.save(dict(DEMO, name="Topic A"), expected_version=0)
        self.store.for_topic(2).save(dict(DEMO, name="Topic B"), expected_version=0)
        self.run_journal(record(doi="", pmid=PMID))
        id_pmid = self.store.work_id(PMID)
        self.action("select", 1)
        self.store.decide(id_pmid, "included")
        self.run_journal(record(external_id="doi-version"))
        self.assertEqual(len(self.store.catalog()), 2)
        self.run_journal(record(pmid=PMID))
        self.assertEqual(len(self.store.catalog()), 1)
        recs, topics = self.monitor.recommendations()
        self.assertEqual(len(recs), 1)
        self.assertEqual(len(recs[0]["items"]), 2)
        self.assertEqual(recs[0]["memberships"][1]["decision"], "included")
        self.assertEqual(len(recs[0]["events"]), 1)

        with offline_inbox(self.store.path) as base:
            def action(name, *, topic=None, stale=None):
                url = base + "/recommendations"
                html = urlopen(url).read().decode()
                fields = dict(re.findall(r'name="(csrf|recommendation|profile|event|assessment)" value="([^"]+)"', html))
                fields["action"] = name
                if topic is not None:
                    fields["topic"] = topic
                if stale is not None:
                    fields["event"] = stale
                return urlopen(base + "/recommendation-action", urlencode(fields).encode()).read().decode()

            self.assertIn("选入 Topic B", urlopen(base + "/recommendations").read().decode())
            self.assertIn("查看课题 · 待筛", action("select", topic=2))
            with self.assertRaises(HTTPError) as error:
                action("remove", stale=0)
            with error.exception:
                self.assertEqual(error.exception.code, 400)
            self.assertIn("恢复推荐", action("remove"))
            self.assertIn("移出推荐", action("restore"))
            self.assertIn("相关推荐 · 人工选入", urlopen(base + "/?topic=2&arrival=recommendation").read().decode())
            self.assertIn("查看课题 · 收录", urlopen(base + "/recommendations").read().decode())
        self.monitor.save_profile(name="No longer matches",
                                  rules=[{"all": ["unmatched"], "reason": "Changed interests"}],
                                  expected_version=1)
        self.run_journal(record(pmid=PMID))
        rec = self.monitor.recommendations()[0][0]
        self.assertEqual(rec["first_profile"], 1)
        self.assertEqual([row["action"] for row in rec["events"]], ["select", "select", "remove", "restore"])
        self.assertEqual({key: row["decision"] for key, row in rec["memberships"].items()},
                         {1: "included", 2: "pending"})

    def test_first_observation_survives_first_match_aliases_and_manual_decisions(self):
        self.store.save(dict(DEMO, name="Topic A"), expected_version=0)
        before = datetime.now(UTC)
        initial = self.run_journal(record(title="Engineered fiber intervention"))
        after = datetime.now(UTC)
        self.assertEqual((initial["checked"], initial["matched"]), (1, 0))
        self.assertEqual(self.store.catalog(), [])
        self.monitor.save_source(id="journal", kind="journal", name="Renamed journal",
                                 locator="1234-5678", start=START, expected_revision=1)
        rules = [{"all": ["fiber"], "reason": "Fiber interventions"}]
        revised = self.monitor.save_profile(name="Fiber interests", expected_version=1, rules=rules)
        self.assertEqual(revised, {"version": 2, "reevaluated": 1})
        first, = self.monitor.recommendations()[0]
        observed = first["first_observation"]
        received = datetime.fromisoformat(observed["received_at"]).replace(tzinfo=UTC)
        self.assertLessEqual(before.replace(microsecond=before.microsecond // 1000 * 1000), received)
        self.assertLessEqual(received, after)
        self.assertLessEqual(received, datetime.fromisoformat(first["first_found_at"]).replace(tzinfo=UTC))
        self.assertEqual((observed["source_id"], observed["name"], observed["run_id"]), ("journal", "journal", initial["id"]))
        self.assertEqual((first["first_profile"], first["first_reason"], first["first_match"]["source_name"]),
                         (2, "Fiber interventions（fiber）", "Renamed journal"))
        self.assertEqual(self.monitor.status()["sources"][0]["runs"][0]["matched"], 0)
        self.action("select", 1)
        self.store.decide(first["work_id"], "included")
        self.action("retain")
        self.register("later", "journal", "0000-1111", start=NEXT)
        other = self.monitor.run_source("later", today=TODAY, fetch=lambda *_: [
            record(external_id="pmid-only", doi="", pmid=PMID, title="Later fiber intervention")])
        self.assertEqual(other["matched"], 1)
        self.assertEqual(len(self.store.catalog()), 2)
        self.run_journal(record(pmid=PMID, title="Updated fiber intervention"), until=AFTER)
        self.assertEqual(self.run_journal(until=AFTER)["state"], "up_to_date")
        rec, = self.monitor.recommendations()[0]
        self.assertEqual(len(self.store.catalog()), 1)
        self.assertEqual(len(rec["items"]), 2)
        for key in ("first_observation", "first_found_at", "first_profile", "first_reason", "first_match"):
            self.assertEqual(rec[key], first[key])
        self.assertEqual(rec["memberships"][1]["decision"], "included")
        self.assertEqual([event["action"] for event in rec["events"]], ["select", "retain"])
        with offline_inbox(self.store.path) as base:
            page = urlopen(base + "/recommendations").read().decode()
            self.assertIn(f'首次订阅接收 {observed["received_at"]} UTC · journal', page)
            self.assertIn(f'首次命中 {first["first_found_at"]} UTC · Renamed journal · 画像 v2', page)

    def test_prior_unmatched_source_attaches_only_after_alias_is_resolved(self):
        old = self.run_journal(record(title="Unmatched catalog deposit"), record(
            external_id="conflict", pmid="900000099", title="Conflicting deposit"))
        self.assertEqual((old["checked"], old["matched"]), (2, 0))
        self.register("later", "journal", "0000-1111", start=NEXT)
        self.monitor.run_source("later", today=TODAY, fetch=lambda *_: [record(doi="", pmid=PMID)])
        first, = self.monitor.recommendations()[0]
        self.assertEqual(first["first_observation"]["source_id"], "later")
        self.run_journal(record(external_id="bridge", pmid=PMID))
        linked, = self.monitor.recommendations()[0]
        self.assertEqual((linked["first_observation"]["source_id"], linked["first_observation"]["run_id"]),
                         ("journal", old["id"]))
        self.assertEqual({item["external_id"] for item in linked["items"]}, {DOI, "bridge"})
        self.assertEqual((linked["first_match"], linked["first_reason"]), (first["first_match"], first["first_reason"]))

    def legacy_database(self, version, *, detach=None, wrongly_attached=None):
        source = self.root / f"schema-{version}.sqlite3"
        # Model the fields written by the old schema. Exact archived writers
        # can build the same cases without modifying this test's fixtures.
        with closing(sqlite3.connect(self.store.path)) as existing, closing(sqlite3.connect(source)) as db:
            existing.backup(db)
            with db:
                if wrongly_attached is not None:
                    db.execute("UPDATE monitor_item SET recommendation_id=(SELECT min(id) FROM discovery_recommendation)"
                               " WHERE external_id=?", (wrongly_attached,))
                if detach is not None:
                    db.execute("UPDATE monitor_item SET recommendation_id=NULL WHERE external_id=?", (detach,))
                db.execute("UPDATE monitor_run_item SET snapshot_id=NULL")
                db.execute("UPDATE discovery_recommendation SET first_match_id=NULL")
                columns = {row[1] for row in db.execute("PRAGMA table_info(discovery_recommendation)")}
                for column in ("first_match_origin", "first_match_run_id"):
                    if column in columns:
                        db.execute(f"ALTER TABLE discovery_recommendation DROP COLUMN {column}")
                db.execute("""DELETE FROM monitor_assessment_snapshot
                              WHERE id NOT IN (SELECT snapshot_id FROM monitor_assessment)""")
                db.execute("""UPDATE monitor_assessment_snapshot SET
                              title=NULL,summary=NULL,source_name=NULL,source_revision=NULL,evaluated_at=NULL""")
                if version < 20:
                    for table, column in (("monitor_item", "received_at"), ("monitor_item", "first_run_id"),
                                          ("monitor_run", "source_name"), ("monitor_assessment", "snapshot_id"),
                                          ("monitor_run_item", "snapshot_id"), ("discovery_recommendation", "first_match_id")):
                        db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
                    db.execute("DROP TABLE monitor_assessment_snapshot")
                if version < 19:
                    for table in ("monitor_run_item", "monitor_assessment"):
                        db.execute(f"ALTER TABLE {table} DROP COLUMN exclusion_reason")
                    db.execute("ALTER TABLE research_profile DROP COLUMN exclusions")
                db.execute(f"PRAGMA user_version={version}")
        return source

    def test_upgrade_recovers_earliest_source_and_keeps_first_match_separate(self):
        self.store.save(dict(DEMO, name="Topic A"), expected_version=0)
        earlier = self.run_journal(record(title="Earlier deposit"), record(
            external_id="alias", pmid="900000099", title="Conflicting earlier deposit"), until=NEXT)
        self.run_journal(record(external_id="alias", pmid=PMID, title="Later alias"), until=AFTER)
        self.register("later", "journal", "0000-1111", start=NEXT)
        self.monitor.run_source("later", until=AFTER, today=TODAY, fetch=lambda *_: [
            record(external_id="first-hit", pmid=PMID)])
        first, = self.monitor.recommendations()[0]
        self.action("select", 1)
        self.store.decide(first["work_id"], "included")
        for version in (18, 19, 20):
            with self.subTest(version=version):
                source = self.legacy_database(version, detach=DOI, wrongly_attached="alias" if version == 20 else None)
                target = self.root / f"upgraded-{version}.sqlite3"
                self.assertTrue(copy_database(source, target, upgrade=True)["matches"])
                self.assertTrue(reconcile(source, target, upgrade=True)["matches"])
                monitor = Monitor(Store(target))
                rec, = monitor.recommendations()[0]
                observed = rec["first_observation"]
                self.assertEqual((observed["source_id"], observed["name"], observed["run_id"]),
                                 ("journal", "journal", earlier["id"]))
                run, = [r for s in monitor.status()["sources"] for r in s["runs"] if r["id"] == observed["run_id"]]
                self.assertEqual((run["start"], run["end"], run["matched"]), (START, NEXT, 0))
                self.assertEqual([item["external_id"] for item in rec["items"]], [DOI, "first-hit"])
                self.assertEqual((rec["first_profile"], rec["first_reason"]), (1, first["first_reason"]))
                self.assertEqual((rec["first_match"]["source_name"], rec["first_match"]["title"]),
                                 ("later", record()["title"]))
                self.assertIsNone(rec["first_match"]["evaluated_at"])
                self.assertEqual(rec["memberships"][1]["decision"], "included")
                self.assertEqual([row["action"] for row in rec["events"]], ["select"])
                self.assertEqual(monitor.run_source("later", until=AFTER, today=TODAY,
                                                   fetch=self.fail)["state"], "up_to_date")
                self.assertEqual(Monitor(Store(target)).recommendations()[0], [rec])

    def test_upgrade_recovers_overwritten_same_version_assessments(self):
        profile = [dict(all=["imaging"], reason="Out of scope")]
        self.monitor.save_profile(name="Exclusions", rules=RULES, expected_version=1, exclusions=profile)
        self.run_journal(record(title="Earlier microbiota donor imaging", summary="Original abstract"),
                         record(external_id="unlogged", doi=DOI + "-unlogged", title="Unmatched deposit"), until=NEXT)
        self.run_journal(record(title="Revised microbiota donor paper"), until=AFTER)
        # A projected judgment from a profile update has no corresponding window.
        self.monitor.save_profile(name="Later profile", rules=[dict(all=["deposit"], reason="New interest")],
                                  expected_version=2, exclusions=profile)
        source = self.legacy_database(19)
        target = self.root / "upgraded-history.sqlite3"
        self.assertTrue(copy_database(source, target, upgrade=True)["matches"])
        self.assertTrue(reconcile(source, target, upgrade=True)["matches"])
        self.store = Store(target)
        self.monitor = Monitor(self.store)

        def assess(version):
            result = self.mcp(("tools/call", {"name": "monitor_assessments", "arguments": {"version": version}}))[1]
            self.assertFalse(result["isError"])
            return next(item for item in json.loads(result["content"][0]["text"])["items"] if item["external_id"] == DOI)

        current = assess(2)
        old, = current["history"]
        self.assertEqual((old["title"], old["summary"], old["name"], old["exclusion_reason"], old["evaluated_at"]),
                         ("Earlier microbiota donor imaging", "Original abstract", "journal",
                          "Out of scope（imaging）", None))
        self.assertEqual((current["title"], current["summary"], current["name"], current["exclusion_reason"]),
                         ("Revised microbiota donor paper", "Original abstract", "journal", ""))
        unknown = assess(3)
        self.assertEqual((unknown["title"], unknown["summary"], unknown["name"]), (None, None, None))
        reevaluated, = self.monitor.recommendations()[0]
        self.assertEqual((reevaluated["first_item_id"], reevaluated["first_profile"], reevaluated["first_reason"]),
                         (reevaluated["first"]["id"], 3, "New interest（deposit）"))
        self.assertEqual(reevaluated["first_match"]["title"], "Unmatched deposit")
        self.assertIsNone(reevaluated["first_match"]["evaluated_at"])
        with offline_inbox(target) as base:
            page = urlopen(base + "/recommendations").read().decode()
            self.assertIn("Earlier microbiota donor imaging · journal · 已排除", page)
            self.assertIn("Revised microbiota donor paper · journal · 命中", page)
        self.assertEqual(self.monitor.run_source("journal", until=AFTER, today=TODAY,
                                                fetch=self.fail)["state"], "up_to_date")
        self.register("journal", "journal", "1234-5678", name="Renamed", expected_revision=1)
        self.run_journal(record(title="Latest microbiota donor title"))
        self.monitor.save_profile(name="New profile", rules=RULES, expected_version=3)
        self.assertEqual(assess(2), current)

        check = self.root / "tampered.sqlite3"
        self.assertTrue(copy_database(source, check, upgrade=True)["matches"])
        with closing(sqlite3.connect(check)) as db, db:
            db.execute("UPDATE monitor_assessment_snapshot SET title='Invented title' WHERE id=?", (old["id"],))
        self.assertFalse(reconcile(source, check, upgrade=True)["matches"])

    def test_upgrade_first_match_uses_serial_windows_and_profile_causality(self):
        excluded = [{"all": ["imaging"], "reason": "Out of scope"}]
        self.monitor.save_profile(name="Exclusions", expected_version=1, rules=RULES, exclusions=excluded)
        cases = {
            "serial": ("Microbiota donor imaging", "First microbiota donor finding", "Original abstract"),
            "single": ("Microbiota donor imaging study", "Single microbiota donor study", "Original abstract"),
            "profile": ("Original microbiota donor imaging", "Revised microbiota donor study", ""),
            "mixed": ("Old microbiota donor imaging", "Later microbiota donor study", ""),
            "missing": ("Unknown microbiota donor imaging", "New microbiota donor study", ""),
            "unseen": ("", "Newly received microbiota donor study", ""),
        }
        first = self.run_journal(*(record(key, doi=f"{DOI}-{key}", title=prior, summary=summary)
                                   for key, (prior, _, summary) in cases.items() if prior), until=NEXT)
        self.monitor.save_profile(name="Revised", expected_version=2, rules=RULES,
                                  exclusions=[{"all": ["abstract"], "reason": "Out of scope"}])
        window = self.run_journal(*(record(key, doi=f"{DOI}-{key}", title=title, summary="Results")
                                    for key, (_, title, _) in cases.items()), until=AFTER)
        self.run_journal(record("serial", doi=DOI + "-serial", title="Updated microbiota donor finding"))
        with self.store.connection(write=True) as db:
            db.execute("UPDATE research_profile SET created_at='2026-05-10 00:00:00' WHERE version=3")
            db.execute("""UPDATE monitor_run SET started_at='2026-05-09 23:59:59',
                          finished_at='2026-05-09 23:59:59' WHERE id=?""", (first["id"],))
            db.execute("""UPDATE monitor_run SET started_at='2026-05-10 00:00:01',
                          finished_at='2026-05-10 00:00:01' WHERE profile_version=3""")
            db.execute("UPDATE discovery_recommendation SET first_found_at='2026-05-10 00:00:01'")
            # The old clock cannot distinguish profile publication and check
            # publication. Remove one input and give another a competing identity.
            db.execute("""UPDATE monitor_run_item SET payload=json_remove(payload,'$.summary') WHERE run_id=?
                       AND item_id=(SELECT id FROM monitor_item WHERE external_id='missing')""", (first["id"],))
            db.execute("""UPDATE monitor_run_item SET payload=json_set(payload,'$.pmid','900000099') WHERE run_id=?
                       AND item_id=(SELECT id FROM monitor_item WHERE external_id='mixed')""", (first["id"],))

        source = self.legacy_database(19)
        target = self.root / "causality.sqlite3"
        self.assertTrue(copy_database(source, target, upgrade=True)["matches"])
        self.assertTrue(reconcile(source, target, upgrade=True)["matches"])
        self.store = Store(target)
        self.monitor = Monitor(self.store)
        recs = {rec["first"]["external_id"]: rec for rec in self.monitor.recommendations()[0]}

        for key, (prior, title, _) in cases.items():
            with self.subTest(key=key):
                rec = recs[key]
                self.assertEqual(rec["first_observation"],
                    dict(source_id="journal", name="journal",
                         received_at="2026-05-09 23:59:59" if prior else "2026-05-10 00:00:01",
                         run_id=first["id"] if prior else window["id"]))
                if key in ("mixed", "missing"):
                    self.assertIsNone(rec["first_match"])
                    self.assertIsNone(rec["first_match_origin"])
                    self.assertIsNone(rec["first_match_window"])
                    continue
                hit = rec["first_match"]
                self.assertIsNotNone(hit)
                expected = prior if key == "profile" else title
                self.assertEqual((hit["title"], hit["source_name"], hit["evaluated_at"]), (expected, "journal", None))
                self.assertEqual(rec["first_match_origin"], "profile" if key == "profile" else "window")
                self.assertEqual(rec["first_match_window"], None if key == "profile" else
                                 dict(id=window["id"], start=NEXT, end=AFTER))

        result = self.mcp(("tools/call", {"name": "monitor_assessments", "arguments": {"version": 3}}))[1]
        items = {item["external_id"]: item for item in json.loads(result["content"][0]["text"])["items"]}
        for key, rec in recs.items():
            for field in ("first_match", "first_match_origin", "first_match_window", "first_found_at", "first_observation"):
                self.assertEqual(items[key][field], rec[field])
        self.assertEqual(items["serial"]["title"], "Updated microbiota donor finding")
        with offline_inbox(target) as base:
            page = urlopen(base + "/recommendations").read().decode()
            self.assertIn("画像重评 · Original microbiota donor imaging", page)
            self.assertIn(f"订阅窗口 [{NEXT}, {AFTER}) · First microbiota donor finding", page)
            self.assertIn("触发途径未知", page)
        repeated = self.monitor.run_source("journal", until=self.monitor.status()["sources"][0]["watermark"],
                                           today=TODAY, fetch=self.fail)
        self.assertEqual(repeated["state"], "up_to_date")
        self.assertEqual(Monitor(Store(target)).recommendations(), self.monitor.recommendations())
        with self.store.connection(write=True) as db:
            db.execute("UPDATE discovery_recommendation SET first_match_run_id=? WHERE first_match_origin='profile'",
                       (window["id"],))
        self.assertFalse(reconcile(source, target, upgrade=True)["matches"])

    def test_upgrade_does_not_carry_fields_across_incomplete_receipts(self):
        self.store.save(dict(DEMO, name="Topic A"), expected_version=0)
        self.monitor.save_profile(name="Initial", rules=RULES, expected_version=1)
        cases = {
            "complete": ("", "Donor imaging archive", "", None),
            "missing-title": ("", "Donor imaging archive", "", "title"),
            "missing-summary": ("Original abstract", "Donor imaging revision", "Archive abstract", "summary"),
            "explicit-empty": ("Archive abstract", "Donor imaging revision", "", None),
        }

        def entry(key, **fields):
            return record(key, doi=f"{DOI}-{key}", **fields)

        first = self.run_journal(*(entry(key, title="Donor imaging original", summary=initial)
                                   for key, (initial, _, _, _) in cases.items()), until=NEXT)
        second = self.run_journal(*(entry(key, title=title, summary=summary)
                                    for key, (_, title, summary, _) in cases.items()), until=AFTER)
        rules = [{"all": ["donor"], "reason": "Donor evidence"}]
        exclusions = [{"all": ["archive"], "reason": "Archived"}]
        self.monitor.save_profile(name="Skip archives", rules=rules, exclusions=exclusions, expected_version=2)
        self.assertEqual(self.monitor.recommendations()[0], [])
        third = self.run_journal(*(entry(key, title=f"Donor eligible {key}", summary="Current abstract")
                                   for key in cases))
        original = {}
        for rec in self.monitor.recommendations()[0]:
            self.monitor.act(rec["id"], "select", topic_id=1, expected_event=0, expected_profile=3,
                             expected_assessment=rec["assessment_token"])
            self.store.decide(rec["work_id"], "included")
        for rec in self.monitor.recommendations()[0]:
            original[rec["first"]["external_id"]] = rec

        for clock, checkout in (("same-second", "00:00:00"), ("across-seconds", "00:00:02")):
            with self.subTest(clock=clock):
                source = self.legacy_database(19).rename(self.root / f"{clock}-source.sqlite3")
                with closing(sqlite3.connect(source)) as db, db:
                    db.execute("UPDATE monitor_run SET started_at='2026-05-10 00:00:00',"
                               "finished_at='2026-05-10 00:00:00' WHERE profile_version=2")
                    stamp = f"2026-05-10 {checkout}"
                    db.execute("UPDATE monitor_run SET started_at=?,finished_at=? WHERE id=?",
                               (stamp, stamp, third["id"]))
                    db.execute("UPDATE research_profile SET created_at='2026-05-10 00:00:00' WHERE version=3")
                    db.execute("UPDATE discovery_recommendation SET first_found_at=?", (stamp,))
                    for key, (_, _, _, missing) in cases.items():
                        if missing:
                            db.execute("""UPDATE monitor_run_item SET payload=json_remove(payload,?) WHERE run_id=?
                                AND item_id=(SELECT id FROM monitor_item WHERE external_id=?)""",
                                       (f"$.{missing}", second["id"], key))

                target = self.root / f"{clock}-upgraded.sqlite3"
                self.assertTrue(copy_database(source, target, upgrade=True)["matches"])
                self.assertTrue(reconcile(source, target, upgrade=True)["matches"])
                with closing(sqlite3.connect(source)) as old, closing(sqlite3.connect(target)) as new:
                    for table in ("monitor_run_item", "discovery_action", "topic_work"):
                        columns = ",".join(row[1] for row in old.execute(f"PRAGMA table_info({table})"))
                        self.assertEqual(old.execute(f"SELECT {columns} FROM {table} ORDER BY 1,2").fetchall(),
                                         new.execute(f"SELECT {columns} FROM {table} ORDER BY 1,2").fetchall())

                monitor = Monitor(Store(target))
                recs = {rec["first"]["external_id"]: rec for rec in monitor.recommendations()[0]}
                with patch.object(self, "store", monitor.store):
                    def assess(version):
                        result = self.mcp(("tools/call", {"name": "monitor_assessments",
                                                         "arguments": {"version": version}}))[1]
                        return {row["external_id"]: row for row in json.loads(result["content"][0]["text"])["items"]}

                    latest, prior = assess(3), assess(2)
                with offline_inbox(target) as base:
                    page = urlopen(base + "/recommendations").read().decode()
                for key, (initial, title, summary, missing) in cases.items():
                    with self.subTest(case=key, clock=clock):
                        rec = recs[key]
                        self.assertEqual(rec["first_observation"], dict(
                            source_id="journal", name="journal", received_at="2026-05-10 00:00:00", run_id=first["id"]))
                        self.assertEqual(rec["first_found_at"], stamp)
                        self.assertEqual((rec["first_profile"], rec["first_reason"]),
                                         (original[key]["first_profile"], original[key]["first_reason"]))
                        for field in ("first_match", "first_match_origin", "first_match_window", "first_observation"):
                            self.assertEqual(latest[key][field], rec[field])
                        self.assertEqual(rec["memberships"][1]["decision"], "included")
                        self.assertEqual(rec["events"], original[key]["events"])
                        self.assertEqual((prior[key]["title"], prior[key]["summary"]), (
                            None if missing == "title" else title, None if missing == "summary" else summary or initial))
                        section = page.split(f'id="recommendation-{rec["id"]}"', 1)[1].split('<li class="paper"', 1)[0]
                        if missing:
                            self.assertEqual([rec[field] for field in
                                              ("first_match", "first_match_origin", "first_match_window")], [None] * 3)
                            self.assertIn("触发途径未知</p>", section)
                            self.assertNotIn("画像重评 ·", section)
                        else:
                            self.assertEqual(rec["first_match"]["title"], f"Donor eligible {key}")
                            self.assertEqual(rec["first_match_origin"], "window")
                            self.assertEqual(rec["first_match_window"], dict(
                                id=third["id"], start=AFTER, end=third["end"]))
                            self.assertIn(f"订阅窗口 [{AFTER}, {third['end']}) · Donor eligible {key}", section)
                with monitor.store.connection(write=True) as db:
                    db.execute("UPDATE monitor_assessment_snapshot SET title='Donor imaging original' WHERE id=?",
                               (prior["missing-title"]["id"],))
                self.assertFalse(reconcile(source, target, upgrade=True)["matches"])

    def test_upgrade_uses_explicit_values_or_captured_inputs_after_a_gap(self):
        first = self.run_journal(record(summary="Original abstract"), until=NEXT)
        missing = self.run_journal(record(summary="Revised abstract"), until=AFTER)
        empty = self.run_journal(record(title="Updated microbiota donor paper", summary=""))
        repaired = self.run_journal(record(title="Updated microbiota donor paper", summary="Final abstract"))
        with self.store.connection(write=True) as db:
            db.execute("UPDATE monitor_run_item SET payload=json_remove(payload,'$.summary') WHERE run_id=?",
                       (missing["id"],))
        legacy = self.legacy_database(19)
        for label, source, expected in (
            ("legacy", legacy, ["Original abstract", None, None, "Final abstract"]),
            ("captured", self.store.path, ["Original abstract", "Revised abstract", "Revised abstract", "Final abstract"]),
        ):
            with self.subTest(label=label):
                if label == "captured":
                    with self.store.connection(write=True) as db:
                        db.execute("PRAGMA user_version=23")
                target = self.root / f"{label}-recovered.sqlite3"
                self.assertTrue(copy_database(source, target, upgrade=True)["matches"])
                self.assertTrue(reconcile(source, target, upgrade=True)["matches"])
                with Store(target).connection() as db:
                    self.assertEqual([tuple(row) for row in db.execute("""SELECT ri.run_id,s.summary
                        FROM monitor_run_item ri JOIN monitor_assessment_snapshot s ON s.id=ri.snapshot_id
                        ORDER BY ri.run_id""")], list(zip(
                            (first["id"], missing["id"], empty["id"], repaired["id"]), expected, strict=True)))
                recommendation, = Monitor(Store(target)).recommendations()[0]
                self.assertEqual(recommendation["first_match_window"]["id"], first["id"])
                self.assertEqual(recommendation["first_match"]["summary"], "Original abstract")

    def test_conflicting_matched_source_never_borrows_decisions_or_marks_shared_work(self):
        for matched in (False, True):
            for decided in (False, True):
                with self.subTest(matched=matched, decided=decided):
                    self.store = Store(self.root / f"identity-{matched}-{decided}.sqlite3")
                    self.monitor = Monitor(self.store)
                    self.monitor.save_profile(name="Donor", rules=RULES, expected_version=0)
                    self.register("journal", "journal", "1234-5678")
                    self.register("later", "journal", "1111-2222")
                    self.register("clean", "journal", "2222-3333")
                    self.store.save(dict(DEMO, name="Topic A"), expected_version=0)

                    def later(*rows, until=NEXT):
                        return self.monitor.run_source("later", until=until, today=TODAY, fetch=lambda *_: rows)

                    later(record("original", pmid=PMID))
                    if decided:
                        self.action("select", 1)
                        work_id = self.monitor.recommendations()[0][0]["work_id"]
                        self.store.decide(work_id, "included")
                        self.action("retain")
                    established, = self.monitor.recommendations()[0]
                    first = self.run_journal(record("conflict", pmid="900000099",
                        title=record()["title"] if matched else "Off topic"), until=NEXT)
                    self.assertEqual((first["matched"], first["reviewed"], first["retained"]), (int(matched), 0, 0))
                    self.assertEqual(self.monitor.recommendations()[0], [established])

                    corrected = self.run_journal(record("conflict", pmid=PMID), until=AFTER)
                    self.assertEqual((corrected["matched"], corrected["reviewed"], corrected["retained"]), (1, 0, 0))
                    self.assertEqual(self.monitor.recommendations()[0], [established])
                    repeated = self.monitor.run_source("journal", until=AFTER, today=TODAY, fetch=self.fail)
                    self.assertEqual(repeated["state"], "up_to_date")
                    self.monitor.save_profile(name="Revised donor", rules=RULES, expected_version=1)
                    self.monitor = Monitor(Store(self.store.path))
                    rec, = self.monitor.recommendations()[0]
                    for field in ("first_observation", "first_match", "events", "memberships", "work_identity"):
                        self.assertEqual(rec[field], established[field])
                    self.assertEqual([item["external_id"] for item in rec["items"]], ["original"])
                    with self.store.connection() as db:
                        rows = db.execute("""SELECT ri.payload FROM monitor_run_item ri
                            JOIN monitor_item i ON i.id=ri.item_id WHERE i.external_id='conflict' ORDER BY ri.run_id""")
                        self.assertEqual([json.loads(row[0])["pmid"] for row in rows], ["900000099", PMID])
                        self.assertIsNone(db.execute("SELECT 1 FROM identifier WHERE value='subscription:journal:conflict'").fetchone())

                    clean = self.monitor.run_source("clean", until=NEXT, today=TODAY, fetch=lambda *_: [record("compatible")])
                    self.assertEqual((clean["matched"], clean["reviewed"], clean["retained"]), (1, int(decided), int(decided)))
                    self.assertEqual(len(self.store.catalog()), 1)
                    rec, = self.monitor.recommendations()[0]
                    self.assertEqual({item["external_id"] for item in rec["items"]}, {"original", "compatible"})
                    self.assertEqual(rec["first_observation"], established["first_observation"])
                    failure = self.monitor.run_source("clean", until=AFTER, today=TODAY, fetch=lambda *_: [
                        record("compatible", pmid="900000099")])
                    self.assertEqual((failure["state"], failure["reviewed"]), ("succeeded", 0))
                    original = next(s for s in self.monitor.status()["sources"] if s["id"] == "clean")["runs"][-1]
                    self.assertEqual((original["reviewed"], original["retained"]), (int(decided), int(decided)))
                    self.assertEqual(self.monitor.recommendations()[0][0]["work_identity"], "resolved")

    def test_profile_reevaluation_preserves_conflicting_source_observations(self):
        self.store.save(dict(DEMO, name="Topic A"), expected_version=0)
        self.run_journal(record("alias", pmid="900000099", title="Conflicting first deposit"), until=NEXT)
        self.run_journal(record("alias", pmid=PMID, title="Compatible follow-up"), until=AFTER)
        self.register("later", "journal", "0000-1111", start=NEXT)
        self.monitor.run_source("later", until=AFTER, today=TODAY, fetch=lambda *_: [record("first-hit", pmid=PMID)])
        self.action("select", 1)
        self.action("retain")
        first, = self.monitor.recommendations()[0]
        self.store.decide(first["work_id"], "included")
        source = self.legacy_database(19)
        self.store = Store(source)
        self.monitor = Monitor(self.store)
        self.assertEqual(self.monitor.recommendations()[0][0]["first_observation"]["source_id"], "later")
        self.monitor.save_profile(name="Revised", expected_version=1, rules=[
            *RULES, {"all": ["compatible"], "reason": "Interest in the follow-up"}])
        rec, = self.monitor.recommendations()[0]
        self.assertEqual(rec["first_observation"]["source_id"], "later")
        self.assertEqual([item["external_id"] for item in rec["items"]], ["first-hit"])
        self.assertEqual({row["source_id"] for row in rec["history"]}, {"later"})
        self.assertEqual(rec["work_identity"], "resolved")
        self.assertEqual(rec["memberships"][1]["decision"], "included")
        self.assertEqual(rec["events"], first["events"])
        self.assertEqual(self.run_journal(until=AFTER)["state"], "up_to_date")
        self.assertEqual(self.run_journal(record("alias", pmid=PMID, title="Compatible follow-up"))["reviewed"], 0)
        self.assertEqual(Monitor(Store(source)).recommendations()[0], [rec])
        with self.store.connection() as db:
            rows = db.execute("""SELECT ri.payload FROM monitor_run_item ri JOIN monitor_item i ON i.id=ri.item_id
                                 WHERE i.external_id='alias' ORDER BY ri.run_id""")
            self.assertEqual([json.loads(row[0])["pmid"] for row in rows], ["900000099", PMID, PMID])
        self.register("clean", "journal", "1111-2222", start=NEXT)
        self.monitor.run_source("clean", until=AFTER, today=TODAY, fetch=lambda *_: [record("clean-doi")])
        merged, = self.monitor.recommendations()[0]
        self.assertEqual([item["external_id"] for item in merged["items"]], ["first-hit", "clean-doi"])
        self.assertEqual(merged["first_observation"], rec["first_observation"])
        self.assertEqual(merged["first_match"], rec["first_match"])

    def test_history_preserves_hit_and_exclusion_inputs_after_rename_and_retitle(self):
        rules = [{"all": ["donor"], "reason": "Donor evidence"}]
        exclusions = [{"all": ["imaging"], "reason": "Outside scope"}]
        self.monitor.save_profile(name="Version 2", rules=rules, exclusions=exclusions, expected_version=1)
        old_titles = ["Original donor paper", "Original donor imaging paper"]
        items = [record(title=old_titles[0], summary="First abstract"),
                 record(external_id="second", doi=DOI + "-second", title=old_titles[1])]
        first = self.run_journal(*items)
        self.assertEqual((first["matched"], first["excluded"]), (1, 1))
        old = self.monitor.assessments(version=2)["items"]
        self.action("retain")
        self.monitor.save_source(id="journal", kind="journal", name="New Journal",
                                 locator="1234-5678", start=START, expected_revision=1)
        renamed = [dict(item, title=f"Amended {item['title']}") for item in items]
        self.run_journal(*renamed)
        self.run_journal(*renamed)  # Same version and effective evidence, a new check receipt only.
        changes = self.monitor.assessments(version=2)["items"]
        for previous, current in zip(old, changes):
            self.assertEqual((current["title"], current["name"]), ("Amended " + previous["title"], "New Journal"))
            saved, = current["history"]
            self.assertEqual(saved, {key: previous[key] for key in saved})
        self.monitor.save_profile(name="Version 3", rules=rules, exclusions=[], expected_version=2)
        result = self.mcp(("tools/call", {"name": "monitor_assessments", "arguments": {"version": 2}}))[1]
        self.assertFalse(result["isError"])
        actual = json.loads(result["content"][0]["text"])["items"]
        for saved, current in zip(changes, actual, strict=True):
            self.assertEqual(current, dict(saved, recommendation_id=current["recommendation_id"]))
        with self.store.connection() as db:
            snapshots = db.execute("""SELECT s.title,s.source_name,s.summary FROM monitor_run_item r
                                      JOIN monitor_assessment_snapshot s ON s.id=r.snapshot_id
                                      WHERE r.run_id=? ORDER BY r.item_id""", (first["id"],)).fetchall()
            self.assertEqual([tuple(row) for row in snapshots],
                             [(old_titles[0], "journal", "First abstract"), (old_titles[1], "journal", "")])
        with offline_inbox(self.store.path) as base:
            page = urlopen(base + "/recommendations").read().decode()
            self.assertIn("Original donor paper · journal · 命中", page)
            self.assertIn("Original donor imaging paper · journal · 已排除", page)
            self.assertIn("Amended Original donor paper · New Journal", page)
            self.assertIn("操作历史", page)

    def test_recommendation_forms_return_to_source_after_save_and_stale_submission(self):
        self.store.save(dict(DEMO, name="Topic A"), expected_version=0)
        self.store.for_topic(2).save(dict(DEMO, name="Topic B"), expected_version=0)
        self.run_journal(record(pmid=PMID))
        query = "filter=skipped&topic=2&scope=history&arrival=topic&type=clinical&tag=clinical&tag=rct"
        home = f'href="/?{query}">收件箱</a>'
        with offline_inbox(self.store.path) as base:
            page = urlopen(base + "/recommendations?" + query).read().decode()
            for verb in ("select", "retain", "remove", "restore"):
                forms = re.findall(r'<form action="([^"]+)" method="post">(.*?)</form>', page, re.S)
                action, form = next((url, body) for url, body in forms
                                    if f'value="{verb}"' in body and
                                    (verb != "select" or 'name="topic" value="1"' in body))
                fields = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', form))
                payload = urlencode(dict(fields, action=verb)).encode()
                endpoint = base + unescape(action)
                if verb == "select":
                    for invalid in ("&topic=1", "&tag=unknown", "&type=invalid"):
                        with self.assertRaises(HTTPError) as rejected:
                            urlopen(endpoint + invalid, payload)
                        with rejected.exception as response:
                            self.assertEqual(response.code, 400)
                with urlopen(endpoint, payload) as response:
                    self.assertIn("/recommendations?notice=saved", response.url)
                    page = response.read().decode()
                    self.assertIn(home, unescape(page))
                with self.assertRaises(HTTPError) as stale:
                    urlopen(endpoint, payload)
                with stale.exception as response:
                    self.assertEqual(response.code, 400)
                    self.assertIn(home, unescape(response.read().decode()))
        rec, = self.monitor.recommendations()[0]
        self.assertEqual(set(rec["memberships"]), {1})
        self.assertEqual([event["action"] for event in rec["events"]], ["select", "retain", "remove", "restore"])

    def test_recommendation_response_uses_one_snapshot_and_rejects_stale_form(self):
        self.store.save(dict(DEMO, name="Topic A"), expected_version=0)
        self.monitor.save_profile(name="Version A", rules=RULES, expected_version=1,
                                  exclusions=[{"all": ["imaging"], "reason": "Original exclusion"}])
        self.run_journal(record(pmid=PMID), record(external_id="exclude", doi=DOI + "-exclusion",
                                                  title="Microbiota donor imaging"))
        self.action("select", 1)
        self.store.decide(self.store.work_id(PMID), "included")
        waiting, proceed = Event(), Event()
        original = Monitor._assessments

        def paused(db, version, **options):
            waiting.set()
            self.assertTrue(proceed.wait(8))
            return original(db, version, **options)

        def get(url):
            with urlopen(url, timeout=10) as response:
                return response.read().decode()

        with serve(InboxServer(0, self.store, None)) as base, patch.object(Handler, "log_message"):
            with ThreadPoolExecutor() as pool, patch.object(Monitor, "_assessments", side_effect=paused):
                pending = pool.submit(get, base + "/recommendations")
                try:
                    self.assertTrue(waiting.wait(8))
                    self.monitor.save_profile(name="Version B", rules=RULES, expected_version=2,
                                              exclusions=[{"all": ["donor"], "reason": "Revised exclusion"}])
                finally:
                    proceed.set()
                page = pending.result(timeout=10)
            self.assertIn("Version A · v2", page)
            self.assertIn("已排除 · Original exclusion", page)
            self.assertIn("查看课题 · 收录", page)
            self.assertNotIn("Revised exclusion", page)
            self.assertEqual(set(re.findall(r'name="profile" value="(\d+)"', page)), {"2"})
            fields = dict(re.findall(r'name="(csrf|recommendation|profile|event|assessment)" value="([^"]+)"', page))
            with self.assertRaises(HTTPError) as rejected:
                urlopen(base + "/recommendation-action", urlencode(dict(fields, action="remove")).encode(), timeout=10)
            with rejected.exception as response:
                self.assertEqual(response.code, 400)
                latest = response.read().decode()
            self.assertIn("Version B · v3", latest)
            self.assertIn("已排除 · Revised exclusion", latest)
            self.assertIn("当前未推荐的人工记录", latest)
            self.assertEqual(set(re.findall(r'name="profile" value="(\d+)"', latest)), {"3"})
        rec, = self.monitor.recommendations()[0]
        self.assertEqual([event["action"] for event in rec["events"]], ["select"])
        self.assertEqual(rec["memberships"][1]["decision"], "included")

    def test_same_profile_form_rejects_changed_assessment_after_selection(self):
        self.store.save(dict(DEMO, name="Topic A"), expected_version=0)
        self.monitor.save_profile(name="Same profile", rules=RULES, expected_version=1,
                                  exclusions=[{"all": ["imaging"], "reason": "Outside scope"}])
        self.run_journal(record(pmid=PMID), until=NEXT)
        self.action("select", 1)
        self.store.decide(self.store.work_id(PMID), "included")
        before = self.monitor.recommendations()[0][0]

        def fields(page):
            return dict(re.findall(r'name="(csrf|recommendation|profile|event|assessment)" value="([^"]+)"', page))

        with offline_inbox(self.store.path) as base:
            url = base + "/recommendations"
            action = base + "/recommendation-action"
            stale = fields(urlopen(url).read().decode())
            self.run_journal(record(pmid=PMID, title="Microbiota donor imaging"), until=AFTER)
            with self.assertRaises(HTTPError) as rejected:
                urlopen(action, urlencode(dict(stale, action="retain")).encode())
            with rejected.exception as response:
                self.assertEqual(response.code, 400)
                refreshed = response.read().decode()
            self.assertIn("当前未推荐的人工记录", refreshed)
            self.assertIn("已排除 · Outside scope", refreshed)
            self.assertIn("查看课题 · 收录", refreshed)
            rec, = self.monitor.recommendations()[0]
            self.assertEqual((rec["events"], rec["memberships"]), (before["events"], before["memberships"]))
            current = fields(refreshed)
            self.assertEqual(current["profile"], stale["profile"])
            self.assertEqual(current["event"], stale["event"])
            self.assertNotEqual(current["assessment"], stale["assessment"])
            self.assertIn("已保留", urlopen(action, urlencode(dict(current, action="retain")).encode()).read().decode())
        rec, = self.monitor.recommendations()[0]
        self.assertEqual([event["action"] for event in rec["events"]], ["select", "retain"])
        self.assertEqual(rec["memberships"], before["memberships"])

    def test_exclusion_priority_through_mcp_and_recommendations_page(self):
        core = [{"all": [term], "reason": term, "category": "core"}
                for term in ("肠道微生态", "菌群移植", "免疫", "代谢")]
        exploratory = [{"all": [term], "reason": term, "category": "exploratory"}
                       for term in ("空间组学", "类器官")]
        profile = dict(name="隔离画像", rules=core + exploratory,
                       exclusions=[{"all": ["心血管影像"], "reason": "排除心血管影像"}], expected_version=0)
        # A separate inbox verifies that the first version can declare all three groups.
        self.store = Store(self.root / "demo-profile.sqlite3")
        self.monitor = Monitor(self.store)
        result = self.mcp(("tools/call", {"name": "monitor_save_profile", "arguments": profile}))[1]
        self.assertFalse(result["isError"])
        self.register("account", "wechat", "synthetic-account")
        account = self.root / "synthetic-account"
        account.mkdir()
        (account / f"{START}_{NEXT}.json").write_text(json.dumps(dict(
            account="synthetic-account", start=START, end=NEXT, complete=True, items=[
                dict(id="match", date=START, title="代谢专题"),
                dict(id="exclude", date=START, title="心血管影像中的代谢指标"),
            ])))
        run = self.monitor.run_source("account", today=TODAY, wechat_root=self.root)
        self.assertEqual((run["checked"], run["matched"], run["excluded"], run["reviewed"], run["retained"]), (2, 1, 1, 0, 0))
        self.assertEqual(len(self.monitor.recommendations()[0]), 1)
        self.assertEqual(self.store.catalog(), [])
        history = self.mcp(("tools/call", {"name": "monitor_status"}), ("tools/call", {
            "name": "monitor_assessments", "arguments": {"version": 1, "excluded_only": True}}))
        status, assessments = (json.loads(history[index]["content"][0]["text"]) for index in (1, 2))
        self.assertEqual(status["profile"]["rules"], core + exploratory)
        self.assertEqual(status["profile"]["exclusions"], profile["exclusions"])
        excluded, = assessments["items"]
        self.assertEqual((excluded["title"], excluded["reason"], excluded["exclusion_reason"],
                          excluded["recommendation_id"]),
                         ("心血管影像中的代谢指标", "代谢（代谢）", "排除心血管影像（心血管影像）", None))
        with offline_inbox(self.store.path) as base:
            related = urlopen(base + "/recommendations").read().decode()
            self.assertIn('>代谢专题</h3>', related)
            self.assertNotIn('>心血管影像中的代谢指标</h3>', related)
            self.assertIn('心血管影像中的代谢指标 · account · 已排除', related)
            self.assertIn('排除规则', related)

    def test_exclusion_revision_keeps_manual_history_and_old_receipts(self):
        names = "Cardiac imaging with microbiota donor outcomes", "Cardiac imaging of microbiota donors"
        blocked = [{"all": ["cardiac imaging"], "reason": "Outside the research scope"}]
        paper = record(title=names[0])
        other_doi = "10.5555/radar32-other"
        other = record(external_id=other_doi, doi=other_doi, title=names[1] + " with donor data")
        self.run_journal(paper)
        self.action("retain")
        first, = self.monitor.recommendations()[0]
        self.run_journal(other)
        base_args = dict(name="Cross topic", rules=RULES)
        self.monitor.save_profile(**base_args, exclusions=blocked, expected_version=1)
        self.assertEqual(self.monitor.save_profile(**base_args, expected_version=2), {"version": 2, "reevaluated": 0})
        current, = self.monitor.recommendations()[0]
        self.assertEqual(current["id"], first["id"])
        self.assertFalse(current["matched"])
        self.assertEqual(current["state"], "retained")
        self.assertEqual(current["history"][0]["reason"], first["first_reason"])
        self.assertEqual(self.monitor.status()["profile_history"][0]["exclusions"], [])
        self.action("remove")
        rerun = self.run_journal(paper, other)
        self.assertEqual((rerun["matched"], rerun["excluded"], rerun["reviewed"]), (0, 2, 0))
        self.assertEqual([row["matched"] for row in self.monitor.status()["sources"][0]["runs"]], [0, 1, 1])
        with offline_inbox(self.store.path) as base:
            page = urlopen(base + "/recommendations").read().decode()
            self.assertIn("画像历史", page)
            self.assertIn("历版画像依据", page)
            self.assertIn("已移出推荐", page)
            self.assertIn("操作历史", page)
            self.assertIn("已排除 · Outside the research scope", page)
        self.monitor.save_profile(**base_args, exclusions=[], expected_version=2)
        self.assertEqual({item["state"] for item in self.monitor.recommendations()[0]}, {"pending", "removed"})
        self.assertEqual(len(self.monitor.assessments(version=2, excluded_only=True)["items"]), 2)

    def mcp(self, *calls):
        frames = [("initialize", {"protocolVersion": "2025-11-25"}), *calls]
        request = "\n".join(json.dumps(dict(jsonrpc="2.0", method=method, params=params, id=index))
                            for index, (method, params) in enumerate(frames))
        run = subprocess.run([sys.executable, "-m", "inbox.monitor_cli", "--db", str(self.store.path), "mcp"],
                             input=request, text=True, capture_output=True, check=True)
        return {row["id"]: row["result"] for row in map(json.loads, run.stdout.splitlines())}

    def test_mcp_stdio_and_revisions(self):
        calls = [("initialize", {"protocolVersion": "2025-11-25"}),
                 ("notifications/initialized", {}), ("tools/list", {}),
                 ("tools/call", {"name": "monitor_save_source", "arguments": dict(
                     id="journal", kind="journal", name="Updated", locator="1234-5678",
                     start=START, expected_revision=1)}),
                 ("tools/call", {"name": "monitor_save_profile", "arguments": dict(
                     name="Stale", rules=RULES, expected_version=0)}),
                 ("tools/call", {"name": "monitor_status"})]
        request = []
        for index, (method, params) in enumerate(calls):
            frame = dict(jsonrpc="2.0", method=method, params=params)
            if method != "notifications/initialized":
                frame["id"] = index
            request.append(json.dumps(frame))
        run = subprocess.run([sys.executable, "-m", "inbox.monitor_cli", "--db", str(self.store.path), "mcp"],
                             input="\n".join(request), text=True, capture_output=True, check=True)
        self.assertEqual(run.stderr, "")
        outputs = {row["id"]: row["result"] for row in map(json.loads, run.stdout.splitlines())}
        self.assertEqual(outputs[0]["protocolVersion"], "2025-11-25")
        self.assertNotIn(1, outputs)
        self.assertEqual({tool["name"] for tool in outputs[2]["tools"]},
                         {"monitor_status", "monitor_save_source", "monitor_save_profile", "monitor_assessments",
                          "topic_register", "topic_read", "topic_revise",
                          "topic_seed_register", "topic_seed_read", "topic_seed_set_tracking"})
        self.assertFalse(outputs[3]["isError"])
        self.assertTrue(outputs[4]["isError"])
        status = json.loads(outputs[5]["content"][0]["text"])
        self.assertEqual((status["profile"]["version"], status["sources"][0]["revision"]), (1, 2))
