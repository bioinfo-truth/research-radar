"""Isolated HTTP acceptance for the project-bound citation timer."""

import json
import os
import subprocess
import unittest
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from zoneinfo import ZoneInfo

from .__main__ import InboxServer
from .citation_schedule import CitationTimer, UNIT_STARTING
from .demo import DEMO
from .store import Store
from .test_citations import FakeCitations, record
from .test_inbox import Provider
from .test_zotero import run_server
from .worker import Worker, collect, collect_citations

SEED = "39530534"
TIMER = "rr-fixture.timer"
SERVICE = "rr-fixture.service"
HK = ZoneInfo("Asia/Hong_Kong")


class TimerFixture:
    def __init__(self, path):
        self.runner = path.with_name("fixture-runner.py")
        self.runner.write_text("raise AssertionError('the page must never run this script')\n", encoding="utf-8")
        self.binding = CitationTimer.parse("1", SEED, TIMER, SERVICE, sha256(self.runner.read_bytes()).hexdigest())
        self.next_due = (datetime.now(HK) + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
        self.next_usec = int(self.next_due.timestamp()) * 1_000_000
        self.timer = dict(Unit=SERVICE, LastTriggerUSec=0, LastTriggerUSecMonotonic=0, Result="success",
                          TimersCalendar=[["OnCalendar", "*-*-* 08:00:00 Asia/Hong_Kong", self.next_usec]],
                          TimersMonotonic=[], OnClockChange=False, OnTimezoneChange=False,
                          NextElapseUSecRealtime=self.next_usec)
        self.unit = dict(Id=TIMER, Names=[TIMER], ActiveState="active", SubState="waiting", LoadState="loaded", NeedDaemonReload=False,
                         UnitFileState="enabled")
        self.service_unit = self.unit | dict(Id=SERVICE, Names=[SERVICE], UnitFileState="static")
        self.service = dict(Type="oneshot", ExecStart=[["/usr/bin/python3", ["/usr/bin/python3", str(self.runner)]]],
                            Environment=[f"RADAR_DB={path}"], EnvironmentFiles=[], UnsetEnvironment=[],
                            ExecCondition=[], ExecStartPre=[], RootDirectory="", RootImage="", BindPaths=[],
                            BindReadOnlyPaths=[])
        self.unloaded = False
        self.readable = True
        self.events = []

    def read(self, *args):
        if not self.readable:
            raise subprocess.TimeoutExpired(args, 1)
        if args[0] == "journalctl":
            if args[1:4] != ("--user", "--user-unit", SERVICE):
                raise AssertionError(args)
            return "\n".join(map(json.dumps, self.events))
        if args[:4] != ("busctl", "--user", "--json=short", "--auto-start=no"):
            raise AssertionError(args)
        path, method, value = args[6], args[8], args[-1]
        if method == "ListUnitsByPatterns":
            if args[9:] != ("asas", "0", "1", TIMER):
                raise AssertionError(args)
            result = [] if self.unloaded else [[TIMER, "", "", "", "", "", "/timer"]]
        elif method == "GetUnit":
            result = {TIMER: "/timer", SERVICE: "/service"}[value]
        elif method == "GetUnitFileState":
            result = self.unit["UnitFileState"]
        elif method == "GetAll":
            source = {
                ("/timer", "Unit"): self.unit,
                ("/timer", "Timer"): self.timer,
                ("/service", "Unit"): self.service_unit,
                ("/service", "Service"): self.service,
            }[path, value.rsplit(".", 1)[1]]
            result = {key: {"data": field} for key, field in source.items()}
        else:
            raise AssertionError(args)
        return json.dumps({"data": [result]})

    def trigger(self, run_id, created):
        start_usec = created * 1_000_000 - 50_000
        self.timer["LastTriggerUSec"] = start_usec - 200
        self.timer["LastTriggerUSecMonotonic"] = 900
        invocation = "1" * 32
        self.events = [
            {"MESSAGE_ID": UNIT_STARTING, "__REALTIME_TIMESTAMP": str(start_usec),
             "__MONOTONIC_TIMESTAMP": "1000", "USER_INVOCATION_ID": invocation, "_BOOT_ID": "boot"},
            {"MESSAGE": f"Queued {run_id}", "__REALTIME_TIMESTAMP": str((created + 1) * 1_000_000),
             "_SYSTEMD_INVOCATION_ID": invocation, "_SYSTEMD_USER_UNIT": SERVICE, "_BOOT_ID": "boot"},
        ]


class CitationScheduleTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "inbox.sqlite3"
        self.store = Store(self.path)
        self.other = self.store.for_topic(2)
        for topic in (self.store, self.other):
            topic.save(dict(DEMO, name=f"合成课题 {topic.topic_id}", query=f"fixture-{topic.topic_id}"))
            topic.add_seed(dict(pmid=SEED, title="Fixture Crohn’s trial", direction="合成试验", reason="合成证据",
                                tracking=1, tracking_reason="人工登记的跟踪理由"))
        self.timer = TimerFixture(self.path)
        mock = patch("inbox.citation_schedule.read_command", side_effect=self.timer.read)
        self.commands = mock.start()
        self.addCleanup(mock.stop)
        self.opener = build_opener(ProxyHandler({}))
        self.known = [str(900_000_000 + index) for index in range(5)]
        provider = Provider(len(self.known))
        provider.ids = self.known
        self.store.enqueue("backfill")
        collect(self.store, provider, self.store.claim(topic_id=1))
        self.store.decide(self.store.work_id(self.known[0]), "included")
        self.store.decide(self.store.work_id(self.known[1]), "skipped")
        self.store.revise_triage(self.store.work_id(self.known[0]), 1, "background", "人工初筛决定")
        self.pmids = self.known + [str(900_001_000 + index) for index in range(36)]
        self.baseline = self.collect_round(self.store)
        self.assertEqual(self.baseline, 1)
        self.store.view("all")  # Prime the existing automatic screening cache before snapshotting.

    def collect_round(self, topic):
        client = FakeCitations()
        for source, pmids in (("europepmc", self.pmids[:28]), ("openalex", self.pmids)):
            records = tuple(record(source, f"fixture:{pmid}", pmid=pmid, date="2025-06-01") for pmid in pmids)
            client.add(SEED, source, "forward", [{"records": records, "total": len(records), "degraded": False}])
        with topic.connection(write=True) as db:
            current = topic.topic(db)
            seeds = db.execute("SELECT * FROM seed WHERE version=?", (current["version"],)).fetchall()
            topic._enqueue_citation(db, current, seeds, scheduled_at=datetime.now(UTC).isoformat())
        job = topic.claim_citation(topic_id=topic.topic_id)
        collect_citations(topic, client, job)
        return job["id"]

    def server(self, *, interval=0, offline=False, reader=False):
        store = Store(self.path, read_only=True) if reader else self.store
        worker = None if reader else Worker(store, None, 0, FakeCitations(), offline=offline, tracking_interval=interval)
        server = InboxServer(0, store, worker, citation_timer=self.timer.binding, read_only_topic=1 if reader else None)
        self.addCleanup(run_server(server))
        return server

    def fetch(self, server, path="/", *, evidence=None):
        with self.opener.open(f"http://127.0.0.1:{server.server_port}{path}", timeout=10) as response:
            html = response.read().decode()
        if evidence and (output := os.environ.get("RR120_PAGE_EVIDENCE")):
            directory = Path(output)
            directory.mkdir(parents=True, exist_ok=True)
            # Keep the saved page portable and replace the disposable owner token.
            if server.token:
                html_for_export = html.replace(f'value="{server.token}"', 'value="fixture"')
            else:
                html_for_export = html
            (directory / f"{evidence}.html").write_text(
                html_for_export.replace('href="/style.css"', 'href="style.css"'), encoding="utf-8")
            (directory / "style.css").write_bytes(Path(__file__).with_name("style.css").read_bytes())
        return html

    def snapshot(self):
        with self.store.connection() as db:
            return list(db.iterdump())

    def test_active_scope_baseline_refresh_filters_and_permissions(self):
        self.store.schedule_tracking(300)
        server = self.server()
        before = self.snapshot()
        page = self.fetch(server, evidence="active")
        self.assertIn("外部单篇跟踪 · PMID 39530534", page)
        self.assertIn("外部单篇排期生效。 每日 08:00（Asia/Hong_Kong）", page)
        self.assertIn(f"下次计划 {self.timer.next_due:%Y-%m-%d %H:%M %Z}", page)
        self.assertIn("轮次 #1</a> · 跨源去重 41 篇 · 首次入题 36 篇", page)
        self.assertIn("暂无自然运行回执", page)
        self.assertIn("人工登记的跟踪理由", page)
        self.assertNotIn("下次内建计划", page)
        calls = self.commands.call_count
        # B even has the same marked seed. Only A is bound to this timer.
        other = self.fetch(server, "/?topic=2", evidence="other-topic")
        self.assertEqual(self.commands.call_count, calls)
        self.assertIn("本课题未绑定外部单篇引文排期", other)
        self.assertNotIn("external-citation-schedule", other)
        self.assertNotIn("下次计划", other)
        included = self.fetch(server, "/?filter=included")
        self.assertIn(f'id="work-{self.store.work_id(self.known[0])}"', included)
        self.assertNotIn(f'id="work-{self.store.work_id(self.known[1])}"', included)
        self.assertIn("人工初筛决定", included)
        self.assertIn('action="/seed-tracking"', included)
        self.assertIn("本轮候选明细（41 篇）", self.fetch(server, "/?scope=history&citation_run=1"))

        reader = self.server(reader=True)
        calls = self.commands.call_count
        reader_page = self.fetch(reader, evidence="reader")
        self.assertNotIn("external-citation-schedule", reader_page)
        self.assertNotIn('action="/seed-tracking"', reader_page)
        for path, data, code in (("/?topic=2", None, 404), ("/seed-tracking", b"topic=1", 403)):
            with self.assertRaises(HTTPError) as error:
                self.opener.open(Request(f"http://127.0.0.1:{reader.server_port}{path}", data=data), timeout=5)
            error.exception.close()
            self.assertEqual(error.exception.code, code)
        self.assertEqual(self.commands.call_count, calls)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(server.worker.wake.is_set())

    def test_refresh_disabled_unavailable_expired_and_ineligible(self):
        server = self.server()
        self.timer.unit["ActiveState"] = "inactive"
        self.timer.unit["UnitFileState"] = "disabled"
        page = self.fetch(server, evidence="disabled")
        self.assertIn("外部单篇排期已停用", page)
        self.assertIn("暂无自然运行回执", page)
        self.assertNotIn("下次计划", page)
        self.timer.unloaded = True
        self.timer.unit["UnitFileState"] = "enabled"
        self.assertIn("外部单篇排期已停用", self.fetch(server))
        self.timer.unloaded = False
        self.timer.unit["ActiveState"] = "active"
        self.timer.unit["UnitFileState"] = "enabled"
        self.timer.readable = False
        page = self.fetch(server, evidence="unavailable")
        self.assertIn("当前无法核实外部单篇排期", page)
        self.assertIn("跨源去重 41 篇", page)
        self.assertNotIn("下次计划", page)
        self.timer.readable = True
        original_environment = self.timer.service["Environment"]
        self.timer.service["Environment"] = [f"RADAR_DB={self.path.with_name('other.sqlite3')}"]
        self.assertIn("当前无法核实外部单篇排期", self.fetch(server))
        self.timer.service["Environment"] = original_environment
        self.timer.timer["NextElapseUSecRealtime"] = self.timer.next_usec - 3 * 86_400_000_000
        page = self.fetch(server, evidence="expired")
        self.assertIn("当前无可信的下次计划时间", page)
        self.assertNotIn("下次计划 2", page)
        self.timer.timer["NextElapseUSecRealtime"] = self.timer.next_usec
        seed, = self.store.seeds()
        self.store.set_tracking(seed["id"], seed["version"], False)
        page = self.fetch(server, evidence="ineligible")
        self.assertIn("该文献未标记跟踪", page)
        self.assertNotIn("下次计划", page)
        self.timer.runner.write_text("# A different target\n", encoding="utf-8")
        self.assertIn("当前无法核实外部单篇排期", self.fetch(server))

    def test_latest_natural_receipt_requires_trigger_invocation_and_scoped_round(self):
        server = self.server()
        natural = self.collect_round(self.store)
        with self.store.connection() as db:
            created = db.execute("SELECT CAST(strftime('%s',created_at) AS INTEGER) FROM citation_run WHERE id=?",
                                 (natural,)).fetchone()[0]
        self.timer.trigger(natural, created)
        page = self.fetch(server, evidence="natural")
        self.assertIn("轮次 #1</a> · 跨源去重 41 篇", page)
        self.assertIn(f"轮次 #{natural}</a> · 完成 · 该轮计划", page)
        self.assertIn("下次计划", page)
        self.timer.events[-1]["MESSAGE"] = f"Existing round {self.baseline}"
        self.assertIn("该次引文回执暂无法核实", self.fetch(server))
        self.timer.events[-1]["MESSAGE"] = f"Queued {self.collect_round(self.other)}"
        self.assertIn("该次引文回执暂无法核实", self.fetch(server))
        self.timer.events[-1]["MESSAGE"] = f"Queued {natural}"
        self.timer.events[-1]["_SYSTEMD_INVOCATION_ID"] = "2" * 32
        self.assertIn("该次引文回执暂无法核实", self.fetch(server))
        self.timer.trigger(natural, created)
        self.timer.events.insert(0, self.timer.events[0] | {
            "__REALTIME_TIMESTAMP": str(self.timer.timer["LastTriggerUSec"] - 1),
            "USER_INVOCATION_ID": "2" * 32,
        })
        self.assertIn("该次引文回执暂无法核实", self.fetch(server))

    def test_builtin_deadline_and_offline(self):
        cadence = 86400
        self.other.schedule_tracking(cadence)
        server = self.server(interval=cadence)
        page = self.fetch(server, "/?topic=2", evidence="builtin")
        self.assertIn("内建跟踪每 24 小时检查一次已标记种子", page)
        self.assertIn("下次内建计划", page)
        self.assertIn("（UTC）", page)
        self.assertNotIn("Hong_Kong", page)
        page = self.fetch(self.server(interval=60), "/?topic=2")
        self.assertIn("下次内建时间尚未确认", page)

        calls = self.commands.call_count
        page = self.fetch(self.server(interval=cadence, offline=True), evidence="offline")
        self.assertIn("当前入口离线，内建定期前向引文已暂停", page)
        self.assertIn("当前入口离线，未核对外部排期", page)
        self.assertIn("轮次 #1</a> · 跨源去重 41 篇", page)
        self.assertNotIn("下次计划", page)
        self.assertNotIn('action="/citations"', page)
        self.assertEqual(self.commands.call_count, calls)

    def test_inconsistent_or_malformed_timer_never_promises_a_run(self):
        binding = self.timer.binding
        for state in ("disabled", "masked", "masked-runtime", "bad"):
            with self.subTest(state=state), patch.dict(self.timer.unit, UnitFileState=state):
                self.assertIsNone(binding.read(self.path, eligible=True).next_due)
        with self.subTest(clock="wrong"), patch.dict(self.timer.timer, NextElapseUSecRealtime=self.timer.next_usec + 3600000000):
            self.assertIsNone(binding.read(self.path, eligible=True).next_due)
        original = self.timer.read

        def wrong_unit(*args):
            return original(*args).replace(TIMER, "another.timer")

        with self.subTest(unit="wrong"), patch("inbox.citation_schedule.read_command", side_effect=wrong_unit):
            self.assertEqual(binding.read(self.path, eligible=True).state, "unavailable")
        with patch("inbox.citation_schedule.read_command",
                   side_effect=['{"data":[[["rr-fixture.timer","","","","","","/timer"]]]}', '{"data":[null]}']):
            self.assertEqual(binding.read(self.path, eligible=True).state, "unavailable")

    def test_new_dual_source_observation_then_replay(self):
        from .citation_history import CitationHistory
        import time

        pmid = "900002001"
        self.pmids.insert(0, pmid)
        new = self.collect_round(self.store)
        work = self.store.work_id(pmid)

        def sighting(run):
            with self.store.connection() as db:
                history = CitationHistory(db, 1)
                relation, = history.by_run[run][work]
                paths = db.execute(
                    "SELECT source FROM citation_path WHERE work_id=? AND run_id=? ORDER BY source",
                    (work, run)).fetchall()
                self.assertEqual([row[0] for row in paths], ["europepmc", "openalex"])
                self.assertEqual(relation["sources"], ["europepmc", "openalex"])
                self.assertEqual(len(history.by_run[run]), 42)
                return relation

        first = sighting(new)
        self.assertEqual((first["status"], first["first_run"]), ("later", new))
        self.assertTrue(first["first_seen"])
        with self.store.connection() as db:
            created = db.execute("SELECT strftime('%s',created_at) FROM citation_run WHERE id=?", (new,)).fetchone()
        self.timer.trigger(new, int(created[0]))
        server = self.server()
        page = self.fetch(server)
        self.assertIn("轮次 #1</a> · 跨源去重 41 篇 · 首次入题 36 篇", page)
        self.assertIn(f"轮次 #{new}</a> · 完成 · 该轮计划", page)
        self.assertIn("去重 42 篇 · 首次入题 1 篇", page)
        self.assertNotIn("定期前向引文已暂停", page)
        time.sleep(1.05)  # SQLite records task observations at second resolution.
        replay = self.collect_round(self.store)
        again = sighting(replay)
        self.assertEqual(again["status"], "seen")
        self.assertEqual((again["first_run"], again["first_seen"]), (new, first["first_seen"]))
        self.assertEqual(self.store.work_id(pmid), work)
        self.assertEqual(self.store.citation_runs(run_id=replay)[0]["first_intakes"], 0)
        self.assertGreater(min(t["finished_at"] for t in self.store.citation_tasks(replay)), first["first_seen"])
        self.assertIn(f"轮次 #{new}</a> · 完成 · 该轮计划", self.fetch(server))

    def assert_unverified_page(self, server):
        section = self.fetch(server).split('id="external-citation-schedule"', 1)[1].split('</section>', 1)[0]
        self.assertIn("跨源去重 41 篇 · 首次入题 36 篇", section)
        self.assertIn("当前无法核实外部单篇排期", section)
        self.assertNotIn("下次计划", section)
        self.assertNotIn("排期生效", section)

    def test_actual_unit_identity_on_page(self):
        server = self.server()
        for unit, suffix in ((self.timer.unit, "timer"), (self.timer.service_unit, "service")):
            other = "other." + suffix
            for fields in (dict(Id=other, Names=[other]), dict(Id=other), dict(Names=[other]),
                           dict(Names=None), dict(Names=unit["Id"])):
                with self.subTest(unit=suffix, fields=fields), patch.dict(unit, fields):
                    self.assert_unverified_page(server)
        self.assertIn("每日 08:00（Asia/Hong_Kong）", self.fetch(server))

    def test_unknown_properties_on_page(self):
        server = self.server()
        for group, key, wrong in (
                ("service", "EnvironmentFiles", False), ("unit", "NeedDaemonReload", 0),
                ("service_unit", "NeedDaemonReload", ""), ("service_unit", "UnitFileState", []),
                ("service", "RootDirectory", []), ("service", "UnsetEnvironment", ""),
                ("timer", "TimersMonotonic", False), ("timer", "OnClockChange", 0),
                ("timer", "OnTimezoneChange", []), ("timer", "NextElapseUSecRealtime", float(self.timer.next_usec))):
            target = getattr(self.timer, group)
            for value in (None, wrong, "missing"):
                with self.subTest(group=group, key=key, value=value), patch.dict(target):
                    if value == "missing":
                        del target[key]
                    else:
                        target[key] = value
                    self.assert_unverified_page(server)
        self.assertIn(f"下次计划 {self.timer.next_due:%Y-%m-%d %H:%M %Z}", self.fetch(server))
