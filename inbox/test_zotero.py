"""Synthetic #25 acceptance tests with an isolated loopback Zotero API fixture."""

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Lock, Thread
from time import monotonic, sleep
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from .__main__ import InboxServer
from .demo import DEMO
from .maintenance import copy_database, reconcile
from .store import Store
from .test_citations import FakeCitations, record
from .test_inbox import Provider
from .worker import Worker, collect, collect_citations
from .zotero import FreePDF, IdentityReview, ZoteroSync
from .zotero_api import ZoteroAPI

DOI = "10.5555/radar25"
OTHER_DOI = "10.5555/radar25-other"
PMID = "900000000"
LIBRARY = "groups/42"
MAIN = "ARTICL22"
ATTACHMENT = "ATTACH22"


def fixture_pdf():
    PDF = b"%PDF-1.4\n"
    objects = (b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>")
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(PDF))
        PDF += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(PDF)
    PDF += b"xref\n0 4\n0000000000 65535 f \n"
    PDF += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    return PDF + f"trailer\n<< /Size 4 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


PDF = fixture_pdf()


class LoopbackAPI(ZoteroAPI):
    """Reuse the production HTTP protocol with transport restricted to the fixture."""

    def __init__(self, base, linked_root=None):
        super().__init__("group", "42", "fixture-key", shutil.which("pdfinfo"), linked_root=linked_root)
        self.base = base
        self.opener.add_handler(ProxyHandler({}))

    def _request(self, url, **options):
        target = urlsplit(url)
        if target.hostname not in ("api.zotero.org", "fixture-storage.invalid"):
            raise AssertionError("Fixture attempted to contact an unexpected host")
        return super()._request(self.base + target.path + ("?" + target.query if target.query else ""), **options)


class FixtureLibrary(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), ZoteroHandler)
        self.base = f"http://127.0.0.1:{self.server_port}"
        self.lock = Lock()
        self.items = {}
        self.files = {}
        self.pending = {}
        self.calls = []
        self.version = 0
        self.write_barrier = None
        self.denied = False

    def install(self, key, data):
        self.version += 1
        item = {"key": key, "version": self.version, "data": data | {"key": key, "version": self.version},
                "links": {"alternate": {"href": f"https://www.zotero.org/{LIBRARY}/items/{key}"}}}
        self.items[key] = item
        return item

    def parent(self, key=MAIN, doi=DOI, pmid=PMID):
        return self.install(key, {"itemType": "journalArticle", "title": "Synthetic article " + pmid,
                                  "DOI": doi or "", "extra": f"PMID: {pmid}" if pmid else ""})

    def attachment(self, body=PDF, **fields):
        data = {"itemType": "attachment", "parentItem": MAIN, "linkMode": "imported_file",
                "filename": "original.pdf", "contentType": "application/pdf"}
        if body is not None:
            data["md5"] = hashlib.md5(body, usedforsecurity=False).hexdigest()
            self.files[ATTACHMENT] = body
        return self.install(ATTACHMENT, data | fields)

    def counts(self):
        attachments = sum(item["data"]["itemType"] == "attachment" for item in self.items.values())
        requests = sum("/request" in path for _, path in self.calls)
        return len(self.items) - attachments, attachments, len(self.files), requests


class ZoteroHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def reply(self, status, data=None, headers=None):
        body = data if isinstance(data, bytes) else json.dumps(data).encode() if data is not None else b""
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, str(value))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorized(self, path):
        key = self.headers.get("Zotero-API-Key")
        api = path.startswith("/" + LIBRARY + "/")
        if (api and (key != "fixture-key" or self.server.denied)) or (not api and key is not None):
            self.reply(403)
            return False
        return True

    def do_GET(self):
        path = urlsplit(self.path)
        if not self.authorized(path.path):
            return
        server = self.server
        with server.lock:
            server.calls.append(("GET", path.path))
            if path.path.startswith("/storage/"):
                self.reply(200, server.files[path.path.rsplit("/", 1)[-1]])
                return
            parts = path.path.removeprefix(f"/{LIBRARY}/items/").split("/")
            key = parts[0]
            if key == "top" or parts[-1] == "children":
                query = parse_qs(path.query)
                assert query["includeTrashed"] == ["1"]
                if self.headers.get("If-Modified-Since-Version") == str(server.version):
                    self.reply(304)
                    return
                values = [item for item in server.items.values()
                          if item["data"].get("parentItem") == (None if key == "top" else key)]
                point = int(query["start"][0])
                self.reply(200, values[point:point + 100], {"Last-Modified-Version": server.version,
                                                          "Total-Results": len(values)})
                return
            if parts[-1] == "file" and key in server.files:
                self.reply(302, headers={"Location": f"https://fixture-storage.invalid/storage/read/{key}"})
                return
            item = server.items.get(key) if len(parts) == 1 else None
            self.reply(200 if item else 404, item)

    def do_POST(self):
        path = urlsplit(self.path).path
        if not self.authorized(path):
            return
        body = self.rfile.read(int(self.headers["Content-Length"]))
        server = self.server
        if path == f"/{LIBRARY}/items" and server.write_barrier:
            server.write_barrier.wait(timeout=8)
        with server.lock:
            server.calls.append(("POST", path))
            if path == f"/{LIBRARY}/items":
                if self.headers.get("If-Unmodified-Since-Version") != str(server.version):
                    self.reply(412)
                    return
                data, = json.loads(body)
                for tag in data.get("tags", []):
                    tag["type"] = 0
                key = "RRITEM" + "23456789"[(server.version // 8) % 8] + "23456789"[server.version % 8]
                result = server.install(key, data)
                self.reply(200, {"successful": {"0": result}}, {"Last-Modified-Version": server.version})
            elif path.startswith("/storage/"):
                assert body.startswith(b"prefix") and body.endswith(b"suffix")
                key = path.rsplit("/", 1)[-1]
                server.pending[key] = body[len(b"prefix"):-len(b"suffix")]
                self.reply(201)
            elif path.endswith("/file"):
                key = path.split("/")[-2]
                if self.headers.get("If-None-Match") != "*" or key in server.files:
                    self.reply(412)
                    return
                form = parse_qs(body.decode())
                if "upload" in form:
                    assert form["upload"] == [key]
                    body = server.pending.pop(key)
                    server.files[key] = body
                    data = server.items[key]["data"]
                    server.install(key, data | {"md5": hashlib.md5(body, usedforsecurity=False).hexdigest()})
                    self.reply(204)
                else:
                    self.reply(200, {"url": f"https://fixture-storage.invalid/storage/upload/{key}",
                                     "contentType": "application/octet-stream", "prefix": "prefix",
                                     "suffix": "suffix", "uploadKey": key})
            else:
                self.reply(404)


class SyntheticFreePDF:
    def __init__(self):
        self.fetches = []

    def get(self, doi):
        self.fetches.append(doi)
        return PDF


def run_server(server):
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()

    def close():
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)

    return close


def discovered(path, *, conflict=False):
    store = Store(path)
    store.save(DEMO)
    store.enqueue("backfill")
    collect(store, Provider(), store.claim())
    store.add_seed({"pmid": "900000101", "title": "Fixture seed", "reason": "Synthetic",
                    "direction": "Fixture"})
    citations = FakeCitations()
    records = [record("europepmc", "MED:fixture", pmid=PMID, doi=DOI)]
    if conflict:
        records.append(record("europepmc", "MED:conflicting", pmid=PMID, doi=OTHER_DOI))
    citations.add("900000101", "europepmc", "forward", [{"total": len(records), "records": tuple(records)}])
    store.enqueue_citation()
    collect_citations(store, citations, store.claim_citation())
    return store


@unittest.skipUnless(shutil.which("pdfinfo"), "Zotero PDF verification requires pdfinfo")
class ZoteroTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.path = self.directory / "inbox.sqlite3"
        self.store = discovered(self.path)
        self.work_id = self.store.work_id(PMID)
        self.library = FixtureLibrary()
        self.addCleanup(run_server(self.library))
        self.free = SyntheticFreePDF()
        self.api = LoopbackAPI(self.library.base)
        self.sync = ZoteroSync(self.store, self.api, writable=True, free_pdf=self.free)
        self.browser = build_opener(ProxyHandler({}))

    def select(self):
        self.store.decide(self.work_id, "included", zotero_library=LIBRARY)

    def retry(self, fetch=False):
        self.store.queue_zotero(self.work_id, LIBRARY, fetch_pdf=fetch)
        self.sync.wake.set()

    def state(self):
        with self.store.connection() as db:
            return dict(db.execute("SELECT * FROM zotero_sync WHERE work_id=?", (self.work_id,)).fetchone())

    def assert_evidence(self, counts, paths=2):
        self.assertEqual(self.library.counts(), counts)
        _, decisions, works, _, discovery, _ = self.store.view("all", history=True)
        self.assertEqual(decisions, {"included": 1})
        self.assertEqual(len(works), 1)
        self.assertEqual(len(discovery[self.work_id]), paths)
        with self.store.connection() as db:
            events = list(db.execute("SELECT decision FROM reading_event WHERE work_id=?", (self.work_id,)))
        self.assertEqual([row[0] for row in events], ["included"])

    def app(self, sync):
        worker = Worker(self.store, None, 0, tracking_interval=0)
        server = InboxServer(0, self.store, worker, zotero=sync)
        self.addCleanup(run_server(server))
        thread = Thread(target=sync.run, daemon=True)
        thread.start()

        def stop():
            sync.stop.set()
            sync.wake.set()
            thread.join(timeout=3)

        self.addCleanup(stop)
        return server, f"http://127.0.0.1:{server.server_port}"

    def wait_state(self, state):
        deadline = monotonic() + 8
        while monotonic() < deadline and self.state()["state"] != state:
            sleep(0.015)
        self.assertEqual(self.state()["state"], state)

    def test_http_two_paths_reuse_existing_pdf_under_read_only_mode(self):
        self.library.parent()
        self.library.attachment()
        before = self.library.counts()
        read = ZoteroSync(self.store, self.api)
        server, base = self.app(read)
        body = urlencode({"csrf": server.token, "work": self.work_id, "decision": "included"}).encode()
        with self.browser.open(Request(base + "/decision", data=body), timeout=3) as response:
            self.assertEqual(response.status, 200)
        self.wait_state("ready")
        html = self.browser.open(base).read().decode()
        for expected in (f"zotero.org/{LIBRARY}/items/{MAIN}", "打开 PDF", "PDF 已核验", "PubMed",
                         "Europe PMC", "另有 1 条发现路径"):
            self.assertIn(expected, html)
        with self.browser.open(base + f"/fulltext/{self.work_id}") as response:
            self.assertEqual(response.headers.get_content_type(), "application/pdf")
            self.assertEqual(response.read(), PDF)
            self.assertIn("no-store", response.headers["Cache-Control"])
        self.retry()
        self.wait_state("ready")
        self.assert_evidence(before)
        self.assertEqual(before, (1, 1, 1, 0))
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))

        del self.library.files[ATTACHMENT]
        with self.assertRaises(HTTPError) as unavailable:
            self.browser.open(base + f"/fulltext/{self.work_id}")
        self.assertEqual(unavailable.exception.code, 404)
        unavailable.exception.close()
        self.wait_state("unreadable")
        self.assertNotIn("打开 PDF", self.browser.open(base).read().decode())

    def test_missing_pdf_acquired_once_and_never_uses_assistance(self):
        self.library.parent()
        before = self.library.counts()
        self.select()
        server, base = self.app(self.sync)
        self.wait_state("missing")
        self.assert_evidence(before)
        with self.browser.open(base) as response:
            self.assertIn("免费获取全文", response.read().decode())
        body = urlencode({"csrf": server.token, "work": self.work_id}).encode()
        with self.browser.open(Request(base + "/zotero-fetch", data=body)) as response:
            self.assertEqual(response.status, 200)
        self.wait_state("ready")
        self.assertEqual(self.sync.open_pdf(self.work_id), PDF)
        self.retry(fetch=True)
        self.wait_state("ready")
        self.assertEqual(self.free.fetches, [DOI])
        self.assert_evidence((1, 1, 1, 0))
        self.assertEqual(before, (1, 0, 0, 0))

    def test_conflicting_identifiers_and_unreadable_files_do_not_write(self):
        self.library.parent(doi=OTHER_DOI)
        before = self.library.counts()
        self.select()
        self.sync.step()
        self.assertEqual(self.state()["state"], "review")
        self.assert_evidence(before)
        self.library.parent()
        self.library.parent(key="ARTICL23", pmid="", doi=DOI)
        self.retry()
        self.sync.step()
        self.assertEqual(self.state()["state"], "review")
        del self.library.items["ARTICL23"]
        self.library.attachment(body=b"%PDF-html-disguised")
        self.retry(fetch=True)
        self.sync.step()
        self.assertEqual(self.state()["state"], "unreadable")
        self.assertEqual(self.free.fetches, [])
        self.assert_evidence((1, 1, 1, 0))
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))

    def test_linked_file_must_resolve_to_readable_pdf_under_configured_root(self):
        self.library.parent()
        linked = self.directory / "linked"
        linked.mkdir()
        inside = linked / "linked.pdf"
        inside.write_bytes(PDF)
        outside = self.directory / "outside.pdf"
        outside.write_bytes(PDF)
        self.library.attachment(body=None, linkMode="linked_file", path="attachments:linked.pdf")
        self.select()
        self.sync.step()
        self.assertEqual(self.state()["state"], "unreadable")
        self.sync.api = LoopbackAPI(self.library.base, linked_root=linked)
        self.retry()
        self.sync.step()
        self.assertEqual(self.sync.open_pdf(self.work_id), PDF)
        inside.unlink()
        inside.symlink_to(outside)
        self.assertIsNone(self.sync.open_pdf(self.work_id))
        self.assertEqual(self.state()["state"], "unreadable")
        self.assert_evidence((1, 1, 0, 0))

    def test_process_exit_on_both_sides_of_parent_and_attachment_writes(self):
        self.select()
        self.retry(fetch=True)
        code = """
from inbox.test_zotero import *
stage = sys.argv[3]
api = LoopbackAPI(sys.argv[2])
create = api.create
upload = api.upload_pdf
def write_item(data, version):
    if stage == 'before':
        os._exit(73)
    item = create(data, version)
    if stage == data['itemType']:
        os._exit(73)
    return item
def write_file(*args):
    upload(*args)
    if stage == 'file':
        os._exit(73)
api.create = write_item
api.upload_pdf = write_file
ZoteroSync(Store(sys.argv[1]), api, writable=True, free_pdf=SyntheticFreePDF()).step()
"""
        states = [
            ("before", (0, 0, 0, 0)),
            ("journalArticle", (1, 0, 0, 0)),
            ("attachment", (1, 1, 0, 0)),
            ("file", (1, 1, 1, 0)),
        ]
        for stage, counts in states:
            with self.subTest(stage=stage):
                result = subprocess.run([sys.executable, "-c", code, str(self.path), self.library.base, stage],
                                        check=False, timeout=12)
                self.assertEqual(result.returncode, 73)
                self.assertEqual(self.state()["state"], "queued")
                if stage == "journalArticle":
                    self.assertIsNone(self.state()["item_key"])
                self.assert_evidence(counts)
        reopened = ZoteroSync(Store(self.path), self.api, writable=True, free_pdf=self.free)
        self.assertTrue(reopened.step())
        self.assertEqual(self.state()["state"], "ready")
        self.assertEqual(reopened.open_pdf(self.work_id), PDF)
        self.assertEqual(self.free.fetches, [])
        self.assert_evidence((1, 1, 1, 0))
        self.assertEqual(sum("/items" == path.removeprefix("/" + LIBRARY)
                             for method, path in self.library.calls if method == "POST"), 2)

    def test_two_independent_radar_instances_use_remote_version_to_prevent_duplicate_parent(self):
        other = discovered(self.directory / "other.sqlite3")
        other_id = other.work_id(PMID)
        other.decide(other_id, "included", zotero_library=LIBRARY)
        parallel = ZoteroSync(other, LoopbackAPI(self.library.base), writable=True)
        self.select()
        self.library.write_barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(self.sync.step), pool.submit(parallel.step)
            self.assertTrue(first.result(timeout=12))
            self.assertTrue(second.result(timeout=12))
        self.library.write_barrier = None
        self.retry()
        other.queue_zotero(other_id, LIBRARY)
        self.sync.step()
        parallel.step()
        with other.connection() as db:
            second_key, status = db.execute("SELECT item_key,state FROM zotero_sync").fetchone()
        self.assertEqual((second_key, status), (self.state()["item_key"], "missing"))
        self.assert_evidence((1, 0, 0, 0))

    def test_competing_attachment_creates_and_retries_leave_one_file(self):
        self.library.parent()
        other = discovered(self.directory / "other.sqlite3")
        other_id = other.work_id(PMID)
        other.decide(other_id, "included", zotero_library=LIBRARY)
        other.queue_zotero(other_id, LIBRARY, fetch_pdf=True)
        parallel = ZoteroSync(other, LoopbackAPI(self.library.base), writable=True, free_pdf=self.free)
        self.select()
        self.retry(fetch=True)
        self.library.write_barrier = Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.submit(self.sync.step), pool.submit(parallel.step)
            self.assertTrue(first.result(timeout=12))
            self.assertTrue(second.result(timeout=12))
        self.library.write_barrier = None
        self.retry()
        other.queue_zotero(other_id, LIBRARY)
        self.sync.step()
        parallel.step()
        self.assertEqual(self.sync.open_pdf(self.work_id), PDF)
        self.assertEqual(parallel.open_pdf(other_id), PDF)
        self.assert_evidence((1, 1, 1, 0))
        self.assertEqual(len(self.free.fetches), 2)

    def test_internal_identity_conflict_stops_all_zotero_requests(self):
        store = discovered(self.directory / "conflict.sqlite3", conflict=True)
        store.decide(store.work_id(PMID), "included", zotero_library=LIBRARY)
        self.assertTrue(ZoteroSync(store, self.api, writable=True, free_pdf=self.free).step())
        with store.connection() as db:
            self.assertEqual(db.execute("SELECT identity FROM work").fetchone()[0], "review")
            self.assertEqual(db.execute("SELECT state FROM zotero_sync").fetchone()[0], "review")
        self.assertEqual(self.library.calls, [])
        self.assertEqual(self.free.fetches, [])

    def test_api_permission_failure_stops_additional_attempts(self):
        self.library.denied = True
        self.select()
        self.sync.step()
        self.assertEqual(self.state()["state"], "failed")
        self.assertIn("拒绝", self.state()["detail"])
        self.retry()
        self.library.denied = False
        self.assertFalse(self.sync.step())
        self.assertEqual(self.library.counts(), (0, 0, 0, 0))
        self.assertTrue(ZoteroSync(self.store, LoopbackAPI(self.library.base)).step())
        self.assertEqual(self.state()["state"], "not_found")

    def test_free_cli_adapter_requires_doi_evidence_and_does_not_inherit_zotero_key(self):
        script = self.directory / "synthetic-ablesci"
        fixture = self.directory / "fixture.pdf"
        fixture.write_bytes(PDF)
        script.write_text(f"""#!{sys.executable}
import hashlib, json, os, pathlib, sys
args = sys.argv[1:]
assert 'ZOTERO_API_KEY' not in os.environ
if args == ['--version']:
    print('ablesci, version 0.5.0')
    sys.exit()
assert args[:3] == ['fetch', '--no-browser', '--no-supp']
assert args[-2:] == ['--', '{DOI}']
directory = pathlib.Path(args[args.index('--output-dir') + 1])
assert not pathlib.Path(args[args.index('--config') + 1]).exists()
body = pathlib.Path({str(fixture)!r}).read_bytes()
pdf = directory / 'test.pdf'
pdf.write_bytes(body)
pathlib.Path(args[args.index('--manifest') + 1]).write_text(json.dumps({{'papers': [{{
  'doi': args[-1], 'status': 'downloaded', 'file_path': str(pdf),
  'verification': {{'identity': 'doi_matched', 'sha256': hashlib.sha256(body).hexdigest()}}
}}]}}))
""")
        script.chmod(0o700)
        with patch.dict(os.environ, {"ZOTERO_API_KEY": "synthetic-secret"}):
            acquisition = FreePDF(str(script), self.directory, self.api.pdfinfo)
            self.assertEqual(acquisition.get(DOI), PDF)
        script.write_text(script.read_text().replace("'doi_matched'", "'unverified'"))
        with self.assertRaises(IdentityReview):
            acquisition.get(DOI)
        self.assertEqual(list(self.directory.glob("radar-pdf-*")), [])

    def test_upgrade_and_restore_keep_source_facts_and_leave_zotero_opt_in(self):
        self.store.decide(self.work_id, "included")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TABLE zotero_sync")
            db.execute("PRAGMA user_version=5")
        before, after, recovered = (self.directory / filename for filename in
                                     ("before.sqlite3", "after.sqlite3", "recovered.sqlite3"))
        copy_database(self.path, before)
        copy_database(before, after, upgrade=True)
        self.assertTrue(reconcile(before, after, upgrade=True)["matches"])
        copy_database(before, recovered)
        self.assertTrue(reconcile(before, recovered)["matches"])
        upgraded = Store(after)
        with upgraded.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM zotero_sync").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT decision FROM work").fetchone()[0], "included")
            self.assertEqual(db.execute("SELECT count(*) FROM discovery").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM citation_path").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
