"""Exercise the single-topic reader and the owner with an isolated synthetic inbox."""

import json
import re
import shutil
import sqlite3
import subprocess
import sys
import unittest
import zipfile
from contextlib import closing
from datetime import UTC, date, datetime
from http.client import HTTPConnection
from io import BytesIO
from pathlib import Path
from select import select
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit

from .__main__ import InboxServer
from .citations import CitationError
from .maintenance import verify_migration_facts
from .standards_web import STANDARDS_PAGES
from .store import SCHEMA_VERSION, Store
from .test_citations import FakeCitations, record
from .test_inbox import Provider
from .test_zotero import PDF, FixtureLibrary, LoopbackAPI, run_server
from .worker import Worker, collect, collect_citations
from .zotero import ZoteroSync

SHARED = "900000012"
PRIVATE = {1: "900000011", 2: "900000013"}
UNKNOWN = 99999
ALIAS = 901
PEER_DOI = "10.1000/fixture-private-b"


class ReadScopeTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "synthetic inbox #60.sqlite3"
        self.store = Store(self.path)
        self.runs, self.failed, self.citations, self.versions = {}, {}, {}, {}
        for topic_id, pmid in PRIVATE.items():
            topic = self.store.for_topic(topic_id)
            self.versions[topic_id] = topic.save({
                "name": f"Fixture topic {topic_id}", "scope": f"fixture-scope-{topic_id}",
                "criteria": f"fixture-criteria-{topic_id}", "query": f"fixture-query-{topic_id}[tiab]",
                "start": "2025-01-01", "end": "2025-01-02",
            })
            provider = Provider(2)
            provider.ids = [pmid, SHARED]
            self.runs[topic_id] = topic.enqueue("backfill")
            collect(self.store, provider, self.store.claim())
            self.failed[topic_id] = topic.enqueue("incremental", today=date(2025, 1, 4))
            collect_job = self.store.claim()
            self.store.fail(collect_job["id"], f"fixture-run-error-{topic_id}")
            seed = f"91000000{topic_id}"
            topic.add_seed({"pmid": seed, "title": f"fixture-seed-{topic_id}",
                            "direction": f"fixture-direction-{topic_id}", "reason": f"fixture-seed-reason-{topic_id}"})
            citations = FakeCitations()
            shared = record("europepmc", "MED:" + SHARED, pmid=SHARED, title=f"Synthetic article {SHARED}")
            citations.add(seed, "europepmc", "forward", [{"records": [shared], "total": 1}])
            citations.failures[("openalex", seed, "backward")] = CitationError(f"fixture-citation-error-{topic_id}")
            self.citations[topic_id] = topic.enqueue_citation()
            collect_citations(self.store, citations, self.store.claim_citation())
            topic.revise_triage(self.store.work_id(SHARED), self.versions[topic_id], "background",
                                f"fixture-triage-reason-{topic_id}")

        self.shared = self.store.work_id(SHARED)
        self.private = {topic_id: self.store.work_id(pmid) for topic_id, pmid in PRIVATE.items()}
        self.store.decide(self.shared, "included")
        self.store.for_topic(2).decide(self.shared, "skipped")
        self.store.for_topic(2).decide(self.private[2], "included")
        with self.store.connection(write=True) as db:
            db.execute("INSERT INTO work_alias(old_id,work_id) VALUES (?,?)", (ALIAS, self.shared))
            db.executemany("INSERT INTO topic_selection(topic_id,work_id) VALUES (?,?)", self.private.items())

    def snapshot(self):
        with self.store.connection() as db:
            return tuple(db.iterdump())

    def command(self, *options, path=None):
        return [sys.executable, "-m", "inbox", "--db", str(path or self.path), "--port", "0", *options]

    def launch(self, *options, cwd=None):
        process = subprocess.Popen(self.command(*options), cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        def close():
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            process.stdout.close()

        self.addCleanup(close)
        self.assertTrue(select([process.stdout], [], [], 5)[0], "Inbox did not announce its port")
        line = process.stdout.readline().decode().strip()
        self.assertTrue(line.startswith("Research Radar: http://127.0.0.1:"), line)
        return urlsplit(line.removeprefix("Research Radar: ")).port

    def request(self, port, path, *, data=None, headers=None):
        with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
            connection.request("GET" if data is None else "POST", path, body=data, headers=headers or {})
            with connection.getresponse() as response:
                return response.status, response.headers, response.read()

    def html(self, port, path):
        status, _, body = self.request(port, path)
        self.assertEqual(status, 200, (path, body))
        return body.decode()

    def unavailable(self, port, *paths):
        for path in paths:
            with self.subTest(path=path):
                status, headers, body = self.request(port, path)
                self.assertEqual((status, body), (404, "当前不可用。".encode()))
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertEqual(headers.get_content_type(), "text/plain")
                self.assertIsNone(headers["Location"])
                self.assertIsNone(headers["Retry-After"])

    @staticmethod
    def works(page):
        return set(map(int, re.findall(r'id="work-(\d+)"', page)))

    def receipt(self, port, run_id, *, citation=True):
        path = f"/?citation_run={run_id}" if citation else "/?scope=history"
        prefix = "citation-run" if citation else "run"
        page = self.html(port, path)
        return page.split(f'<li id="{prefix}-{run_id}">', 1)[1].split('\n          </li>', 1)[0]

    @staticmethod
    def publish(topic, *records, scheduled_at=None):
        client = FakeCitations()
        seed = f"91000000{topic.topic_id}"
        for source in ("europepmc", "openalex"):
            hits = [entry for entry in records if entry.source == source]
            client.add(seed, source, "forward", [{"records": hits, "total": len(hits)}])
        if scheduled_at:
            with topic.connection(write=True) as db:
                version = topic.topic(db)
                seeds = db.execute("SELECT * FROM seed WHERE version=?", (version["version"],)).fetchall()
                run_id = topic._enqueue_citation(db, version, seeds, scheduled_at=scheduled_at)
        else:
            run_id = topic.enqueue_citation()
        collect_citations(topic, client, topic.claim_citation(topic_id=topic.topic_id))
        return run_id

    def test_reader_scope_at_startup_and_missing_database(self):
        missing = self.path.parent / "missing" / "missing.sqlite3"
        old = self.path.parent / "old.sqlite3"
        with closing(sqlite3.connect(old)) as db:
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION - 1}")
        before = old.read_bytes()
        for path, options in (
            (missing, ["--read-only-topic", "1"]),
            (old, ["--read-only-topic", "2"]),
            (self.path, ["--read-only-topic", "3"]),
            (self.path, ["--read-only-topic", "1", "--demo"]),
            (self.path, ["--read-only-topic", "1", "--interval-seconds", "10"]),
            (self.path, ["--read-only-topic", "1", "--model-url", "http://127.0.0.1:1", "--model-name", "fixture"]),
            (self.path, ["--read-only-topic", "2", "--zotero", "write"]),
        ):
            with self.subTest(options=options, path=path):
                result = subprocess.run(self.command(*options, path=path), capture_output=True, timeout=5)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, b"")
        self.assertFalse(missing.parent.exists())
        self.assertEqual(old.read_bytes(), before)
        with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
            with Store(self.path, read_only=True).connection(write=True) as db:
                db.execute("DELETE FROM topic_work")

    def test_readers_view_one_topic_and_cannot_write(self):
        routes = (
            "/topic", "/demo", "/backfill", "/incremental", "/retry", "/seed", "/seed-tracking", "/citations",
            "/citation-retry", "/decision", "/zotero-sync", "/zotero-fetch", "/triage", "/triage-retry",
            "/classification", "/recommendation-action", "/unknown-write",
        )
        queued = self.store.for_topic(2).enqueue("backfill")
        before = self.snapshot()
        for topic_id, pmid in PRIVATE.items():
            peer = 3 - topic_id
            port = self.launch("--offline", "--read-only-topic", str(topic_id))
            own_work = self.private[topic_id]
            for path in ("/", f"/?topic={topic_id}", "/?scope=history"):
                with self.subTest(topic=topic_id, path=path):
                    page = self.html(port, path)
                    self.assertIn("只读收件箱", page)
                    self.assertIn("课题唯一书目 2", page)
                    self.assertIn("相关推荐 · 人工选入", page)
                    self.assertEqual(set(re.findall(r'id="work-(\d+)"', page)), {str(own_work), str(self.shared)})
                    self.assertEqual(page.count('class="paper"'), 2)
                    for item in (f"Fixture topic {topic_id}", pmid, f"fixture-query-{topic_id}",
                                 f"fixture-criteria-{topic_id}", f"fixture-scope-{topic_id}", f"fixture-seed-{topic_id}",
                                 f"fixture-run-error-{topic_id}", f"fixture-citation-error-{topic_id}",
                                 f"fixture-triage-reason-{topic_id}", f'id="run-{self.runs[topic_id]}"',
                                 f'id="citation-run-{self.citations[topic_id]}"'):
                        self.assertIn(item, page)
                    for item in (f"Fixture topic {peer}", PRIVATE[peer], f"fixture-query-{peer}",
                                 f"fixture-seed-{peer}", f"fixture-triage-reason-{peer}", f"fixture-run-error-{peer}",
                                 f"fixture-citation-error-{peer}", f'id="run-{self.runs[peer]}"',
                                 f'id="citation-run-{self.citations[peer]}"', 'method="post"', 'name="csrf"',
                                 'href="/recommendations"', 'href="/monitoring"'):
                        self.assertNotIn(item, page)
                    self.assertEqual(f'id="run-{queued}"' in page, topic_id == 2)
                    metrics = re.findall(r"<td><a [^>]+>(\d+)</a></td>", page)
                    self.assertEqual(len(metrics), 5)
                    for count, query in zip(metrics, ("arrival=period", "filter=pending", "filter=included",
                                                      "filter=skipped", "filter=all")):
                        detail = self.html(port, f"/?scope=history&{query}")
                        self.assertEqual(detail.count('class="paper"'), int(count))
            decision = "included" if topic_id == 1 else "skipped"
            opposite = "skipped" if topic_id == 1 else "included"
            self.assertIn(f'id="work-{self.shared}"', self.html(port, f"/?filter={decision}"))
            self.assertNotIn(f'id="work-{self.shared}"', self.html(port, f"/?filter={opposite}"))
            catalog = self.html(port, "/catalog")
            self.assertIn("课题唯一书目 2", catalog)
            self.assertIn("全量 2", catalog)
            self.assertEqual(catalog.count(f'id="work-{self.shared}"'), 1)
            self.assertEqual(catalog.count(">收件箱条目</a>"), 2)
            self.assertIn(pmid, catalog)
            self.assertNotIn(PRIVATE[peer], catalog)
            self.assertNotIn('method="post"', catalog)
            detail = self.html(port, f"/?citation_run={self.citations[topic_id]}")
            self.assertIn("<details open><summary>本轮候选明细（1 篇）", detail)
            self.assertNotIn(PRIVATE[peer], detail)
            for route in ("/style.css", *STANDARDS_PAGES):
                self.assertEqual(self.request(port, route)[0], 200)
            self.unavailable(port, f"/?topic={peer}", "/?topic=3", "/?topic=",
                             f"/?topic={topic_id}&topic={peer}", f"/catalog?topic={peer}", "/recommendations",
                             "/monitoring", "/monitoring/zotero", "/unknown", f"/?citation_run={self.citations[peer]}",
                             f"/?citation_run={UNKNOWN}", "/?citation_run=9223372036854775808",
                             f"/fulltext/{self.shared}", f"/fulltext/{self.private[peer]}", f"/fulltext/{UNKNOWN}",
                             f"/zotero-item/{self.shared}", f"/zotero-item/{self.private[peer]}", f"/zotero-item/{UNKNOWN}")
            fields = urlencode({"csrf": "foreign-token", "topic": topic_id, "version": self.versions[topic_id],
                                "work": self.shared, "decision": opposite, "run_id": self.failed[topic_id]})
            for path in routes:
                status, _, body = self.request(port, path, data=fields,
                                               headers={"Content-Type": "application/x-www-form-urlencoded"})
                self.assertEqual((status, body), (403, "只读收件箱禁止写入。".encode()), path)
            self.assertEqual(self.request(port, "/decision", data=b"malformed")[0], 403)
            self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.path.with_suffix(".sqlite3.lock").exists())

    def test_owner_switches_and_writes_independent_decisions(self):
        owner = self.launch("--offline")
        # A reader can open the same database while the owner holds the writer lock.
        reader = self.launch("--offline", "--read-only-topic", "2")
        a = self.html(owner, "/")
        b = self.html(owner, "/?topic=2")
        for page in (a, b):
            self.assertIn("A · Fixture topic 1", page)
            self.assertIn("B · Fixture topic 2", page)
            self.assertIn("全局唯一书目 3", page)
        self.assertIn(f'id="work-{self.private[1]}"', a)
        self.assertNotIn(f'id="work-{self.private[2]}"', a)
        self.assertIn(f'id="work-{self.private[2]}"', b)
        self.assertNotIn(f'id="work-{self.private[1]}"', b)
        self.assertIn(f'id="work-{self.shared}"', self.html(owner, "/?filter=included"))
        self.assertIn(f'id="work-{self.shared}"', self.html(owner, "/?topic=2&filter=skipped"))
        catalog = self.html(owner, "/catalog")
        self.assertEqual(catalog.count('class="paper"'), 3)
        self.assertEqual(catalog.count(f'id="work-{self.shared}"'), 1)
        self.assertIn(f'scope=history#work-{self.shared}', catalog)
        self.assertIn(f'topic=2&amp;scope=history#work-{self.shared}', catalog)
        for path in ("/recommendations", "/monitoring", "/monitoring/zotero"):
            self.assertEqual(self.request(owner, path)[0], 200)
        csrf = re.search(r'name="csrf" value="([^"]+)"', b)[1]
        fields = urlencode({"csrf": csrf, "topic": 2, "work": self.shared, "decision": "pending"})
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        before = self.snapshot()
        self.assertEqual(self.request(reader, "/decision", data=fields, headers=headers)[0], 403)
        self.assertEqual(self.snapshot(), before)
        status, response, _ = self.request(owner, "/decision", data=fields, headers=headers)
        self.assertEqual(status, 303)
        self.assertIn("topic=2", response["Location"])
        self.assertIn(f'id="work-{self.shared}"', self.html(owner, "/?topic=2&filter=pending"))
        self.assertIn(f'id="work-{self.shared}"', self.html(reader, "/?filter=pending"))
        self.assertIn(f'id="work-{self.shared}"', self.html(owner, "/?filter=included"))
        self.assertEqual(self.store.view("all")[1], {"included": 1, "pending": 1})
        self.assertEqual(self.store.for_topic(2).view("all")[1], {"included": 1, "pending": 1})

    def test_citation_conflicts_do_not_grant_reader_access(self):
        self.check_citation_conflicts(upgrade=False)

    def test_legacy_citation_conflicts_recover_only_confirmed_paths(self):
        self.check_citation_conflicts(upgrade=True)

    def check_citation_conflicts(self, *, upgrade):
        a, b = self.store, self.store.for_topic(2)
        private_a, private_b = self.private[1], self.private[2]

        peer = record("europepmc", "MED:" + PRIVATE[2], pmid=PRIVATE[2], doi=PEER_DOI,
                      title=f"Synthetic article {PRIVATE[2]}")
        self.publish(b, peer)
        with a.connection(write=True) as db:
            version = dict(a.topic(db))
            db.execute("DELETE FROM topic_selection WHERE topic_id=1 AND work_id=?", (private_a,))
        a.save(dict(version, scope="fixture-revised-scope-a"))

        # The verified and conflicting hits for the shared work have the same
        # task key. Europe PMC reports three records while OpenAlex only has a conflict.
        conflict_run = self.publish(
            a,
            record("europepmc", "MED:010", pmid=SHARED),
            record("europepmc", "MED:020", pmid=PRIVATE[1], doi=PEER_DOI),
            record("europepmc", "MED:030", pmid=SHARED, doi=PEER_DOI),
            record("openalex", "W901", pmid=SHARED, doi=PEER_DOI),
            scheduled_at="2026-01-01T00:00:00+00:00",
        )
        replay_run = self.publish(a, record("europepmc", "MED:020"))
        a.decide(private_b, "included")  # Original owner decision on a candidate awaiting review.
        with a.connection(write=True) as db:
            db.executemany("UPDATE citation_task SET finished_at=? WHERE run_id=? AND source=?",
                           (("2001-02-03 04:05:06", conflict_run, "europepmc"),
                            ("2000-02-03 04:05:06", conflict_run, "openalex")))

        def raw_facts(db):
            return {
                "paths": db.execute("SELECT run_id,work_id,seed_id,source,direction FROM citation_path ORDER BY 1,2,3,4,5").fetchall(),
                **{table: db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                   for table in ("citation_staging", "citation_run", "citation_task", "identity_conflict",
                                 "topic_work", "reading_event")},
            }

        with a.connection(write=True) as db:
            original = raw_facts(db)
            if upgrade:
                db.execute("DROP VIEW reader_intake")
                db.execute("DROP VIEW reader_topic_work")
                db.execute("DROP VIEW reader_citation_path")
                db.execute("ALTER TABLE citation_path DROP COLUMN confirmed")
                db.execute("PRAGMA user_version=25")
        if upgrade:
            self.store = Store(self.path)
        with self.store.connection() as db:
            self.assertEqual(raw_facts(db), original)
            got = db.execute("""SELECT work_id,source,confirmed FROM citation_path
                                WHERE run_id=? ORDER BY work_id,source""", (conflict_run,)).fetchall()
            self.assertEqual(list(map(tuple, got)), [(private_a, "europepmc", 0), (self.shared, "europepmc", 1),
                                                     (self.shared, "openalex", 0), (private_b, "europepmc", 0),
                                                     (private_b, "openalex", 0)])
            self.assertEqual(db.execute("SELECT confirmed FROM citation_path WHERE run_id=?",
                                        (replay_run,)).fetchone()[0], 0)

        owner = self.launch("--offline")
        reader = self.launch("--offline", "--read-only-topic", "1")
        other_reader = self.launch("--offline", "--read-only-topic", "2")
        before = self.snapshot()

        current = self.html(reader, "/")
        self.assertEqual(self.works(current), {self.shared})
        self.assertIn("课题唯一书目 2", current)
        self.assertIn("首次入题 2001-02-03 04:05:06 UTC", current)
        historic = self.html(reader, "/?scope=history")
        catalog = self.html(reader, "/catalog")
        self.assertEqual(self.works(historic), {private_a, self.shared})
        self.assertEqual(self.works(catalog), {private_a, self.shared})
        for page in (current, historic, catalog):
            for marker in (PRIVATE[2], PEER_DOI, "2000-02-03 04:05:06"):
                self.assertNotIn(marker, page)
        for count, query in zip(re.findall(r"<td><a [^>]+>(\d+)</a></td>", current),
                                ("arrival=period", "filter=pending", "filter=included", "filter=skipped", "filter=all"),
                                strict=True):
            self.assertEqual(len(self.works(self.html(reader, f"/?scope=history&{query}"))), int(count))
        self.assertEqual(self.works(self.html(reader, "/?scope=history&filter=included")), {self.shared})
        self.assertEqual(self.works(self.html(other_reader, "/?filter=included")), {private_b})
        self.assertEqual(self.works(self.html(other_reader, "/?filter=skipped")), {self.shared})
        self.assertEqual(self.works(self.html(other_reader, "/catalog")), {private_b, self.shared})
        self.unavailable(other_reader, f"/?citation_run={conflict_run}", f"/?citation_run={UNKNOWN}")

        receipt = self.receipt(reader, conflict_run)
        self.assertIn("已观察去重候选 1 篇", receipt)
        self.assertIn("本轮候选明细（1 篇）", receipt)
        self.assertIn(f"#work-{self.shared}", receipt)
        self.assertIn("3 / 1", receipt)
        self.assertIn("1 / 0", receipt)
        self.assertNotIn("OpenAlex ·", current)
        for text in (f"#work-{private_b}", f"#work-{private_a}", PRIVATE[2], PEER_DOI, "身份冲突", "轮次结束时"):
            self.assertNotIn(text, receipt)
        self.assertIn("已观察去重候选 0 篇", self.receipt(reader, replay_run))
        self.assertEqual(self.snapshot(), before)
        owner_receipt = self.receipt(owner, conflict_run)
        self.assertIn("已观察去重候选 3 篇", owner_receipt)
        self.assertIn("身份冲突 2", owner_receipt)
        self.assertIn(f"#work-{private_b}", owner_receipt)
        self.assertIn(PEER_DOI, self.html(owner, "/?scope=history"))

        # Even with the public bibliography identity verified and a valid saved
        # binding, the owner's A decision cannot replace evidence of A membership.
        library, ports, library_url = self.zotero_fixture()
        with self.store.connection(write=True) as db:
            db.execute("UPDATE work SET identity='resolved' WHERE id=?", (private_b,))
            db.execute("UPDATE zotero_sync SET doi=? WHERE work_id=?", (PEER_DOI, private_b))
        with library.lock:
            item = library.items["BPRIV222"]
            item["data"]["DOI"] = PEER_DOI
        before = self.snapshot()
        calls = library.calls[:]
        self.unavailable(ports[1], *(f"/{route}/{work}" for route in ("fulltext", "zotero-item")
                                     for work in (private_b, UNKNOWN)))
        self.assertEqual(library.calls, calls)
        status, headers, _ = self.request(ports[2], f"/zotero-item/{private_b}")
        self.assertEqual((status, headers["Location"]), (303, f"{library_url}/items/BPRIV222"))
        self.assertEqual(self.snapshot(), before)

        verified_run = self.publish(self.store, peer)
        self.assertEqual(self.works(self.html(reader, "/?filter=included")), {private_b, self.shared})
        self.assertIn(f"#work-{private_b}", self.receipt(reader, verified_run))
        self.assertNotIn(f"#work-{private_b}", self.receipt(reader, conflict_run))

    def test_v25_and_v26_recover_evidence_without_promoting_replayed_identifiers(self):
        v25 = "a90362718abd2b0bfe1486df9d19f3a492cfda800a7a2c39685b7301d2a8b6be"
        v26 = "334c1dbda004bdf3d2f1f6e43740e711a348288323b70c096271937a79c742c0"
        archives = {}
        git = shutil.which("git")
        root = Path(__file__).resolve().parents[1]
        if not git or not (root / ".git").exists():
            self.skipTest("Git history is required to run the historical implementations")
        for number, revision in ((25, v25), (26, v26)):
            result = subprocess.run([git, "archive", "--format=zip", revision, "inbox", "research/m0/collection"],
                                    cwd=root, capture_output=True, timeout=10)
            if result.returncode and b"not a valid object" in result.stderr:
                self.skipTest(f"Historical commit {revision} is unavailable")
            self.assertEqual(result.returncode, 0, result.stderr)
            archives[number] = root_path = self.path.parent / f"v{number}-code"
            root_path.mkdir()
            with zipfile.ZipFile(BytesIO(result.stdout)) as files:
                files.extractall(root_path)

        # Use the original writer and normal worker publication for every v25
        # fact, including the DOI v25 mistakenly learnt through a disputed key.
        v25_db = self.path.parent / "v25-built.sqlite3"
        build = """
import json
import sqlite3
import sys
from inbox.test_read_scope import PRIVATE, ReadScopeTest
from inbox.test_citations import FakeCitations, record
from inbox.worker import collect_citations

case = ReadScopeTest()
case.setUp()
try:
    a, b = case.store, case.store.for_topic(2)

    def publish(topic, *hits):
        client = FakeCitations()
        client.add(f"91000000{topic.topic_id}", hits[0].source, "forward",
                   [{"records": hits, "total": len(hits)}])
        run_id = topic.enqueue_citation()
        collect_citations(topic, client, topic.claim_citation(topic_id=topic.topic_id))
        return run_id

    own_doi = "10.1000/fixture-own-a"
    poison = "10.1000/fixture-poison"
    publish(a, record("europepmc", "MED:OWN", pmid=PRIVATE[1], doi=own_doi))
    publish(b, record("openalex", "W201", pmid=PRIVATE[2]))
    conflict = publish(a, record("openalex", "W202", pmid=PRIVATE[2], doi=own_doi))
    replay = publish(a, record("openalex", "W202", doi=poison))
    propagated = publish(a, record("openalex", "W203", doi=poison))
    source_only = publish(a, record("openalex", "W203"))
    a.decide(case.private[2], "included")
    with a.connection() as db, sqlite3.connect(sys.argv[1]) as output:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 25
        assert db.execute("SELECT work_id FROM identifier WHERE kind='doi' AND value=?",
                          (poison,)).fetchone()[0] == case.private[2]
        db.backup(output)
    print(json.dumps([conflict, replay, propagated, source_only]))
finally:
    case.doCleanups()
"""
        result = subprocess.run([sys.executable, "-c", build, str(v25_db)], cwd=archives[25],
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        unsafe_runs = json.loads(result.stdout)
        v26_db = self.path.parent / "v26-from-v25.sqlite3"
        shutil.copyfile(v25_db, v26_db)
        result = subprocess.run(
            [sys.executable, "-c", "from inbox.store import Store; import sys; Store(sys.argv[1])", str(v26_db)],
            cwd=archives[26], capture_output=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

        for number, original in ((25, v25_db), (26, v26_db)):
            with self.subTest(source_version=number):
                self.path = original
                before_upgrade = self.launch("--offline", "--read-only-topic", "1", cwd=archives[number])
                self.assertIn(PRIVATE[2], self.html(before_upgrade, "/catalog"))
                self.assertIn(f"#work-{self.private[2]}", self.receipt(before_upgrade, unsafe_runs[1]))
                self.path = self.path.parent / f"upgraded-from-{number}.sqlite3"
                with closing(sqlite3.connect(original)) as source, closing(sqlite3.connect(self.path)) as target:
                    source.row_factory = sqlite3.Row
                    source.backup(target)
                    self.store = Store(self.path)
                    with self.store.connection() as upgraded:
                        verify_migration_facts(source, upgraded)
                        self.assertEqual(upgraded.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                        self.assertEqual(upgraded.execute("PRAGMA foreign_key_check").fetchall(), [])
                reader = self.launch("--offline", "--read-only-topic", "1")
                owner = self.launch("--offline")
                for path in ("/", "/?scope=history", "/?scope=history&filter=included", "/catalog"):
                    self.assertNotIn(self.private[2], self.works(self.html(reader, path)))
                self.assertIn("课题唯一书目 2", self.html(reader, "/"))
                for run in unsafe_runs:
                    self.assertNotIn(f"#work-{self.private[2]}", self.receipt(reader, run))
                    self.assertIn(f"#work-{self.private[2]}", self.receipt(owner, run))
                self.assertIn(self.private[2], self.works(self.html(owner, "/?filter=included")))

                library, ports, library_url = self.zotero_fixture()
                with self.store.connection(write=True) as db:
                    db.execute("UPDATE work SET identity='resolved' WHERE id=?", (self.private[2],))
                    db.execute("UPDATE zotero_sync SET doi=? WHERE work_id=?",
                               ("10.1000/fixture-poison", self.private[2]))
                with library.lock:
                    library.items["BPRIV222"]["data"]["DOI"] = "10.1000/fixture-poison"
                calls = library.calls[:]
                self.unavailable(ports[1], *(f"/{route}/{work}" for route in ("fulltext", "zotero-item")
                                             for work in (self.private[2], UNKNOWN)))
                self.assertEqual(library.calls, calls)
                self.assertEqual(self.request(ports[2], f"/zotero-item/{self.private[2]}")[1]["Location"],
                                 f"{library_url}/items/BPRIV222")
                again = self.publish(self.store, record("openalex", "W204", doi="10.1000/fixture-poison"))
                self.assertIn("已观察去重候选 0 篇", self.receipt(reader, again))
                verified = self.publish(self.store, record("openalex", "W201"))
                self.assertIn(f"#work-{self.private[2]}", self.receipt(reader, verified))
                self.assertIn(self.private[2], self.works(self.html(reader, "/catalog")))
                self.assertIn(self.private[2], self.works(self.html(reader, "/?scope=history")))
                self.assertNotIn(f"#work-{self.private[2]}", self.receipt(reader, unsafe_runs[1]))
                self.assertEqual(self.request(ports[1], f"/zotero-item/{self.private[2]}")[0], 303)
                if shutil.which("pdfinfo"):
                    self.assertEqual(self.request(ports[1], f"/fulltext/{self.private[2]}")[2], PDF)

    def test_verified_source_keys_survive_unrelated_conflicts_and_qualify_only_future_paths(self):
        a, b = self.store, self.store.for_topic(2)
        doi_a = "10.1000/fixture-own-a"
        self.publish(a, record("europepmc", "MED:OWN", pmid=PRIVATE[1], doi=doi_a))
        self.publish(b, record("openalex", "W301", pmid=PRIVATE[2]))
        with a.connection() as db:
            version = dict(a.topic(db))
        a.save(dict(version, scope="fixture-revised-source"))
        conflict = self.publish(a, record("openalex", "W302", pmid=PRIVATE[2], doi=doi_a))
        pending = self.publish(a, record("openalex", "W302"))
        reader = self.launch("--offline", "--read-only-topic", "1")
        self.assertNotIn(self.private[2], self.works(self.html(reader, "/?scope=history")))
        for run in (pending, conflict):
            self.assertNotIn(f"#work-{self.private[2]}", self.receipt(reader, run))
        independent = self.publish(a, record("openalex", "W301"))
        self.assertIn(f"#work-{self.private[2]}", self.receipt(reader, independent))
        self.assertIn(self.private[2], self.works(self.html(reader, "/")))
        a.save(dict(version, scope="fixture-revised-confirmation"))
        verified = self.publish(a, record("openalex", "W302", pmid=PRIVATE[2]))
        replayed = self.publish(a, record("openalex", "W302"))
        for run in (verified, replayed):
            self.assertIn(f"#work-{self.private[2]}", self.receipt(reader, run))
        for run in (pending, conflict):
            self.assertNotIn(f"#work-{self.private[2]}", self.receipt(reader, run))
        self.assertIn(self.private[2], self.works(self.html(reader, "/")))
        self.assertIn(self.private[2], self.works(self.html(reader, "/?scope=history")))
        self.publish(a, record("openalex", "W302", pmid=PRIVATE[2], doi=doi_a))
        disputed_again = self.publish(a, record("openalex", "W302"))
        self.assertNotIn(f"#work-{self.private[2]}", self.receipt(reader, disputed_again))
        self.assertIn(f"#work-{self.private[2]}", self.receipt(reader, verified))
        other = self.launch("--offline", "--read-only-topic", "2")
        self.assertEqual(self.works(self.html(other, "/catalog")), {self.private[2], self.shared})
        owner = self.launch("--offline")
        self.assertIn(f"#work-{self.private[2]}", self.receipt(owner, conflict))
        self.assertIn(f"#work-{self.private[2]}", self.receipt(owner, pending))
        self.assertEqual(self.html(owner, "/catalog").count(f'id="work-{self.private[2]}"'), 1)

    def test_complete_disputed_task_preserves_earlier_reader_baseline(self):
        reader = self.launch("--offline", "--read-only-topic", "1")
        baseline = self.citations[1]
        before = self.receipt(reader, baseline)
        self.assertIn("基线 1 条关系", before)
        doi_a = "10.1000/fixture-own-a"
        self.publish(self.store, record("openalex", "W309", pmid=PRIVATE[1], doi=doi_a))
        disputed = self.publish(self.store, record("europepmc", "MED:DISPUTED", pmid=PRIVATE[2], doi=doi_a))
        self.assertEqual(self.receipt(reader, baseline), before)
        receipt = self.receipt(reader, disputed)
        self.assertIn("已观察去重候选 0 篇", receipt)
        self.assertIn(f"#citation-run-{baseline}", receipt)
        self.assertRegex(receipt, r'(?s)Europe PMC</td>\s*<td>前向引用</td>.*?完成.*?1 / 0.*?<td>1</td>')
        owner = self.launch("--offline")
        self.assertIn("已观察去重候选 2 篇", self.receipt(owner, disputed))

    def test_pubmed_receipt_and_reader_first_intake_use_same_verified_history(self):
        a = self.store
        doi_a = "10.1000/fixture-own-a"
        self.publish(a, record("openalex", "W401", pmid=PRIVATE[1], doi=doi_a))
        contested = self.publish(a, record("openalex", "W402", pmid=PRIVATE[2], doi=doi_a))
        manual_pmid = "900000019"
        manual = self.publish(a, record("openalex", "W403", pmid=manual_pmid))
        manual_work = a.work_id(manual_pmid)
        day = datetime.now(UTC).date()
        stamp = f"{day} 04:05:06"
        # Give the two verified sources the same timestamp. Committed publication
        # order distinguishes the true first manual citation from its PubMed repeat.
        with a.connection(write=True) as db:
            db.execute("UPDATE citation_task SET finished_at=? WHERE run_id=?",
                       ("2001-02-03 04:05:06", contested))
            db.execute("UPDATE citation_task SET finished_at=? WHERE run_id=?", (stamp, manual))
            db.execute("UPDATE run SET finished_at=? WHERE id=?", ("2001-02-01 04:05:06", self.runs[1]))

        reader = self.launch("--offline", "--read-only-topic", "1")
        owner = self.launch("--offline")
        period = "/?scope=history&arrival=period"
        topic_filter = "/?scope=history&arrival=topic"
        self.assertIn(manual_work, self.works(self.html(reader, period)))
        self.assertNotIn(self.private[2], self.works(self.html(reader, period)))

        provider = Provider(2)
        provider.ids = [PRIVATE[2], manual_pmid]
        pubmed = a.enqueue("backfill")
        collect(a, provider, a.claim())
        with a.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at=? WHERE id=?", (stamp, pubmed))
        again = a.enqueue("backfill")
        collect(a, provider, a.claim())
        with a.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at=? WHERE id=?", (stamp, again))
            db.execute("UPDATE topic_selection SET selected_at=?", ("2001-02-02 04:05:06",))

        self.assertEqual(self.works(self.html(reader, period)), {self.private[2], manual_work})
        self.assertIn(self.private[2], self.works(self.html(reader, topic_filter)))
        self.assertIn(self.private[2], self.works(self.html(reader, "/?arrival=topic")))
        self.assertNotIn(manual_work, self.works(self.html(reader, topic_filter)))
        current = self.html(reader, "/")
        new_count = re.search(r'<td><a [^>]+arrival=period[^>]*>(\d+)</a></td>', current)
        self.assertEqual(new_count[1], "2")
        peer = current.split(f'id="work-{self.private[2]}"', 1)[1].split("</li>", 1)[0]
        self.assertIn(f"首次入题 {stamp} UTC", peer)
        self.assertIn('<p class="path">PubMed 检索', peer)
        self.assertNotIn(f"轮次 {contested} ·", peer)
        for port, expected in ((reader, 1), (owner, 0)):
            self.assertIn(f"命中 2 · 新增 {expected}", self.receipt(port, pubmed, citation=False))
            self.assertIn("命中 2 · 新增 0", self.receipt(port, again, citation=False))
        self.assertIn("本轮首次入题", self.receipt(reader, manual))
        self.assertNotIn(f"#work-{self.private[2]}", self.receipt(reader, contested))
        repeat = self.publish(a, record("openalex", "W403"))
        self.assertIn("原已在课题", self.receipt(reader, repeat))
        self.assertIn("首次入题 0 篇", self.receipt(reader, repeat))

        # A legacy same-second tie across channels has a known date with no
        # recoverable first channel or receipt attribution.
        with a.connection(write=True) as db:
            db.execute("UPDATE citation_task SET publication_order=NULL WHERE run_id=?", (manual,))
            db.execute("UPDATE run SET publication_order=NULL WHERE id IN (?,?)", (pubmed, again))
        self.assertIn(manual_work, self.works(self.html(reader, period)))
        self.assertNotIn(manual_work, self.works(self.html(reader, topic_filter)))
        self.assertIn("本轮是否首次入题未知", self.receipt(reader, manual))
        self.assertIn("新增 未知（已确认 1）", self.receipt(reader, pubmed, citation=False))

    def zotero_fixture(self):
        library = FixtureLibrary()
        self.addCleanup(run_server(library))
        api = LoopbackAPI(library.base, library_type="user")
        library_url = "https://www.zotero.org/synthetic_user"
        for work, pmid, parent, attachment in (
            (self.shared, SHARED, "SHARED22", "SHPDF222"),
            (self.private[2], PRIVATE[2], "BPRIV222", "BPDF2222"),
        ):
            item = library.parent(key=parent, pmid=pmid, doi=None)
            item["library"] = {"type": "user", "id": 42, "links": {"alternate": {"href": library_url}}}
            item["links"]["alternate"]["href"] = f"{library_url}/items/{parent}"
            library.attachment(key=attachment, parentItem=parent)
            with self.store.connection(write=True) as db:
                db.execute("""INSERT INTO zotero_sync(work_id,library,state,item_key,attachment_key,pmid,detail)
                              VALUES (?,?,'ready',?,?,?,'fixture internal sync detail')""",
                           (work, api.library, parent, attachment, pmid))

        ports = {}
        for topic_id in (None, 1, 2):
            store = self.store if topic_id is None else Store(self.path, read_only=True)
            sync = ZoteroSync(store, LoopbackAPI(library.base, library_type="user"))
            worker = Worker(store, None, 0, offline=True) if topic_id is None else None
            server = InboxServer(0, store, worker, zotero=sync, read_only_topic=topic_id)
            self.addCleanup(run_server(server))
            ports[topic_id] = server.server_port

        return library, ports, library_url

    def test_personal_items_apply_local_inclusion_without_pdf_parser(self):
        library, ports, library_url = self.zotero_fixture()
        before = self.snapshot()
        for topic_id, allowed, denied, item_key in (
            (1, self.shared, self.private[2], "SHARED22"),
            (2, self.private[2], self.shared, "BPRIV222"),
        ):
            port = ports[topic_id]
            calls = library.calls[:]
            page = self.html(port, "/")
            self.assertIn(f'href="/fulltext/{allowed}"', page)
            self.assertIn(f'href="/zotero-item/{allowed}"', page)
            self.assertNotIn(f'href="/fulltext/{denied}"', page)
            self.assertNotIn(f'href="/zotero-item/{denied}"', page)
            self.assertNotIn("fixture internal sync detail", page)
            self.unavailable(port, *(f"/{route}/{work}" for route in ("fulltext", "zotero-item")
                                     for work in (denied, self.private[1], UNKNOWN, ALIAS, 2**63)))
            self.unavailable(port, f"/fulltext/{allowed}?topic={3 - topic_id}",
                             f"/zotero-item/{allowed}?topic={topic_id}&topic={3 - topic_id}")
            self.assertEqual(library.calls, calls)
            status, headers, _ = self.request(port, f"/zotero-item/{allowed}")
            self.assertEqual((status, headers["Location"]), (303, f"{library_url}/items/{item_key}"))
            self.assertEqual(self.request(port, "/decision", data=b"blocked")[0], 403)
        self.assertEqual(self.snapshot(), before)

    @unittest.skipUnless(shutil.which("pdfinfo"), "Zotero PDF verification requires pdfinfo")
    def test_fulltext_applies_local_inclusion_and_revalidates(self):
        library, ports, _ = self.zotero_fixture()
        before = self.snapshot()
        for topic_id, allowed in ((1, self.shared), (2, self.private[2])):
            status, headers, body = self.request(ports[topic_id], f"/fulltext/{allowed}?topic={topic_id}")
            self.assertEqual((status, headers.get_content_type(), body), (200, "application/pdf", PDF))
        self.assertEqual(self.snapshot(), before)

        owner = ports[None]
        page = self.html(owner, "/?topic=2&filter=skipped")
        self.assertIn(f'href="/fulltext/{self.shared}"', page)
        self.assertEqual(self.request(owner, f"/fulltext/{ALIAS}")[2], PDF)
        self.assertEqual(self.request(owner, f"/fulltext/{self.private[1]}")[0], 404)

        with library.lock:
            saved = library.files.pop("SHPDF222")
        before = self.snapshot()
        self.unavailable(ports[1], f"/fulltext/{self.shared}")
        self.assertEqual(self.snapshot(), before)
        with library.lock:
            library.files["SHPDF222"] = saved
        self.assertEqual(self.request(ports[1], f"/fulltext/{self.shared}")[2], PDF)

        # Revocation during the upstream read cannot be masked by inclusion in the other topic.
        self.store.for_topic(2).decide(self.shared, "included")
        original = LoopbackAPI.read_pdf

        def revoke(reader_api, attachment):
            result = original(reader_api, attachment)
            self.store.decide(self.shared, "skipped")
            return result

        with patch.object(LoopbackAPI, "read_pdf", revoke):
            self.unavailable(ports[1], f"/fulltext/{self.shared}")
        self.assertEqual(self.request(owner, f"/fulltext/{self.shared}")[2], PDF)
        self.assertEqual(self.request(ports[2], f"/fulltext/{self.shared}")[2], PDF)
