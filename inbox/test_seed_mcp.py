"""#91 acceptance against stdio MCP and the original loopback web routes."""

import hashlib
import json
import platform
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from urllib.parse import urlencode

from .__main__ import InboxServer
from .demo import DEMO
from .monitor import Monitor
from .monitor_cli import serve_mcp
from .store import Store
from .test_citations import FakeCitations, record
from .test_zotero import run_server
from .worker import Worker, collect_citations

SAMPLE = dict(pmid="39530534", title="Kao et al. — multicenter randomized Crohn’s disease trial",
              direction="克罗恩病随机试验证据",
              reason="用于对照后续随机试验的设计与结局定义。")
TRACK_REASON = "核对后续综述如何引用这项随机试验。"
WEB_SEED = dict(doi="10.5555/web-fixture", title="Synthetic web seed",
                direction="Synthetic", reason="Registered on the original web form")
RECEIPTS = {}


class SeedMCPTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "inbox.sqlite3"
        self.store = Store(self.path)
        self.a, self.b = (self.store.for_topic(i) for i in (1, 2))
        self.v1, self.v2 = [topic.save(dict(DEMO, name=f"Synthetic topic {i}", query=f"fixture-{i}"))
                            for i, topic in enumerate((self.a, self.b), 1)]

    def mcp(self, name, **arguments):
        frames = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
        ]
        process = subprocess.run(
            [sys.executable, "-m", "inbox.monitor_cli", "--db", str(self.path), "mcp"],
            input="\n".join(map(json.dumps, frames)), text=True, capture_output=True, check=True, timeout=15)
        self.assertEqual(process.stderr, "")
        initialized, response = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual(initialized["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(response["id"], 2)
        result = response["result"]
        return result["isError"], json.loads(result["content"][0]["text"])

    def register(self, **changes):
        return self.mcp("topic_seed_register", **(SAMPLE | dict(
            topic_id=1, expected_version=self.v1, request_key="fixture-register") | changes))

    def track(self, seed_id, **changes):
        return self.mcp("topic_seed_set_tracking", **(dict(
            topic_id=1, expected_version=self.v1, seed_id=seed_id, request_key="fixture-enable",
            tracking=True, tracking_reason=TRACK_REASON) | changes))

    def read(self, topic_id):
        error, receipt = self.mcp("topic_seed_read", topic_id=topic_id)
        self.assertFalse(error, receipt)
        self.assertEqual(receipt["topic_id"], topic_id)
        return receipt

    def server(self, *, reader=False):
        store = Store(self.path, read_only=True) if reader else self.store
        worker = None if reader else Worker(store, None, 0, offline=True, tracking_interval=0)
        server = InboxServer(0, store, worker, read_only_topic=1 if reader else None)
        self.addCleanup(run_server(server))
        return server

    def request(self, server, path, **form):
        with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as client:
            client.request("POST" if form else "GET", path, body=urlencode(form) if form else None,
                           headers={"Content-Type": "application/x-www-form-urlencoded"})
            with client.getresponse() as response:
                return response.status, response.read().decode()

    def snapshot(self, server):
        # Compare entire rows, including timestamps, queued state and frozen task reasons.
        with self.store.connection() as db:
            tables = {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                      for table in ("run", "checkpoint", "citation_run", "citation_task", "citation_schedule")}
        return dict(tables, worker=(server.worker.interval, server.worker.tracking_interval, server.worker.offline))

    @staticmethod
    def snapshot_receipt(snapshot):
        return {"rows": {key: len(rows) for key, rows in snapshot.items() if key != "worker"},
                "worker": dict(zip(("pubmed_interval", "tracking_interval", "offline"), snapshot["worker"])),
                "persisted_citation_schedule": snapshot["citation_schedule"],
                "sha256": hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()}

    def test_stdio_web_isolation_and_no_schedule_side_effects(self):
        owner = self.server()
        for topic_id, version in ((1, self.v1), (2, self.v2)):
            self.assertEqual(self.request(owner, "/seed", csrf=owner.token, topic=topic_id,
                                          version=version, **WEB_SEED)[0], 303)
        self.b.enqueue("backfill")
        self.b.schedule_tracking(86400, now=1_800_000_000)  # Existing cadence; not started by MCP.

        b_before = self.read(2)
        a_legacy, = self.read(1)["seeds"]
        self.assertEqual(a_legacy["doi"], WEB_SEED["doi"])
        self.assertIs(a_legacy["tracking"], False)
        before = self.snapshot(owner)
        code, b_page_before = self.request(owner, "/?topic=2")
        self.assertEqual(code, 200)
        owner.worker.wake.clear()
        error, registered = self.register()
        self.assertFalse(error, registered)
        # A retry in a fresh stdio process receives the same stable receipt.
        self.assertEqual(self.register(reason=" " + SAMPLE["reason"] + " "), (False, registered))
        after_register = self.snapshot(owner)
        self.assertEqual(after_register, before)
        seed_id = registered["seed_id"]
        seeds = self.read(1)["seeds"]
        legacy, sample = seeds
        self.assertEqual(legacy, a_legacy)
        self.assertEqual({field: sample[field] for field in SAMPLE}, SAMPLE)
        self.assertEqual((sample["id"], sample["url"], sample["tracking_reason"]),
                         (seed_id, "https://pubmed.ncbi.nlm.nih.gov/39530534/", ""))
        self.assertIs(sample["tracking"], False)
        code, page = self.request(owner, "/?topic=1")
        self.assertEqual(code, 200)
        self.assertIn("PMID 39530534", page)
        self.assertIn(SAMPLE["reason"], page)
        self.assertIn("定时更新未启用", page)
        self.assertIn("定期前向引文已暂停", page)
        self.assertNotIn("PMID 39530534", b_page_before)

        # The only collection here is an explicit, offline test-fixture action.
        fake = FakeCitations()
        fake.add(WEB_SEED["doi"], "europepmc", "forward", [{"records": (), "total": 0}])
        fake.add(SAMPLE["pmid"], "europepmc", "forward", [{"total": 1, "records": (
            record("europepmc", "MED:rr91", pmid="900000091", title="Synthetic citing work"),)}])
        run = self.a.enqueue_citation()
        collect_citations(self.a, fake, self.store.claim_citation(topic_id=1))
        work_id = self.store.work_id("900000091")
        self.a.decide(work_id, "included")
        before_tracking = self.snapshot(owner)
        _, relations_before = self.relations(work_id, seed_id)

        self.assertEqual(self.track(seed_id), (False, registered))
        self.assertEqual(self.register(), (False, registered))
        _, enabled = self.read(1)["seeds"]
        self.assertIs(enabled["tracking"], True)
        self.assertEqual(enabled["tracking_reason"], TRACK_REASON)
        self.assertIn("长期跟踪：" + TRACK_REASON, self.request(owner, "/?topic=1")[1])
        after_enable = self.snapshot(owner)
        self.assertEqual(after_enable, before_tracking)

        disable = dict(request_key="fixture-disable", tracking=False, tracking_reason="")
        self.assertEqual(self.track(seed_id, **disable), (False, registered))
        self.assertEqual(self.track(seed_id, **disable), (False, registered))
        self.assertEqual(self.track(seed_id), (False, registered))  # Late enable replay cannot restore it.
        self.assertEqual(self.register(), (False, registered))
        _, disabled = self.read(1)["seeds"]
        self.assertEqual(disabled, dict(enabled, tracking=False))
        _, relations_after = self.relations(work_id, seed_id)
        self.assertEqual(relations_before, relations_after)
        code, page = self.request(owner, "/?topic=1&arrival=citation")
        self.assertEqual(code, 200)
        self.assertIn("Synthetic citing work", page)
        self.assertIn("种子 39530534", page)
        self.assertIn("PMID 39530534", page)
        self.assertNotIn("长期跟踪：" + TRACK_REASON, page)
        self.assertIn("定时更新未启用", page)
        self.assertIn("定期前向引文已暂停", page)

        after_disable = self.snapshot(owner)
        self.assertEqual(after_disable, before_tracking)
        self.assertFalse(owner.worker.wake.is_set())
        self.assertEqual(self.read(2), b_before)
        # The owner-page B overview includes global counts that can legitimately change.
        code, b_page_after = self.request(owner, "/?topic=2")
        self.assertEqual(code, 200)
        self.assertNotIn("PMID 39530534", b_page_after)
        self.assertIn(WEB_SEED["title"], b_page_after)
        RECEIPTS["stdio_and_web"] = {
            "registered": registered,
            "read_before_tracking": sample, "read_enabled": enabled, "read_disabled": disabled,
            "other_topic_before_and_after": b_before,
            "paths": ["/?topic=1", "/?topic=2", "/?topic=1&arrival=citation"],
            "preserved_relation": {"run_id": run, "work_id": work_id, "decision": "included",
                                   "seed_id": seed_id, "source": "europepmc", "direction": "forward"},
            "snapshot_before_registration": self.snapshot_receipt(before),
            "snapshot_after_registration_and_retry": self.snapshot_receipt(after_register),
            "snapshot_after_explicit_synthetic_collection_before_tracking": self.snapshot_receipt(before_tracking),
            "snapshot_after_enable_and_registration_retry": self.snapshot_receipt(after_enable),
            "snapshot_after_disable_and_late_replays": self.snapshot_receipt(after_disable),
        }

    def relations(self, work_id, seed_id):
        _, _, papers, _, paths, _ = self.a.view("all")
        paper, = [paper for paper in papers if paper["id"] == work_id]
        self.assertEqual(paper["decision"], "included")
        relations = [row for row in paths[work_id] if row["kind"] == "citation"]
        self.assertEqual([(r["seed_id"], r["source"], r["direction"]) for r in relations],
                         [(seed_id, "europepmc", "forward")])
        return paper, relations

    def test_concurrent_replay_and_payload_conflicts(self):
        barrier = Barrier(4)

        def replay(_):
            barrier.wait(timeout=5)
            return self.register()

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(replay, range(4)))
        receipt = {"topic_id": 1, "version": self.v1, "seed_id": 1}
        self.assertEqual(results, [(False, receipt)] * 4)
        self.assertTrue(self.register(reason="changed selection")[0])
        self.assertTrue(self.register(request_key="different-key")[0])  # Duplicate PMID, not an upsert.
        self.assertTrue(self.track(1, request_key="fixture-register")[0])  # Same key, different operation.
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM seed_request").fetchone()[0], 1)
        seed, = self.read(1)["seeds"]
        self.assertEqual(seed["reason"], SAMPLE["reason"])
        self.assertIs(seed["tracking"], False)
        # A key is scoped by topic, not taken from an unrelated topic's namespace.
        self.assertFalse(self.register(topic_id=2, expected_version=self.v2)[0])
        RECEIPTS["concurrent_replay"] = {"identical_successes": len(results), "receipt": receipt,
                                         "conflicts_rejected": ["changed_payload", "duplicate_pmid", "changed_tool"]}

    def test_existing_web_seeds_permissions_and_expired_version(self):
        owner, reader = self.server(), self.server(reader=True)
        form = dict(topic=1, version=self.v1, **WEB_SEED)
        self.assertEqual(self.request(reader, "/seed", **form)[0], 403)
        self.assertEqual(self.request(reader, "/seed-tracking", **form)[0], 403)
        self.assertEqual(self.request(reader, "/mcp")[0], 404)
        self.assertEqual(self.request(owner, "/seed", **form)[0], 403)
        with self.assertRaisesRegex(ValueError, "locally authorized owner"):
            serve_mcp(Monitor(reader.store))
        self.assertEqual(self.read(1)["seeds"], [])

        self.assertEqual(self.request(owner, "/seed", csrf=owner.token, **form)[0], 303)
        old, = self.read(1)["seeds"]
        self.assertTrue(self.register(doi="https://doi.org/" + WEB_SEED["doi"].upper(), pmid="")[0])
        self.assertTrue(self.track(old["id"], topic_id=2, expected_version=self.v2)[0])
        self.assertTrue(self.track(old["id"], tracking=1)[0])
        self.assertTrue(self.track(old["id"], tracking_reason=" ")[0])
        self.assertTrue(self.register(topic_id=True)[0])
        self.assertTrue(self.register(expected_version=True)[0])
        self.assertTrue(self.register(pmid=39530534)[0])
        self.assertTrue(self.register(pmid="", doi="")[0])
        self.assertTrue(self.register(tracking=True)[0])  # Registration cannot decide tracking.
        error, receipt = self.track(old["id"])
        self.assertFalse(error, receipt)
        self.assertTrue(self.track(old["id"], tracking_reason="different")[0])
        self.assertEqual(self.request(owner, "/seed-tracking", csrf=owner.token, topic=1, version=self.v1,
                                      seed_id=old["id"], tracking=0, tracking_revision=1)[0], 303)
        self.assertEqual(self.track(old["id"]), (False, receipt))  # A later web decision also wins.
        old_after, = self.read(1)["seeds"]
        self.assertEqual(old_after, dict(old, tracking_reason=TRACK_REASON))

        v3 = self.a.save(dict(DEMO, name="Synthetic topic 1 revised"))
        copied = self.read(1)
        self.assertEqual(copied["version"], v3)
        current, = copied["seeds"]
        self.assertNotEqual(current["id"], old["id"])
        self.assertEqual(current, dict(old_after, id=current["id"], version=v3, created_at=current["created_at"]))
        stale_register = self.register()
        stale_tracking = self.track(current["id"], request_key="stale-fresh-key")
        stale_replay = self.track(old["id"])
        for error, body in (stale_register, stale_tracking, stale_replay):
            self.assertTrue(error)
            self.assertIn("版本", body["error"])
        self.assertTrue(self.track(old["id"], expected_version=v3, request_key="old-seed-id")[0])
        self.assertEqual(self.read(1), copied)
        self.assertEqual(dict(self.a.seeds(self.v1)[0]), dict(old_after, tracking=0, tracking_revision=2))
        self.assertEqual(self.read(2)["seeds"], [])
        RECEIPTS["compatibility_and_rejections"] = {
            "web_seed": old_after, "reader_post_status": 403, "reader_mcp_status": 404,
            "read_only_store_mcp": "rejected", "owner_post_without_token_status": 403,
            "cross_topic_seed_id": "rejected", "expired_version": [self.v1, v3],
            "expired_register": stale_register[1], "expired_tracking": stale_tracking[1],
            "expired_tracking_replay": stale_replay[1],
        }

    def test_receipt_failure_rolls_back_seed_and_tracking(self):
        def block_receipts():
            with self.store.connection(write=True) as db:
                db.execute("""CREATE TRIGGER rr91_injected_failure BEFORE INSERT ON seed_request
                              BEGIN SELECT RAISE(ABORT, 'Injected receipt failure'); END""")

        def unblock_receipts():
            with self.store.connection(write=True) as db:
                db.execute("DROP TRIGGER rr91_injected_failure")

        block_receipts()
        self.assertTrue(self.register()[0])
        self.assertEqual(self.read(1)["seeds"], [])
        unblock_receipts()
        error, receipt = self.register()
        self.assertFalse(error, receipt)
        seed_id = receipt["seed_id"]

        block_receipts()
        self.assertTrue(self.track(seed_id)[0])
        seed, = self.read(1)["seeds"]
        self.assertIs(seed["tracking"], False)
        self.assertEqual(seed["tracking_reason"], "")
        unblock_receipts()
        self.assertEqual(self.track(seed_id), (False, receipt))
        self.assertIs(self.read(1)["seeds"][0]["tracking"], True)
        RECEIPTS["receipt_failure"] = {"registration": "rolled_back_then_retried",
                                       "tracking": "rolled_back_then_retried"}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path, required=True)
    options = parser.parse_args()
    result = unittest.main(argv=[sys.argv[0], "-v"], exit=False).result
    options.receipt.write_text(json.dumps({
        "issue": 91, "completed_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "environment": f"{platform.system()} {platform.machine()} / isolated temporary SQLite / loopback HTTP",
        "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
        "tests_run": result.testsRun, "passed": result.wasSuccessful(),
        "failures": [str(test) for test, _ in result.failures + result.errors],
        "cases": RECEIPTS,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sys.exit(not result.wasSuccessful())
