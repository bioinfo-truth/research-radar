"""Exercise the single-topic reader and the owner with an isolated synthetic inbox."""

import inspect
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
from .standards_web import STANDARD_DIRECTIONS, STANDARDS_PAGES
from .test_classification import decision_revision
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
MERGE_DOI = "10.1000/fixture-b-doi-only"


def publish_fixture(topic, *entries):
    client = FakeCitations()
    for source, direction, hit in entries:
        client.add(f"91000000{topic.topic_id}", source, direction, [{"records": [hit], "total": 1}])
    run_id = topic.enqueue_citation()
    collect_citations(topic, client, topic.claim_citation(topic_id=topic.topic_id))
    return run_id


def merge_fixture(case):
    a, b = case.store, case.store.for_topic(2)
    peer = record("openalex", "W601", doi=MERGE_DOI, title="Synthetic private DOI article")
    publish_fixture(b, ("openalex", "forward", peer))
    with b.connection(write=True) as db:
        private = db.execute("SELECT work_id FROM identifier WHERE value=?", (MERGE_DOI,)).fetchone()[0]
        db.execute("""INSERT INTO zotero_sync(work_id,library,state,item_key,attachment_key,doi)
                      VALUES (?,'users/42','ready','BMERGE22','BMPDF222',?)""", (private, MERGE_DOI))
    b.decide(private, "included")
    a.decide(case.private[1], "skipped")
    publish_fixture(a, ("openalex", "forward", record(
        "openalex", "W601", pmid=PRIVATE[1], doi="10.1000/fixture-different")))
    bridge = publish_fixture(a, ("openalex", "forward", record("openalex", "W601", pmid=PRIVATE[1])))
    # A separate pair of records can legitimately share a newly confirmed identity.
    safe_pmid, safe_doi = "900000071", "10.1000/fixture-safe"
    publish_fixture(a, ("europepmc", "forward", record("europepmc", "MED:SAFE", pmid=safe_pmid)))
    publish_fixture(b, ("openalex", "forward", record("openalex", "W602", doi=safe_doi)))
    shared = a.work_id(safe_pmid)
    a.decide(shared, "included")
    publish_fixture(a, ("openalex", "forward", record("openalex", "W602", pmid=safe_pmid, doi=safe_doi)))
    return private, bridge, shared


def merge_before_conflict_fixture(case):
    a, b = case.store, case.store.for_topic(2)
    pmid, doi, key = "900000071", "10.1000/fixture-safe", "W602"
    first_a = publish_fixture(a, ("europepmc", "forward", record("europepmc", "MED:SAFE", pmid=pmid)))
    first_b = publish_fixture(b, ("openalex", "forward", record("openalex", key, doi=doi)))
    work = a.work_id(pmid)
    with b.connection() as db:
        other = db.execute("SELECT work_id FROM identifier WHERE value=?", (doi,)).fetchone()[0]
    assert work != other
    a.decide(work, "included")
    b.decide(other, "skipped")
    merged = publish_fixture(a, ("openalex", "forward", record("openalex", key, pmid=pmid, doi=doi)))
    old_replay = publish_fixture(b, ("openalex", "forward", record("openalex", key)))
    conflict = publish_fixture(a, ("openalex", "forward", record(
        "openalex", key, pmid=PRIVATE[1], doi=doi)))
    replay = publish_fixture(a, ("openalex", "forward", record("openalex", key)))
    with a.connection() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 27
        assert db.execute("SELECT work_id FROM work_alias WHERE old_id=?", (other,)).fetchone()[0] == work
        assert db.execute("SELECT confirmed FROM citation_identifier_evidence WHERE kind='source' AND value=?",
                          (f"openalex:{key}",)).fetchone()[0] == 0
        assert [r[0] for r in db.execute(
            "SELECT confirmed FROM citation_path WHERE work_id=? AND run_id IN (?,?,?,?,?,?) ORDER BY run_id",
            (work, first_a, first_b, merged, old_replay, conflict, replay))] == [1, 1, 1, 1, 0, 0]
    return work, other, first_a, first_b, merged, old_replay, conflict, replay


def ordered_citation_fixture(case):
    a = case.store
    publish_fixture(a.for_topic(2), ("openalex", "forward", record(
        "openalex", "W612", pmid=PRIVATE[2], doi=PEER_DOI)))
    doi = "10.1000/fixture-task-order"
    first = record("europepmc", "PPR:611")
    enriched = record("europepmc", "PPR:611", doi=doi)
    conflict = record("openalex", "W613", pmid=PRIVATE[2], doi=doi)
    run = publish_fixture(a, ("europepmc", "backward", first), ("europepmc", "forward", enriched),
                          ("openalex", "backward", conflict))
    replay = publish_fixture(a, ("europepmc", "forward", first))
    doi_replay = publish_fixture(a, ("openalex", "forward", record("openalex", "W614", doi=doi)))
    with a.connection() as db:
        work = db.execute("SELECT work_id FROM identifier WHERE value=?", (doi,)).fetchone()[0]
    return work, run, replay, doi_replay


def provisional_identifier_fixture(case):
    a, b = case.store, case.store.for_topic(2)
    key, pmid, doi = "W701", "900000091", "10.1000/fixture-provisional"
    own_doi = "10.1000/fixture-known-a"
    original = publish_fixture(b, ("openalex", "forward", record("openalex", key)))
    publish_fixture(a, ("europepmc", "forward", record("europepmc", "MED:701",
                                                       pmid=PRIVATE[1], doi=own_doi)))
    conflict = publish_fixture(a, ("openalex", "forward", record(
        "openalex", key, pmid=PRIVATE[1], doi="10.1000/fixture-other")))
    disputed = publish_fixture(a, ("openalex", "forward", record("openalex", key, pmid=pmid, doi=doi)))
    work = a.work_id(pmid)
    a.decide(work, "included")
    b.decide(work, "included")
    return work, original, conflict, disputed


