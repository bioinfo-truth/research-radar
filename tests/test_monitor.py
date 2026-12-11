"""Acceptance scenarios for bounded subscription checks and the local inbox."""

import json
import re
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

from inbox.demo import DEMO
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
        return self.monitor.save_source(**dict(
            id=id, kind=kind, name=id, locator=locator, start=START, expected_revision=0, **changes))

    def run_journal(self, *rows, until=str(TODAY)):
        return self.monitor.run_source("journal", today=TODAY, until=until, fetch=lambda *_: list(rows))

    def action(self, action, topic=None, expected=None):
        rec = self.monitor.recommendations()[0][0]
        event = rec["events"][-1]["id"] if rec["events"] else 0
        self.monitor.act(rec["id"], action, expected_event=event if expected is None else expected,
                         expected_profile=rec["profile_version"], topic_id=topic)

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
from datetime import date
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
                fields = dict(re.findall(r'name="(csrf|recommendation|profile|event)" value="([^"]+)"', html))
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

    def test_profile_revision_reconsiders_previously_unmatched_observations(self):
        initial = self.run_journal(record(title="Engineered fiber intervention"))
        self.assertEqual((initial["checked"], initial["matched"]), (1, 0))
        self.assertEqual(self.store.catalog(), [])
        revised = self.monitor.save_profile(name="Fiber interests", expected_version=1,
                                           rules=[{"all": ["fiber"], "reason": "Fiber interventions"}])
        self.assertEqual(revised, {"version": 2, "reevaluated": 1})
        rec = self.monitor.recommendations()[0][0]
        self.assertEqual(rec["first_profile"], 2)
        self.assertEqual(self.monitor.status()["sources"][0]["runs"][0]["matched"], 0)
        self.assertEqual(len(self.store.catalog()), 1)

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
                         {"monitor_status", "monitor_save_source", "monitor_save_profile", "monitor_assessments"})
        self.assertFalse(outputs[3]["isError"])
        self.assertTrue(outputs[4]["isError"])
        status = json.loads(outputs[5]["content"][0]["text"])
        self.assertEqual((status["profile"]["version"], status["sources"][0]["revision"]), (1, 2))
