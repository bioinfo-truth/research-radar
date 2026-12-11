"""Exercise the single-topic reader and the owner with an isolated synthetic inbox."""

import re
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from datetime import date
from http.client import HTTPConnection
from pathlib import Path
from select import select
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit

from .__main__ import InboxServer
from .citations import CitationError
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

    def launch(self, *options):
        process = subprocess.Popen(self.command(*options), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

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

    def test_fulltext_and_personal_items_apply_local_inclusion_and_revalidate(self):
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
            status, headers, body = self.request(port, f"/fulltext/{allowed}?topic={topic_id}")
            self.assertEqual((status, headers.get_content_type(), body), (200, "application/pdf", PDF))
            status, headers, _ = self.request(port, f"/zotero-item/{allowed}")
            self.assertEqual((status, headers["Location"]), (303, f"{library_url}/items/{item_key}"))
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