def pubmed_retry_fixture(case):
    a = case.store
    pmid = "900000082"
    earlier_id = case.failed[1]
    doi = "10.1000/fixture-retry-conflict"
    publish_fixture(a, ("openalex", "forward", record("openalex", "W631", pmid=PRIVATE[1], doi=doi)))
    publish_fixture(a, ("openalex", "forward", record("openalex", "W632", pmid=PRIVATE[2], doi=doi)))
    provider = Provider(2)
    provider.ids = [pmid, PRIVATE[2]]
    first = a.enqueue("backfill")
    collect(a, provider, a.claim())
    a.retry(earlier_id)
    collect(a, provider, a.claim())
    stamp = f"{datetime.now(UTC).date()} 04:05:06"
    with a.connection(write=True) as db:
        db.execute("UPDATE run SET finished_at='2001-01-01 00:00:00' WHERE id=?", (case.runs[1],))
        db.execute("UPDATE run SET finished_at=? WHERE id IN (?,?)", (stamp, first, earlier_id))
        db.execute("UPDATE topic_selection SET selected_at='2001-01-01 00:00:00'")
    return first, earlier_id, a.work_id(pmid), stamp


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

    def test_reading_batch_undo_replay_and_scope(self):
        owner = self.launch("--offline")
        a = self.html(owner, "/?scope=history")
        b = self.html(owner, "/?topic=2&scope=history")
        csrf = re.search(r'name="csrf" value="([^"]+)"', a)[1]
        private = decision_revision(a, 1, self.private[1])
        shared = decision_revision(a, 1, self.shared)
        foreign = decision_revision(b, 2, self.private[2])

        def post(path="/batch", topic=1, **values):
            fields = urlencode(dict(csrf=csrf, topic=topic, **values), doseq=True)
            return self.request(owner, path, data=fields,
                                headers={"Content-Type": "application/x-www-form-urlencoded"})[0]

        before = self.snapshot()
        for bad in ([private, foreign], [shared, shared], [private, foreign.replace("2.", "1.", 1)]):
            self.assertEqual(post(revision=bad, decision="skipped"), 400)
            self.assertEqual(before, self.snapshot())
        self.assertEqual(post("/decision", work=self.shared, decision="skipped"), 400)
        self.assertEqual(post("/decision", work=self.private[1], revision=shared, decision="skipped"), 400)
        self.assertEqual(before, self.snapshot())
        batch = dict(revision=[private, shared], decision="skipped")
        self.assertEqual(post(**batch), 303)
        action, = self.store.reading_actions()
        self.assertEqual(len(action["changes"]), 2)
        self.assertEqual(self.works(self.html(owner, "/?filter=skipped")), {self.shared, self.private[1]})
        saved = self.snapshot()
        self.assertEqual(post(**batch), 400)
        self.assertEqual(post("/undo", topic=2, action=action["id"]), 400)
        self.assertEqual(saved, self.snapshot())
        self.assertEqual(post("/undo", action=action["id"]), 303)
        self.assertEqual(self.works(self.html(owner, "/?filter=included")), {self.shared})
        self.assertEqual(self.works(self.html(owner, "/?filter=pending")), {self.private[1]})
        self.assertEqual(self.works(self.html(owner, "/?topic=2&filter=skipped")), {self.shared})
        restored = self.snapshot()
        self.assertEqual(post("/undo", action=action["id"]), 400)
        self.assertEqual(post(**batch), 400)  # same decisions again, different revisions
        self.assertEqual(restored, self.snapshot())

        a = self.html(owner, "/")
        revisions = [decision_revision(a, 1, w) for w in (self.private[1], self.shared)]
        self.assertEqual(post(revision=revisions, decision="skipped"), 303)
        latest = self.store.reading_actions()[0]
        self.store.decide(self.shared, "pending")
        self.store.decide(self.shared, "skipped")
        concurrent = self.snapshot()
        self.assertEqual(post("/undo", action=latest["id"]), 400)
        self.assertEqual(concurrent, self.snapshot())

    def test_search_and_notes_follow_reader_scope(self):
        self.store.add_note(self.shared, "<synthetic-A>")
        self.store.for_topic(2).add_note(self.shared, "synthetic-B")
        before = self.snapshot()
        reader = self.launch("--offline", "--read-only-topic", "1")
        page = self.html(reader, "/?scope=history")
        self.assertIn("&lt;synthetic-A&gt;", page)
        self.assertNotIn("synthetic-B", page)
        self.assertNotIn('action="/undo"', page)
        matches = json.loads(self.html(reader, "/search"))
        self.assertEqual(len(matches), 2)
        self.assertTrue(all(m["topic"] == 1 for m in matches))
        self.assertEqual(json.loads(self.html(reader, "/search?q=" + PRIVATE[2])), [])
        self.unavailable(reader, "/search?topic=2", "/?topic=2", f"/fulltext/{self.private[2]}")
        for path in ("/decision", "/batch", "/undo", "/note"):
            self.assertEqual(self.request(reader, path, data="topic=1")[0], 403)
        self.assertEqual(before, self.snapshot())

    def test_readers_view_one_topic_and_cannot_write(self):
        routes = (
            "/topic", "/demo", "/backfill", "/incremental", "/retry", "/seed", "/seed-tracking", "/citations",
            "/citation-retry", "/decision", "/zotero-sync", "/zotero-fetch", "/triage", "/triage-retry",
            "/classification", "/recommendation-action", "/unknown-write",
        )
        queued = self.store.for_topic(2).enqueue("backfill")
        before = self.snapshot()
        public_pages = {}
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
            self.assertEqual(self.request(port, "/style.css")[0], 200)
            sidebar = re.search(r'<nav class="panel" aria-label="收件箱板块">(.*?)</nav>',
                                self.html(port, "/"), re.S)[1]
            for path, label in STANDARD_DIRECTIONS:
                self.assertIn(f'href="{path}">{label}</a>', sidebar)
                listing = self.html(port, path)
                detail_path = re.search(r'<ul[^>]*>\s*<li><a href="([^"]+)"', listing)[1]
                self.assertIn(f'href="{path}">{label}</a>', self.html(port, detail_path))
            for route in STANDARDS_PAGES:
                page = self.html(port, route)
                self.assertEqual(page, public_pages.setdefault(route, page))
                self.assertNotIn(PRIVATE[peer], page)
                self.assertNotIn(f"Fixture topic {peer}", page)
                self.assertNotIn('method="post"', page)
                self.unavailable(port, f"{route}?topic={peer}")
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
        fields = urlencode({"csrf": csrf, "topic": 2, "work": self.shared, "decision": "pending",
                            "revision": decision_revision(b, 2, self.shared)})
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
                db.execute("DROP VIEW reader_first_events")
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

    def historical_code(self, *versions):
        revisions = {
            25: "a90362718abd2b0bfe1486df9d19f3a492cfda800a7a2c39685b7301d2a8b6be",
            26: "334c1dbda004bdf3d2f1f6e43740e711a348288323b70c096271937a79c742c0",
            27: "3ef473eb2642fb878abedb14792df9a6a17e3cf6c219f445af5217435a035b3f",
        }
        archives = {}
        git = shutil.which("git")
        root = Path(__file__).resolve().parents[1]
        if not git or not (root / ".git").exists():
            self.skipTest("Git history is required to run the historical implementations")
        for number in versions:
            revision = revisions[number]
            result = subprocess.run([git, "archive", "--format=zip", revision, "inbox", "research/m0/collection"],
                                    cwd=root, capture_output=True, timeout=10)
            if result.returncode and b"not a valid object" in result.stderr:
                self.skipTest(f"Historical commit {revision} is unavailable")
            self.assertEqual(result.returncode, 0, result.stderr)
            archives[number] = root_path = self.path.parent / f"v{number}-code"
            root_path.mkdir()
            with zipfile.ZipFile(BytesIO(result.stdout)) as files:
                files.extractall(root_path)
        return archives

    def test_v25_and_v26_recover_evidence_without_promoting_replayed_identifiers(self):
        archives = self.historical_code(25, 26)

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
                known_source = record("europepmc", "PPR:BOUNDED")
                self.publish(self.store, known_source)
                unsafe_bridge = self.publish(self.store, record(
                    "europepmc", "PPR:BOUNDED", doi="10.1000/fixture-poison"))
                self.assertIn("已观察去重候选 0 篇", self.receipt(reader, unsafe_bridge))
                self.assertIn("已观察去重候选 2 篇", self.receipt(owner, unsafe_bridge))
                self.assertNotIn("fixture-poison", self.html(reader, "/catalog"))
                verified = self.publish(self.store, record("openalex", "W201"))
                self.assertIn(f"#work-{self.private[2]}", self.receipt(reader, verified))
                self.assertIn(self.private[2], self.works(self.html(reader, "/catalog")))
                self.assertIn(self.private[2], self.works(self.html(reader, "/?scope=history")))
                self.assertNotIn(f"#work-{self.private[2]}", self.receipt(reader, unsafe_runs[1]))
                self.assertEqual(self.request(ports[1], f"/zotero-item/{self.private[2]}")[0], 303)
                if shutil.which("pdfinfo"):
                    self.assertEqual(self.request(ports[1], f"/fulltext/{self.private[2]}")[2], PDF)

    def historical_fixture(self, archive, fixture, target):
        script = """
import json
import sqlite3
import sys
from datetime import UTC, datetime
from inbox.test_read_scope import PRIVATE, ReadScopeTest
from inbox.test_citations import FakeCitations, record
from inbox.test_inbox import Provider
from inbox.worker import collect, collect_citations
"""
        script += f"PEER_DOI = {PEER_DOI!r}\nMERGE_DOI = {MERGE_DOI!r}\n"
        script += inspect.getsource(publish_fixture) + inspect.getsource(fixture)
        script += f"""
case = ReadScopeTest()
case.setUp()
try:
    print(json.dumps({fixture.__name__}(case)))
    with case.store.connection() as db, sqlite3.connect(sys.argv[1]) as output:
        db.backup(output)
finally:
    case.doCleanups()
"""
        result = subprocess.run([sys.executable, "-c", script, str(target)], cwd=archive,
                                capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_merge_requires_evidence_for_both_works(self):
        private, bridge, shared = merge_fixture(self)
        reader_a = self.launch("--offline", "--read-only-topic", "1")
        reader_b = self.launch("--offline", "--read-only-topic", "2")
        owner = self.launch("--offline")
        self.assertNotIn(MERGE_DOI, self.html(reader_a, "/catalog"))
        self.assertIn(MERGE_DOI, self.html(reader_b, "/catalog"))
        self.assertNotIn(PRIVATE[1], self.html(reader_b, "/catalog"))
        self.assertIn(private, self.works(self.html(reader_b, "/?filter=included")))
        self.assertIn(self.private[1], self.works(self.html(reader_a, "/?filter=skipped")))
        self.assertIn(shared, self.works(self.html(reader_a, "/?filter=included")))
        self.assertIn(shared, self.works(self.html(reader_b, "/?filter=pending")))
        self.assertIn("已观察去重候选 0 篇", self.receipt(reader_a, bridge))
        self.assertIn("已观察去重候选 2 篇", self.receipt(owner, bridge))
        with self.store.connection() as db:
            binding = db.execute("""SELECT state,item_key,attachment_key,doi FROM zotero_sync
                                    WHERE work_id=? AND library='users/42'""", (private,)).fetchone()
            self.assertEqual(tuple(binding), ("ready", "BMERGE22", "BMPDF222", MERGE_DOI))
        library, ports, _ = self.zotero_fixture()
        calls = library.calls[:]
        self.unavailable(ports[1], f"/zotero-item/{private}", f"/fulltext/{private}", f"/fulltext/{UNKNOWN}")
        self.assertEqual(library.calls, calls)

    def test_old_merge_is_withheld_and_owner_can_audit(self):
        for version, archive in self.historical_code(25, 26, 27).items():
            with self.subTest(version=version):
                self.path = archive / "merged.sqlite3"
                private, bridge, shared = self.historical_fixture(archive, merge_fixture, self.path)
                with closing(sqlite3.connect(self.path)) as source:
                    source.row_factory = sqlite3.Row
                    before = self.path.with_suffix(".original")
                    with closing(sqlite3.connect(before)) as original:
                        source.backup(original)
                old = self.launch("--offline", "--read-only-topic", "1", cwd=archive)
                self.assertIn(MERGE_DOI, self.html(old, "/catalog"))
                self.store = Store(self.path)
                with closing(sqlite3.connect(before)) as original, self.store.connection() as upgraded:
                    original.row_factory = sqlite3.Row
                    verify_migration_facts(original, upgraded)
                    self.assertEqual(upgraded.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    self.assertEqual(upgraded.execute("PRAGMA foreign_key_check").fetchall(), [])
                    canonical = upgraded.execute("SELECT work_id FROM work_alias WHERE old_id=?",
                                                 (private,)).fetchone()[0]
                owner = self.launch("--offline")
                self.assertIn(f"#work-{canonical}", self.receipt(owner, bridge))
                self.assertIn("历史归并待核", self.html(owner, "/?scope=history"))
                self.assertIn(canonical, self.works(self.html(owner, "/?topic=2&filter=included")))
                _, ports, _ = self.zotero_fixture()
                for topic, port in ((1, ports[1]), (2, ports[2])):
                    with self.subTest(topic=topic):
                        for path in ("/", "/?scope=history", "/catalog", "/?filter=included"):
                            page = self.html(port, path)
                            self.assertNotIn(MERGE_DOI, page)
                            self.assertNotIn(canonical, self.works(page))
                        self.assertIn(shared, self.works(self.html(port, "/catalog")))
                        self.unavailable(port, *(f"/{route}/{work}" for route in ("fulltext", "zotero-item")
                                                 for work in (canonical, private, UNKNOWN)))
                self.assertIn("已观察去重候选 0 篇", self.receipt(ports[1], bridge))

    def test_v27_verified_merge_precedes_pending_source(self):
        archive = self.historical_code(27)[27]
        original = self.path.parent / "legal-merge-v27.sqlite3"
        work, other, first_a, first_b, merged, old_replay, conflict, replay = self.historical_fixture(
            archive, merge_before_conflict_fixture, original)
        self.path = original
        old_a = self.launch("--offline", "--read-only-topic", "1", cwd=archive)
        old_b = self.launch("--offline", "--read-only-topic", "2", cwd=archive)
        old_owner = self.launch("--offline", cwd=archive)

        def check_readers(reader_a, reader_b, stage):
            for topic, reader, decision in ((1, reader_a, "included"), (2, reader_b, "skipped")):
                for path in ("/", "/?scope=history", "/catalog", f"/?filter={decision}"):
                    with self.subTest(stage=stage, topic=topic, path=path):
                        page = self.html(reader, path)
                        self.assertIn(work, self.works(page), path)
                        self.assertNotIn(other, self.works(page))
                with self.subTest(stage=stage, topic=topic, metrics=True):
                    self.assertIn("课题唯一书目 3", self.html(reader, "/"))
                    self.assertEqual(self.html(reader, "/catalog").count(f'id="work-{work}"'), 1)
                    opposite = "skipped" if topic == 1 else "included"
                    self.assertNotIn(work, self.works(self.html(reader, f"/?filter={opposite}")))
                    metrics = re.findall(r"<td><a [^>]+>(\d+)</a></td>", self.html(reader, "/"))
                    self.assertEqual(len(metrics), 5)
                    for count, query in zip(metrics, ("arrival=period", "filter=pending", "filter=included",
                                                      "filter=skipped", "filter=all")):
                        self.assertEqual(len(self.works(self.html(reader, f"/?scope=history&{query}"))), int(count))
            for port, run in ((reader_a, first_a), (reader_a, merged), (reader_b, first_b), (reader_b, old_replay)):
                with self.subTest(stage=stage, receipt=run):
                    self.assertIn(f"#work-{work}", self.receipt(port, run))
            for run in (conflict, replay):
                self.assertNotIn(f"#work-{work}", self.receipt(reader_a, run))

        check_readers(old_a, old_b, "v27")
        for run in (first_a, merged, conflict, replay):
            self.assertIn(f"#work-{work}", self.receipt(old_owner, run))

        self.path = self.path.parent / "legal-merge-upgraded.sqlite3"
        with closing(sqlite3.connect(original)) as source, closing(sqlite3.connect(self.path)) as target:
            source.backup(target)
        self.store = Store(self.path)
        with closing(sqlite3.connect(original)) as source, self.store.connection() as upgraded:
            source.row_factory = sqlite3.Row
            verify_migration_facts(source, upgraded)
            self.assertEqual(upgraded.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(upgraded.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(upgraded.execute("SELECT confirmed FROM citation_identifier_evidence "
                                              "WHERE kind='source' AND value='openalex:W602'").fetchone()[0], 0)
        reader_a = self.launch("--offline", "--read-only-topic", "1")
        reader_b = self.launch("--offline", "--read-only-topic", "2")
        owner = self.launch("--offline")
        check_readers(reader_a, reader_b, "upgraded")
        with self.subTest(stage="upgraded", owner_review=True):
            self.assertNotIn("历史归并待核", self.html(owner, "/?scope=history"))
        self.assertIn(work, self.works(self.html(owner, "/?filter=included")))
        self.assertIn(work, self.works(self.html(owner, "/?topic=2&filter=skipped")))
        for run in (first_a, merged, conflict, replay):
            self.assertIn(f"#work-{work}", self.receipt(owner, run))

        # The current identity conflict still blocks fulltext regardless of
        # a lawful historical merge. A synthetic resolved identity and ready
        # binding isolate the local inclusion gate from external verification.
        library, ports, library_url = self.zotero_fixture()
        item = library.parent(key="SAFEMERG", pmid="900000071", doi="10.1000/fixture-safe")
        item["library"] = {"type": "user", "id": 42, "links": {"alternate": {"href": library_url}}}
        item["links"]["alternate"]["href"] = f"{library_url}/items/SAFEMERG"
        library.attachment(key="SAFEPDF2", parentItem="SAFEMERG")
        with self.store.connection(write=True) as db:
            db.execute("""INSERT INTO zotero_sync(work_id,library,state,item_key,attachment_key,pmid,doi)
                          VALUES (?,'users/42','ready','SAFEMERG','SAFEPDF2','900000071','10.1000/fixture-safe')""",
                       (work,))
        for port in (ports[1], ports[2]):
            self.unavailable(port, f"/fulltext/{work}", f"/zotero-item/{work}")
        with self.store.connection(write=True) as db:
            db.execute("UPDATE work SET identity='resolved' WHERE id=?", (work,))
        self.assertEqual(self.request(ports[1], f"/zotero-item/{work}")[1]["Location"],
                         f"{library_url}/items/SAFEMERG")
        if shutil.which("pdfinfo"):
            self.assertEqual(self.request(ports[1], f"/fulltext/{work}")[2], PDF)
        self.unavailable(ports[2], f"/fulltext/{work}", f"/zotero-item/{work}")
        # After the migration a new source-only hit still needs independent
        # confirmation. Confirming it must not rewrite the disputed history.
        hit = record("openalex", "W602")
        with self.store.connection() as db:
            version = dict(self.store.topic(db))
        self.store.save(dict(version, scope="fixture-after-merge-conflict"))
        later = self.publish(self.store, hit)
        self.assertNotIn(f"#work-{work}", self.receipt(reader_a, later))
        self.assertIn(f"#work-{work}", self.receipt(owner, later))
        self.assertNotIn(work, self.works(self.html(reader_a, "/")))
        self.assertIn(work, self.works(self.html(reader_a, "/?scope=history")))
        self.assertIn(work, self.works(self.html(reader_b, "/")))
        confirmed = self.publish(self.store, record("openalex", "W602", pmid="900000071",
                                                     doi="10.1000/fixture-safe"))
        again = self.publish(self.store, hit)
        for run in (confirmed, again):
            self.assertIn(f"#work-{work}", self.receipt(reader_a, run))
        self.assertIn(work, self.works(self.html(reader_a, "/")))
        for run in (conflict, replay, later):
            self.assertNotIn(f"#work-{work}", self.receipt(reader_a, run))
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT confirmed FROM citation_identifier_evidence "
                                        "WHERE kind='source' AND value='openalex:W602'").fetchone()[0], 1)
            self.assertFalse(db.execute("SELECT reader_merge_review FROM work WHERE id=?", (work,)).fetchone()[0])

    def test_v27_merge_with_incomplete_dispute_evidence_remains_under_review(self):
        archive = self.historical_code(27)[27]
        original = self.path.parent / "merge-complete.sqlite3"
        work, _, first_a, first_b, merged, _, conflict, replay = self.historical_fixture(
            archive, merge_before_conflict_fixture, original)
        for missing in ("payload", "comparable-order"):
            with self.subTest(missing=missing):
                self.path = original.with_name(f"merge-missing-{missing}.sqlite3")
                with closing(sqlite3.connect(original)) as source, closing(sqlite3.connect(self.path)) as target:
                    source.backup(target)
                with closing(sqlite3.connect(self.path)) as db, db:
                    if missing == "payload":
                        db.execute("DELETE FROM citation_staging WHERE run_id=? AND source_key='W602'", (conflict,))
                    else:
                        # Equal timestamps are not proof that the legacy
                        # unnumbered sightings preceded the dispute.
                        db.execute("UPDATE citation_task SET finished_at='2001-01-01 00:00:00'")
                        db.execute("UPDATE citation_task SET finished_order=NULL WHERE run_id<?", (conflict,))
                before = self.path.with_suffix(".original")
                shutil.copyfile(self.path, before)
                self.store = Store(self.path)
                with closing(sqlite3.connect(before)) as source, self.store.connection() as upgraded:
                    source.row_factory = sqlite3.Row
                    verify_migration_facts(source, upgraded)
                    self.assertEqual(upgraded.execute("SELECT reader_merge_review FROM work WHERE id=?",
                                                      (work,)).fetchone()[0], 1)
                    self.assertEqual(upgraded.execute("SELECT confirmed FROM citation_identifier_evidence "
                                                      "WHERE kind='source' AND value='openalex:W602'").fetchone()[0], 0)
                for topic, runs in ((1, (first_a, merged, conflict, replay)), (2, (first_b,))):
                    reader = self.launch("--offline", "--read-only-topic", str(topic))
                    for path in ("/", "/?scope=history", "/catalog"):
                        self.assertNotIn(work, self.works(self.html(reader, path)))
                    for run in runs:
                        self.assertNotIn(f"#work-{work}", self.receipt(reader, run))
                owner = self.launch("--offline")
                self.assertIn("历史归并待核", self.html(owner, "/?scope=history"))
                for run in (first_a, merged, conflict, replay):
                    self.assertIn(f"#work-{work}", self.receipt(owner, run))
                self.assertIn(work, self.works(self.html(owner, "/?filter=included")))
                self.assertIn(work, self.works(self.html(owner, "/?topic=2&filter=skipped")))

    def test_old_task_order_preserves_independent_source_and_doi(self):
        for version, archive in self.historical_code(25, 26).items():
            with self.subTest(version=version):
                self.path = archive / "ordered.sqlite3"
                work, run, replay, doi_replay = self.historical_fixture(archive, ordered_citation_fixture, self.path)
                self.store = Store(self.path)
                reader = self.launch("--offline", "--read-only-topic", "1")
                owner = self.launch("--offline")
                for receipt in (run, replay, doi_replay):
                    self.assertIn(f"#work-{work}", self.receipt(reader, receipt))
                    self.assertNotIn(f"#work-{self.private[2]}", self.receipt(reader, receipt))
                self.assertRegex(self.receipt(reader, run), r'(?s)Europe PMC</td>\s*<td>后向参考文献</td>.*?1 / 1')
                self.assertIn(f"#work-{self.private[2]}", self.receipt(owner, run))
                self.assertIn(work, self.works(self.html(reader, "/catalog")))
                again = self.publish(self.store, record("europepmc", "PPR:611"))
                self.assertIn(f"#work-{work}", self.receipt(reader, again))

    def test_old_conflict_with_missing_staged_key_remains_unverified(self):
        archive = self.historical_code(25)[25]
        self.path = archive / "missing-key.sqlite3"
        work, run, replay, _ = self.historical_fixture(archive, ordered_citation_fixture, self.path)
        # Model an incomplete archived payload while keeping the original task,
        # path and conflict receipts for the owner.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM citation_staging WHERE run_id=? AND source_key='W613'", (run,))
        self.store = Store(self.path)
        reader = self.launch("--offline", "--read-only-topic", "1")
        owner = self.launch("--offline")
        for receipt in (run, replay):
            self.assertNotIn(f"#work-{work}", self.receipt(reader, receipt))
            self.assertIn(f"#work-{work}", self.receipt(owner, receipt))

    def test_v27_pending_evidence_survives_missing_staging_and_requires_confirmation(self):
        archives = self.historical_code(25, 27)
        self.path = self.path.parent / "provisional.sqlite3"
        work, original, conflict, disputed = self.historical_fixture(
            archives[25], provisional_identifier_fixture, self.path)
        pmid, doi, key = "900000091", "10.1000/fixture-provisional", "W701"
        result = subprocess.run(
            [sys.executable, "-c", "from inbox.store import Store; import sys; Store(sys.argv[1])", str(self.path)],
            cwd=archives[27], capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        pending = {("pmid", pmid), ("doi", doi), ("source", f"openalex:{key}")}
        with closing(sqlite3.connect(self.path)) as db, db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 27)
            self.assertTrue(pending <= set(db.execute(
                "SELECT kind,value FROM citation_identifier_evidence WHERE NOT confirmed")))
            db.execute("DELETE FROM citation_staging WHERE run_id IN (?,?)", (conflict, disputed))
        before = self.path.with_suffix(".original")
        with closing(sqlite3.connect(self.path)) as db, closing(sqlite3.connect(before)) as backup:
            db.backup(backup)
        self.store = Store(self.path)
        with closing(sqlite3.connect(before)) as source, self.store.connection() as upgraded:
            source.row_factory = sqlite3.Row
            verify_migration_facts(source, upgraded)
        owner = self.launch("--offline")
        reader = self.launch("--offline", "--read-only-topic", "1")
        with self.store.connection() as db:
            self.assertTrue(pending <= {tuple(row) for row in db.execute(
                "SELECT kind,value FROM citation_identifier_evidence WHERE NOT confirmed")})
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        reader_b = self.launch("--offline", "--read-only-topic", "2")
        self.assertIn(work, self.works(self.html(reader_b, "/catalog")))
        self.assertIn(f"#work-{work}", self.receipt(reader_b, original))
        for path in ("/", "/catalog", "/?scope=history", "/?scope=history&filter=included"):
            self.assertNotIn(work, self.works(self.html(reader, path)))
        self.assertIn(f"#work-{work}", self.receipt(owner, disputed))
        for candidate in (record("europepmc", "MED:702", pmid=pmid),
                          record("europepmc", "PPR:703", doi=doi),
                          record("openalex", key)):
            replay = self.publish(self.store, candidate)
            self.assertNotIn(f"#work-{work}", self.receipt(reader, replay))
            self.assertIn(f"#work-{work}", self.receipt(owner, replay))
        self.assertNotIn(work, self.works(self.html(reader, "/?scope=history&filter=included")))
        bridge_key = "PPR:705"
        self.publish(self.store, record("europepmc", bridge_key))
        unsafe_bridge = self.publish(self.store, record("europepmc", bridge_key, doi=doi))
        self.assertIn("已观察去重候选 0 篇", self.receipt(reader, unsafe_bridge))
        self.assertIn("已观察去重候选 2 篇", self.receipt(owner, unsafe_bridge))
        with self.store.connection() as db:
            bridge_work = db.execute("SELECT work_id FROM identifier WHERE kind='source' AND value=?",
                                     (f"europepmc:{bridge_key}",)).fetchone()[0]
        self.assertNotEqual(bridge_work, work)

        # Model a resolved identity and ready binding independently of the
        # topic gate, using only the local synthetic library.
        library, ports, library_url = self.zotero_fixture()
        item = library.parent(key="PRAVIS22", pmid=pmid, doi=doi)
        item["library"] = {"type": "user", "id": 42, "links": {"alternate": {"href": library_url}}}
        item["links"]["alternate"]["href"] = f"{library_url}/items/PRAVIS22"
        library.attachment(key="PRAVPDF2", parentItem="PRAVIS22")
        with self.store.connection(write=True) as db:
            db.execute("UPDATE work SET identity='resolved' WHERE id=?", (work,))
            db.execute("""INSERT INTO zotero_sync(work_id,library,state,item_key,attachment_key,pmid,doi)
                          VALUES (?,'users/42','ready','PRAVIS22','PRAVPDF2',?,?)""", (work, pmid, doi))
        calls = library.calls[:]
        self.unavailable(ports[1], f"/zotero-item/{work}", f"/fulltext/{work}",
                         f"/zotero-item/{UNKNOWN}", f"/fulltext/{UNKNOWN}")
        self.assertEqual(library.calls, calls)
        self.assertEqual(self.request(ports[2], f"/zotero-item/{work}")[0], 303)
        if shutil.which("pdfinfo"):
            self.assertEqual(self.request(ports[2], f"/fulltext/{work}")[2], PDF)
        # A completed PubMed collection independently confirms the exact PMID.
        provider = Provider(1)
        provider.ids = [pmid]
        run = self.store.enqueue("backfill")
        collect(self.store, provider, self.store.claim())
        self.assertIn("新增 1", self.receipt(reader, run, citation=False))
        self.assertIn(work, self.works(self.html(reader, "/catalog")))
        # A compatible observation with the confirmed PMID can establish its DOI
        # and source independently; subsequent source-only and DOI hits qualify.
        confirmed = self.publish(self.store, record("openalex", key, pmid=pmid, doi=doi))
        replay = self.publish(self.store, record("europepmc", "PPR:704", doi=doi))
        source_only = self.publish(self.store, record("openalex", key))
        safe_bridge = self.publish(self.store, record("europepmc", bridge_key, doi=doi))
        for run in (confirmed, replay, source_only, safe_bridge):
            self.assertIn(f"#work-{work}", self.receipt(reader, run))
        self.assertNotIn(f"#work-{work}", self.receipt(reader, disputed))
        self.assertIn(work, self.works(self.html(reader, "/?scope=history&filter=included")))
        self.assertEqual(self.request(ports[1], f"/zotero-item/{work}")[1]["Location"],
                         f"{library_url}/items/PRAVIS22")
        if shutil.which("pdfinfo"):
            self.assertEqual(self.request(ports[1], f"/fulltext/{work}")[2], PDF)
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT work_id FROM work_alias WHERE old_id=?", (bridge_work,)).fetchone()[0],
                             work)
            self.assertEqual(tuple(db.execute(
                "SELECT item_key,attachment_key FROM zotero_sync WHERE work_id=? AND library='users/42'",
                (work,)).fetchone()), ("PRAVIS22", "PRAVPDF2"))
            self.assertFalse(pending & {tuple(row) for row in db.execute(
                "SELECT kind,value FROM citation_identifier_evidence WHERE NOT confirmed")})

        # Contrast a v27 archive which had a new independent publication
        # before the upgrade, despite the same missing old staging.
        self.path = self.path.parent / "independently-confirmed-v27.sqlite3"
        with closing(sqlite3.connect(before)) as source, closing(sqlite3.connect(self.path)) as target:
            source.backup(target)
        script = """
import json
import sys
from inbox.store import Store
from inbox.test_inbox import Provider
from inbox.test_citations import record
from inbox.test_read_scope import ReadScopeTest
from inbox.worker import collect
a = Store(sys.argv[1])
provider = Provider(1)
provider.ids = ["900000091"]
pubmed = a.enqueue("backfill")
collect(a, provider, a.claim())
confirmed = ReadScopeTest.publish(a, record("openalex", "W701", pmid="900000091",
                                           doi="10.1000/fixture-provisional"))
print(json.dumps([pubmed, confirmed]))
"""
        result = subprocess.run([sys.executable, "-c", script, str(self.path)], cwd=archives[27],
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        pubmed, confirmed = json.loads(result.stdout)
        self.store = Store(self.path)
        reader = self.launch("--offline", "--read-only-topic", "1")
        self.assertIn("新增 1", self.receipt(reader, pubmed, citation=False))
        self.assertIn(f"#work-{work}", self.receipt(reader, confirmed))
        self.assertNotIn(f"#work-{work}", self.receipt(reader, disputed))
        with self.store.connection() as db:
            self.assertFalse(pending & {tuple(row) for row in db.execute(
                "SELECT kind,value FROM citation_identifier_evidence WHERE NOT confirmed")})
        replay = self.publish(self.store, record("europepmc", "PPR:706", doi=doi))
        self.assertIn(f"#work-{work}", self.receipt(reader, replay))

    def test_citation_receipt_unknown_first_round_with_same_second(self):
        a = self.store
        hit = record("openalex", "W711", pmid="900000092")
        other = record("openalex", "W712", pmid="900000093")
        first = self.publish(a, hit, other)
        second = self.publish(a, hit)
        third = self.publish(a, hit)
        work, known = a.work_id(hit.pmid), a.work_id(other.pmid)
        stamp = f"{datetime.now(UTC).date()} 04:05:06"
        with a.connection(write=True) as db:
            db.execute("UPDATE citation_task SET finished_at=? WHERE run_id IN (?,?)",
                       (stamp, first, second))
            db.execute("UPDATE citation_task SET finished_at=datetime(?,'+1 second') WHERE run_id=?",
                       (stamp, third))
        reader = self.launch("--offline", "--read-only-topic", "1")
        owner = self.launch("--offline")
        self.assertIn("首次入题 2 篇", self.receipt(reader, first))
        self.assertIn("首次入题 0 篇", self.receipt(reader, second))
        owner_receipts = [self.receipt(owner, run) for run in (first, second, third)]
        with a.connection(write=True) as db:
            db.execute("UPDATE citation_task SET finished_order=NULL,publication_order=NULL WHERE run_id IN (?,?)",
                       (first, second))
        with a.connection() as db:
            self.assertEqual({tuple(row) for row in db.execute(
                "SELECT arrival,run_id FROM reader_first_events WHERE topic_id=1 AND work_id=?", (work,))},
                {("citation", first), ("citation", second)})
        overview = self.html(reader, "/?scope=history")
        card = overview.split(f'id="work-{work}"', 1)[1].split("</li>", 1)[0]
        self.assertIn(f"首次入题 {stamp} UTC · 首次入题轮次未知", card)
        period_count = re.search(r'<td><a [^>]+arrival=period[^>]*>(\d+)</a></td>', overview)
        self.assertEqual(int(period_count[1]), len(self.works(self.html(reader, "/?scope=history&arrival=period"))))
        first_receipt, second_receipt, third_receipt = [self.receipt(reader, run) for run in (first, second, third)]
        self.assertIn("首次入题 未知（已确认 1 篇）", first_receipt)
        self.assertRegex(first_receipt, rf'#work-{known}">[^<]+</a> · 本轮首次入题')
        self.assertRegex(first_receipt, rf'#work-{work}">[^<]+</a> · 本轮是否首次入题未知')
        self.assertIn("首次入题 未知", second_receipt)
        self.assertRegex(second_receipt, rf'#work-{work}">[^<]+</a> · 本轮是否首次入题未知')
        self.assertIn("首次入题 0 篇", third_receipt)
        self.assertRegex(third_receipt, rf'#work-{work}">[^<]+</a> · 原已在课题')
        # Owner attribution remains the stored business fact (coverage may
        # change after simulating historical missing task order).
        for run, expected in ((first, "首次入题 2 篇"), (second, "首次入题 未知"),
                              (third, "首次入题 0 篇")):
            self.assertIn(expected, self.receipt(owner, run))
        self.assertIn("本轮首次入题", owner_receipts[0])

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

    def test_same_work_conflict_preserves_earlier_confirmed_reader_baseline(self):
        reader = self.launch("--offline", "--read-only-topic", "1")
        owner = self.launch("--offline")
        baseline = self.citations[1]
        before = self.receipt(reader, baseline)
        self.assertIn("基线 1 条关系", before)
        self.publish(self.store.for_topic(2), record("openalex", "W628", pmid=PRIVATE[2], doi=PEER_DOI))
        disputed = self.publish(self.store, record("openalex", "W629", pmid=SHARED, doi=PEER_DOI))
        self.assertEqual(self.receipt(reader, baseline), before)
        self.assertIn("已观察去重候选 0 篇", self.receipt(reader, disputed))
        self.assertIn("身份冲突待核", self.html(owner, "/"))
        self.assertIn("身份冲突 1", self.receipt(owner, disputed))

    def test_pubmed_retry_with_unknown_same_second_order(self):
        first, earlier_id, _, _ = pubmed_retry_fixture(self)
        reader = self.launch("--offline", "--read-only-topic", "1")
        owner = self.launch("--offline")
        for port, expected in ((reader, 2), (owner, 1)):
            self.assertIn(f"命中 2 · 新增 {expected}", self.receipt(port, first, citation=False))
            self.assertIn("命中 2 · 新增 0", self.receipt(port, earlier_id, citation=False))
        ordered_reader, ordered_retry = reader, earlier_id
        archive = self.historical_code(25)[25]
        self.path = archive / "retried.sqlite3"
        first, earlier_id, work, stamp = self.historical_fixture(archive, pubmed_retry_fixture, self.path)
        self.store = Store(self.path)
        reader = self.launch("--offline", "--read-only-topic", "1")
        owner = self.launch("--offline")
        period = "/?arrival=period"
        for path in ("/?arrival=topic", "/?scope=history&arrival=topic", period, "/?filter=pending"):
            self.assertTrue({work, self.private[2]} <= self.works(self.html(reader, path)))
        overview = self.html(reader, "/")
        self.assertIn(f"首次入题 {stamp} UTC · 首次入题轮次未知", overview)
        self.assertIn(f"<td>{stamp} UTC · 轮次未知</td>", overview)
        period_count = re.search(r'<td><a [^>]+arrival=period[^>]*>(\d+)</a></td>', overview)
        self.assertEqual(int(period_count[1]), len(self.works(self.html(reader, period))))
        self.assertIn("新增 未知（已确认 1）", self.receipt(reader, first, citation=False))
        self.assertIn("新增 未知（已确认 0）", self.receipt(reader, earlier_id, citation=False))
        self.assertIn("命中 2 · 新增 1", self.receipt(owner, first, citation=False))
        self.assertIn("命中 2 · 新增 0", self.receipt(owner, earlier_id, citation=False))
        with self.store.connection(write=True) as db:
            db.execute("UPDATE run SET finished_at=datetime(finished_at,'+1 second') WHERE id=?", (earlier_id,))
        self.assertIn("命中 2 · 新增 2", self.receipt(reader, first, citation=False))
        self.assertIn("命中 2 · 新增 0", self.receipt(reader, earlier_id, citation=False))
        self.assertRegex(self.html(ordered_reader, "/"), rf'#run-{ordered_retry}">[^<]+ UTC</a>')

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
        # Keep the repeat after the fixture's first intake at every UTC hour.
        with a.connection(write=True) as db:
            db.execute("UPDATE citation_task SET finished_at=datetime(?,'+1 second') WHERE run_id=?", (stamp, repeat))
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
        for run in (pubmed, again):
            self.assertIn("新增 未知（已确认 0）", self.receipt(reader, run, citation=False))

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
