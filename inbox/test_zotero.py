"""Synthetic #25 acceptance tests with an isolated loopback Zotero API fixture."""

import hashlib
import json
import mimetypes
import os
import shutil
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from email.utils import formatdate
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
from .test_classification import decision_revision
from .maintenance import copy_database, reconcile
from .monitor import Monitor
from .store import Store
from .test_citations import FakeCitations, record
from .test_classification import form_snapshot
from .test_inbox import Provider
from .worker import Worker, collect, collect_citations
from .zotero import FREE_TAG, FreePDF, IdentityReview, ZoteroSync, pdf_role
from .zotero_api import NoRedirect, ZoteroAPI

DOI = "10.5555/radar25"
OTHER_DOI = "10.5555/radar25-other"
PMID = "900000000"
LIBRARY = "groups/42"
MAIN = "ARTICL22"
ATTACHMENT = "ATTACH22"


def fixture_pdf():
    PDF = b"%PDF-1.4\n"
    contents = b"BT /F1 12 Tf 20 110 Td (Radar synthetic PDF) Tj ET"
    objects = (b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200]"
               b" /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               f"<< /Length {len(contents)} >>\nstream\n".encode() + contents + b"\nendstream")
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(PDF))
        PDF += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(PDF)
    PDF += b"xref\n0 6\n0000000000 65535 f \n"
    PDF += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    return PDF + f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()


PDF = fixture_pdf()


class LoopbackAPI(ZoteroAPI):
    """Reuse the production HTTP protocol with transport restricted to the fixture."""

    def __init__(self, base, linked_root=None, *, library_type="group"):
        super().__init__(library_type, "42", "fixture-key", shutil.which("pdfinfo"), linked_root=linked_root)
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
        self.pages = []
        self.version = 0
        self.write_barrier = None
        self.denied = False
        self.disconnect_once = None
        self.truncate_once = None
        self.reply_once = None

    def install(self, key, data):
        self.version += 1
        item = {"key": key, "version": self.version, "data": data | {"key": key, "version": self.version},
                "links": {"alternate": {"href": f"https://www.zotero.org/{LIBRARY}/items/{key}"}}}
        self.items[key] = item
        return item

    def parent(self, key=MAIN, doi=DOI, pmid=PMID):
        return self.install(key, {"itemType": "journalArticle", "title": "Synthetic article " + pmid,
                                  "DOI": doi or "", "extra": f"PMID: {pmid}" if pmid else ""})

    def attachment(self, body=PDF, *, key=ATTACHMENT, **fields):
        data = {"itemType": "attachment", "parentItem": MAIN, "linkMode": "imported_file",
                "title": "Full Text PDF", "filename": "original.pdf", "contentType": "application/pdf"}
        if body is not None:
            data["md5"] = hashlib.md5(body, usedforsecurity=False).hexdigest()
            self.files[key] = body
        return self.install(key, data | fields)

    def counts(self):
        attachments = sum(item["data"]["itemType"] == "attachment" for item in self.items.values())
        requests = sum("/request" in path for _, path in self.calls)
        return len(self.items) - attachments, attachments, len(self.files), requests

    def attachment_counts(self, *, trashed):
        keys = [key for key, item in self.items.items() if item["data"]["itemType"] == "attachment"
                and bool(item["data"].get("deleted")) == trashed]
        return len(keys), sum(key in self.files for key in keys)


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
        api = path.startswith(("/" + LIBRARY + "/", "/users/42/"))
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
            if server.disconnect_once == path.path:
                server.disconnect_once = None
                self.close_connection = True
                return
            if server.reply_once and server.reply_once[0] == path.path:
                _, status, headers = server.reply_once
                server.reply_once = None
                self.reply(status, headers=headers)
                return
            if path.path.startswith("/storage/"):
                body = server.files[path.path.rsplit("/", 1)[-1]]
                if server.truncate_once == path.path:
                    server.truncate_once = None
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body[:len(body) // 2])
                else:
                    self.reply(200, body)
                return
            parts = path.path.removeprefix(f"/{LIBRARY}/items/").removeprefix("/users/42/items/").split("/")
            key = parts[0]
            if key == "top" or parts[-1] == "children":
                query = parse_qs(path.query)
                assert query["includeTrashed"] == ["1"]
                server.pages.append((key, int(query["start"][0])))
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


def cite(store, *records):
    citations = FakeCitations()
    citations.add("900000101", "europepmc", "forward", [{"total": len(records), "records": records}])
    store.enqueue_citation()
    collect_citations(store, citations, store.claim_citation())


def discovered(path, *, conflict=False, separate=False):
    store = Store(path)
    store.save(DEMO)
    store.enqueue("backfill")
    collect(store, Provider(), store.claim())
    store.add_seed({"pmid": "900000101", "title": "Fixture seed", "reason": "Synthetic",
                    "direction": "Fixture"})
    records = [record("europepmc", "MED:fixture", pmid=None if separate else PMID, doi=DOI)]
    if conflict:
        records.append(record("europepmc", "MED:conflicting", pmid=PMID, doi=OTHER_DOI))
    cite(store, *records)
    return store


class PDFRoleTest(unittest.TestCase):
    def test_file_format_and_role_evidence(self):
        cases = (
            ("download MIME with PDF URL", "main", {"contentType": "application/force-download",
                                                    "url": "https://publisher.invalid/article.PDF?download=1"}),
            ("opaque download", "main", {"contentType": "application/force-download",
                                         "url": "https://publisher.invalid/delivery"}),
            ("opaque import with missing MIME", "main", {"url": "https://publisher.invalid/delivery"}),
            ("generic CSV", None, {"filename": "data.CSV", "contentType": "binary/octet-stream",
                                    "title": "Data package"}),
            ("CSV without MIME", None, {"filename": "data.csv", "title": "Data package"}),
            ("CSV MIME without filename", None, {"contentType": "text/csv"}),
            ("HTML snapshot without MIME", None, {"filename": "snapshot.html", "title": "Snapshot"}),
            ("linked non-PDF path", None, {"linkMode": "linked_file", "path": "attachments:tables/data.tsv"}),
            ("stored PDF filename", "main", {"filename": "article.PDF", "contentType": "application/octet-stream"}),
            ("linked PDF path", "main", {"linkMode": "linked_file", "path": "attachments:article.pdf"}),
            ("PDF MIME and parent title", "main", {"contentType": "Application/PDF; charset=binary",
                                                   "title": "Synthetic article"}),
            ("PDF MIME without main title", "unknown", {"contentType": "application/pdf", "title": "Data package"}),
            ("PDF URL without main title", "unknown", {"url": "https://publisher.invalid/article.pdf",
                                                      "title": "Untitled"}),
            ("PDF URL with supplement title", "supplement", {"url": "https://publisher.invalid/article.pdf",
                                                            "title": "Supporting Information"}),
            ("main title with supplement URL", "unknown", {"contentType": "application/force-download",
                                                           "url": "https://publisher.invalid/%73upplement/download"}),
            ("PDF MIME with CSV filename", "unknown", {"contentType": "application/pdf", "filename": "data.csv"}),
            ("PDF filename with CSV MIME", "unknown", {"contentType": "text/csv", "filename": "article.pdf"}),
            ("PDF URL with CSV MIME", "unknown", {"contentType": "text/csv",
                                                   "url": "https://publisher.invalid/article.pdf"}),
            ("PDF filename with conflicting stored path", "unknown", {"filename": "article.pdf",
                                                                     "path": "data.csv"}),
            ("URL suffix does not type stored file", "unknown", {"url": "https://publisher.invalid/data.csv",
                                                                "title": "Data package"}),
            ("unknown filename suffix", "unknown", {"filename": "data.custom", "title": "Data package"}),
            ("unknown MIME and no PDF format evidence", "unknown", {"contentType": "application/x-custom"}),
            ("unknown MIME with PDF name", "main", {"contentType": "application/x-custom",
                                                   "filename": "article.pdf"}),
            ("generic binary name allows PDF verification", "main", {"contentType": "application/octet-stream",
                                                                      "filename": "download.bin"}),
            ("download MIME with opaque name", "main", {"contentType": "application/x-download",
                                                         "filename": "download.custom"}),
            ("vendor media MIME with opaque name", None, {"contentType": "Video/vnd.fixture+mp4; codecs=fixture"}),
            ("unknown media placeholder", "unknown", {"contentType": "video/unknown"}),
            ("media wildcard", "unknown", {"contentType": "video/*"}),
            ("PDF alias", "main", {"contentType": "application/x-pdf"}),
            ("compressed PDF name", None, {"filename": "article.PDF.GZ"}),
            ("compressed PDF name with PDF MIME", "unknown", {"filename": "article.pdf.xz",
                                                              "contentType": "application/pdf"}),
            ("compressed PDF name with PDF URL", "unknown", {"filename": "article.pdf.zst",
                                                             "url": "https://publisher.invalid/article.pdf"}),
            ("compressed URL cannot classify stored PDF", "main", {"filename": "article.pdf",
                                                                   "url": "https://publisher.invalid/article.pdf.gz"}),
            ("external link", None, {"linkMode": "linked_url", "contentType": "application/pdf"}),
            ("trashed file", None, {"deleted": 1, "contentType": "application/pdf"}),
        )
        parent = {"key": MAIN, "data": {"title": "Synthetic article"}}
        base = {"itemType": "attachment", "parentItem": MAIN, "linkMode": "imported_url", "title": "Full Text PDF"}
        for case, expected, fields in cases:
            with self.subTest(case=case):
                self.assertEqual(pdf_role({"data": base | fields}, parent), expected)

    def test_concrete_formats_in_mime_and_stored_name(self):
        parent = {"key": MAIN, "data": {"title": "Synthetic article"}}
        base = {"itemType": "attachment", "parentItem": MAIN, "linkMode": "imported_file", "title": "Full Text PDF"}
        for mime, name in (("audio/opus", "clip.OPUS"), ("video/mp4", "video.MP4"),
                           ("image/avif", "image.avif"), ("text/markdown", "notes.md"),
                           ("model/gltf-binary", "model.glb"),
                           ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "report.docx"),
                           ("application/vnd.ms-powerpoint", "slides.ppt"),
                           ("application/x-7z-compressed", "data.7z"), ("application/zip", "data.zip"),
                           ("application/x-bzip2", "data.TAR.BZ2")):
            for content_type, filename, expected in (
                (mime, "opaque", None), (mime, name, None), ("application/force-download", name, None),
                (None, name, None), (mime, "article.pdf", "unknown"), ("application/pdf", name, "unknown"),
            ):
                with self.subTest(mime=mime, content_type=content_type, filename=filename):
                    child = {"data": base | {"contentType": content_type, "filename": filename}}
                    self.assertEqual(pdf_role(child, parent), expected)

    def test_global_mime_changes_do_not_affect_attachment_format(self):
        parent = {"key": MAIN, "data": {"title": "Synthetic article"}}
        base = {"itemType": "attachment", "parentItem": MAIN, "linkMode": "imported_file", "title": "Full Text PDF"}
        with patch.dict(mimetypes.types_map, {".mp4": "application/pdf", ".custom": "video/mp4"}):
            video = {"data": base | {"filename": "video.mp4"}}
            unknown = {"data": base | {"filename": "unknown.custom", "title": "Untitled"}}
            self.assertIsNone(pdf_role(video, parent))
            self.assertEqual(pdf_role(unknown, parent), "unknown")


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

    def state(self, work_id=None):
        with self.store.connection() as db:
            return dict(db.execute("SELECT * FROM zotero_sync WHERE work_id=?",
                                   (work_id or self.work_id,)).fetchone())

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

    def wait_state(self, state, work_id=None):
        deadline = monotonic() + 8
        while monotonic() < deadline and self.state(work_id)["state"] != state:
            sleep(0.015)
        self.assertEqual(self.state(work_id)["state"], state)

    def action(self, server, base, endpoint, work_id=None):
        body = urlencode({"csrf": server.token, "work": work_id or self.work_id}).encode()
        with self.browser.open(Request(base + endpoint, data=body), timeout=3) as response:
            self.assertEqual(response.status, 200)

    def test_monitoring_zotero_lists_each_shared_work_and_opens_its_recorded_pdf(self):
        journals = (("Gastroenterology", "0016-5085"), ("Gut", "0017-5749"), ("Microbiome", "2049-2618"))
        for name, issn in journals:
            Monitor(self.store).save_source(id=name.lower(), kind="journal", name=name, locator=issn,
                                            start="2026-12-09", expected_revision=0)
        b = self.store.for_topic(2)
        b.save(dict(DEMO, name="Synthetic <B>", query="fixture-b"))
        provider = Provider(2)
        b.enqueue("backfill")
        collect(self.store, provider, self.store.claim())
        second_pmid = provider.ids[1]
        second_id = b.work_id(second_pmid)
        self.library.parent()
        self.library.attachment()
        second_item = self.library.parent(key="SECND222", doi=None, pmid=second_pmid)
        self.select()
        b.decide(self.work_id, "included", zotero_library=LIBRARY)
        b.decide(second_id, "included", zotero_library=LIBRARY)
        self.assertTrue(self.sync.step())
        self.assertTrue(self.sync.step())
        self.store.save(dict(DEMO, query="revised synthetic topic"))
        server = InboxServer(0, self.store, Worker(self.store, None, 0), zotero=self.sync)
        self.addCleanup(run_server(server))
        base = f"http://127.0.0.1:{server.server_port}"

        def get(path):
            with self.browser.open(base + path, timeout=3) as response:
                return response.read().decode()

        def snapshot():
            with self.store.connection() as db:
                return tuple(db.iterdump())

        self.assertIn('href="/monitoring"', get("/"))
        database, calls = snapshot(), self.library.calls[:]
        with patch.object(Store, "refresh_triage", side_effect=AssertionError("GET ran triage")):
            monitoring = get("/monitoring")
            self.assertIn('href="/monitoring/zotero"', monitoring)
            for name, issn in journals:
                self.assertIn(f"<h3>{name}</h3>", monitoring)
                self.assertIn(issn, monitoring)
            html = get("/monitoring/zotero")
            self.assertEqual(get("/monitoring/zotero"), html)
        self.assertEqual(snapshot(), database)
        self.assertEqual(self.library.calls, calls)
        self.assertEqual(self.free.fetches, [])
        self.assertFalse(self.sync.wake.is_set())
        self.assertEqual(html.count('<li class="paper">'), 2)
        self.assertIn(f"主题 A · {DEMO['name']}、主题 B · Synthetic &lt;B&gt;", html)
        item_url = self.state()["item_url"]
        pdf_link = f"/fulltext/{self.work_id}"
        self.assertEqual(html.count(f'href="{item_url}"'), 1)
        self.assertEqual(html.count(f'href="{pdf_link}"'), 1)
        self.assertIn(f'href="{second_item["links"]["alternate"]["href"]}"', html)
        self.assertNotIn(f"/fulltext/{second_id}", html)
        self.assertIn("全文缺失", html)
        self.assertIn("已有 PDF 附件记录，打开时核验", html)
        for private in ("<form", "/zotero-sync", "/zotero-fetch", "PDF 已核验", server.token, ATTACHMENT):
            self.assertNotIn(private, html)

        # Resolve the emitted item path against the loopback Web API fixture.
        item_request = Request(self.library.base + urlsplit(item_url).path,
                               headers={"Zotero-API-Key": "fixture-key"})
        with self.browser.open(item_request, timeout=3) as response:
            self.assertEqual(json.load(response)["key"], MAIN)
        with self.browser.open(base + pdf_link, timeout=3) as response:
            self.assertEqual(response.headers.get_content_type(), "application/pdf")
            self.assertEqual(response.read(), PDF)
        self.assertEqual(snapshot(), database)
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))

        inbox = get("/?topic=2&filter=included")
        self.assertIn(f'href="{pdf_link}"', inbox)
        self.assertIn('action="/zotero-sync"', inbox)
        self.assertIn('action="/zotero-fetch"', inbox)
        self.assertIn("PDF 已核验", inbox)

        self.store.save(dict(DEMO, name="Synthetic <B>", query="shared-name"))
        same_name = get("/monitoring/zotero")
        self.assertIn("主题 A · Synthetic &lt;B&gt;、主题 B · Synthetic &lt;B&gt;</p>", same_name)
        with self.store.connection(write=True) as db:
            db.execute("UPDATE topic_work SET reading_conflict=1 WHERE work_id=? AND topic_id=2", (self.work_id,))
        conflicted = get("/monitoring/zotero")
        self.assertIn("主题 A · Synthetic &lt;B&gt;、主题 B · Synthetic &lt;B&gt;（决定待核）", conflicted)
        self.assertEqual(conflicted.count(f'href="{pdf_link}"'), 1)
        with self.browser.open(base + pdf_link, timeout=3) as response:
            self.assertEqual(response.read(), PDF)
        del self.library.files[ATTACHMENT]
        self.assertIn(f'href="{pdf_link}"', get("/monitoring/zotero"))
        self.assert_fulltext_unavailable(base + pdf_link, detail="PDF 文件缺失")
        self.assertNotIn(f'href="{pdf_link}"', get("/monitoring/zotero"))

    def test_monitoring_zotero_and_direct_open_respect_binding_and_inclusion_scope(self):
        b = self.store.for_topic(2)
        b.save(dict(DEMO, name="Synthetic B", query="fixture-b"))
        provider = Provider(11)
        b.enqueue("backfill")
        collect(self.store, provider, self.store.claim())
        cases = ("unbound", "other-library", "decision-conflict", "identity-conflict", "stale",
                 "pending", "skipped", "unseen", "binding-conflict", "unsafe-url", "ready-with-conflict")
        ids = dict(zip(cases, (b.work_id(pmid) for pmid in provider.ids), strict=True))
        for case, work_id in ids.items():
            if case == "skipped":
                b.decide(work_id, "skipped")
            elif case not in ("pending", "unseen"):
                b.decide(work_id, "included")
        with self.store.connection(write=True) as db:
            db.execute("DELETE FROM topic_work WHERE work_id=?", (ids["unseen"],))
            db.execute("UPDATE topic_work SET reading_conflict=1 WHERE work_id=?", (ids["decision-conflict"],))
            db.execute("UPDATE work SET identity='review' WHERE id=?", (ids["identity-conflict"],))
            db.executemany("UPDATE work SET title=? WHERE id=?", ids.items())
            for (case, work_id), pmid in zip(ids.items(), provider.ids, strict=True):
                if case == "unbound":
                    continue
                library = "groups/88" if case == "other-library" else LIBRARY
                state = {"binding-conflict": "review", "unsafe-url": "missing"}.get(case, "ready")
                item_url = f"https://www.zotero.org/{library}/items/{MAIN}"
                if case == "unsafe-url":
                    item_url += "?token=private-marker"
                db.execute("""INSERT INTO zotero_sync(work_id,library,state,item_key,item_url,attachment_key,
                                                      conflicting_key,pmid,detail)
                              VALUES (?,?,?,?,?,?,?,?,?)""",
                           (work_id, library, state, MAIN, item_url, ATTACHMENT if state == "ready" else None,
                            "DUPLIC22" if case in ("binding-conflict", "ready-with-conflict") else None,
                            "999999999" if case == "stale" else pmid,
                            "/fixture/private-marker credential=fixture-key"))
        server = InboxServer(0, self.store, Worker(self.store, None, 0), zotero=self.sync)
        self.addCleanup(run_server(server))
        base = f"http://127.0.0.1:{server.server_port}"
        with self.browser.open(base + "/monitoring/zotero", timeout=3) as response:
            html = response.read().decode()
        for case, work_id in ids.items():
            with self.subTest(case=case):
                if case in ("pending", "skipped", "unseen"):
                    self.assertNotIn(f"<h3>{case}</h3>", html)
                else:
                    self.assertIn(f"<h3>{case}</h3>", html)
                self.assert_fulltext_unavailable(base + f"/fulltext/{work_id}")
        self.assertEqual(html.count("当前库尚无可用绑定记录"), 3)
        self.assertEqual(html.count("请先核对文献身份和阅读决定"), 2)
        self.assertIn("Zotero · 待核对", html)
        for private in ("/fulltext/", "zotero.org/", "private-marker", "groups/88", "fixture-key", ATTACHMENT):
            self.assertNotIn(private, html)
        self.assertEqual(self.library.calls, [])
        self.assertEqual(self.free.fetches, [])

        server.zotero = None
        with self.browser.open(base + "/monitoring/zotero", timeout=3) as response:
            html = response.read().decode()
        self.assertIn("Zotero 当前未配置", html)
        self.assertNotIn("/fulltext/", html)
        self.assert_fulltext_unavailable(base + f"/fulltext/{ids['other-library']}")

    def test_public_group_alternate_uses_bound_group_id_on_both_pages(self):
        group_url = "https://www.zotero.org/groups/synthetic_public-group"
        alternate = f"{group_url}/items/{MAIN}"
        numeric = f"https://www.zotero.org/{LIBRARY}/items/{MAIN}"
        item = self.library.parent()
        item["library"] = {"type": "group", "id": 42, "name": "Synthetic Public Group",
                           "links": {"alternate": {"href": group_url, "type": "text/html"}}}
        item["links"] = {"self": {"href": f"https://api.zotero.org/{LIBRARY}/items/{MAIN}",
                                  "type": "application/json"},
                         "alternate": {"href": alternate, "type": "text/html"}}
        self.select()
        self.assertTrue(self.sync.step())
        self.assertEqual(self.state()["item_url"], alternate)
        server = InboxServer(0, self.store, Worker(self.store, None, 0), zotero=self.sync)
        self.addCleanup(run_server(server))
        base = f"http://127.0.0.1:{server.server_port}"
        calls = self.library.calls[:]

        for saved_url, allowed in (
            (alternate, True), (numeric, True),
            (f"https://zotero.org/{LIBRARY}/historical-name/items/{MAIN}/", True),
            (f"https://www.zotero.org/groups/88/items/{MAIN}", False),
            (f"https://www.zotero.org/groups/88/synthetic_public-group/items/{MAIN}", False),
            (f"{group_url}/items/SECND222", False), (f"{group_url}/items/{MAIN}/file", False),
            (f"{group_url}/items/{MAIN}?token=fixture", False), (f"{numeric}#fixture", False),
            (numeric.replace("www.zotero.org", "www.zotero.org.fixture.invalid"), False),
            (numeric.replace("https://", "https://fixture@"), False),
        ):
            with self.subTest(saved_url=saved_url):
                with self.store.connection(write=True) as db:
                    db.execute("UPDATE zotero_sync SET item_url=? WHERE work_id=?", (saved_url, self.work_id))
                before = self.state()
                for page in ("/monitoring/zotero", "/?filter=included"):
                    with self.browser.open(base + page, timeout=3) as response:
                        html = response.read().decode()
                    if allowed:
                        self.assertEqual(html.count(f'href="{numeric}">Zotero 条目</a>'), 1, page)
                    else:
                        self.assertNotIn('>Zotero 条目</a>', html, page)
                    if saved_url != numeric:
                        self.assertNotIn(saved_url, html, page)
                self.assertEqual(self.state(), before)
                self.assertEqual(self.library.calls, calls)

    def test_personal_zotero_link_uses_current_library_on_explicit_open(self):
        api = LoopbackAPI(self.library.base, library_type="user")
        sync = ZoteroSync(self.store, api)
        item = self.library.parent()
        library_url = "https://www.zotero.org/current_user"
        canonical = f"{library_url}/items/{MAIN}"
        item["library"] = {"type": "user", "id": 42, "links": {"alternate": {"href": library_url}}}
        item["links"]["alternate"]["href"] = canonical
        self.store.decide(self.work_id, "included")
        with self.store.connection(write=True) as db:
            db.execute("""INSERT INTO zotero_sync(work_id,library,state,item_key,item_url,pmid,doi)
                          VALUES (?,?,'missing',?,?,?,?)""",
                       (self.work_id, api.library, MAIN, canonical, PMID, DOI))
        server = InboxServer(0, self.store, Worker(self.store, None, 0), zotero=sync)
        self.addCleanup(run_server(server))
        base = f"http://127.0.0.1:{server.server_port}"
        open_item = f"/zotero-item/{self.work_id}"
        no_redirect = build_opener(ProxyHandler({}), NoRedirect())

        def snapshot():
            with self.store.connection() as db:
                return tuple(db.iterdump())

        for saved_url in (canonical, f"https://www.zotero.org/different_user/items/{MAIN}"):
            with self.subTest(saved_url=saved_url):
                with self.store.connection(write=True) as db:
                    db.execute("UPDATE zotero_sync SET item_url=?", (saved_url,))
                before, calls = snapshot(), self.library.calls[:]
                with self.browser.open(base + "/monitoring/zotero", timeout=3) as response:
                    html = response.read().decode()
                self.assertIn(f'href="{open_item}"', html)
                self.assertNotIn(saved_url, html)
                self.assertEqual(self.library.calls, calls)
                with self.assertRaises(HTTPError) as redirected:
                    no_redirect.open(base + open_item, timeout=3)
                with redirected.exception as response:
                    self.assertEqual(response.code, 303)
                    self.assertEqual(response.headers["Location"], canonical)
                self.assertEqual(self.library.calls[len(calls):], [("GET", f"/users/42/items/{MAIN}")])
                self.assertEqual(snapshot(), before)

        before = snapshot()
        now = monotonic()
        path = f"/users/42/items/{MAIN}"
        with (patch("inbox.zotero_api.monotonic", side_effect=lambda: now),
              patch("inbox.zotero_api.time") as wall_clock):
            epoch = 1800000000
            wall_clock.time.return_value = epoch
            for status, headers, wait in (
                (429, {"Backoff": 7, "Retry-After": 11}, 11),
                (503, {"Retry-After": formatdate(epoch + 13, usegmt=True)}, 13),
                (503, {"Retry-After": "invalid-fixture"}, None),
                (503, None, None),
            ):
                with self.subTest(status=status, headers=headers):
                    if headers is None:
                        self.library.disconnect_once = path
                    else:
                        self.library.reply_once = (path, status, headers)
                    with self.assertRaises(HTTPError) as unavailable:
                        no_redirect.open(base + open_item, timeout=3)
                    with unavailable.exception as response:
                        self.assertEqual(response.code, status)
                        self.assertEqual(response.headers["Retry-After"], str(wait) if wait else None)
                        self.assertEqual(response.headers["Cache-Control"], "no-store")
                        self.assertIsNone(response.headers["Location"])
                        self.assertIn("刷新此页", response.read().decode())
                    self.assertEqual(snapshot(), before)
                    now += wait or 0
                    with self.assertRaises(HTTPError) as redirected:
                        no_redirect.open(base + open_item, timeout=3)
                    with redirected.exception as response:
                        self.assertEqual(response.code, 303)
                        self.assertEqual(response.headers["Location"], canonical)

            for fault in ("other-library", "wrong-identity", "missing", "invisible"):
                with self.subTest(fault=fault):
                    if fault == "other-library":
                        item["library"]["id"] = 88
                    elif fault == "wrong-identity":
                        item["library"]["id"] = 42
                        item["data"].update(DOI=OTHER_DOI, extra="PMID: 900000099")
                    elif fault == "missing":
                        del self.library.items[MAIN]
                    else:
                        self.library.reply_once = (path, 403, {})
                    with self.assertRaises(HTTPError) as unavailable:
                        no_redirect.open(base + open_item, timeout=3)
                    with unavailable.exception as response:
                        self.assertEqual(response.code, 404)
                        self.assertIsNone(response.headers["Location"])
                        self.assertIsNone(response.headers["Retry-After"])
                    self.assertEqual(snapshot(), before)

    def test_fulltext_rechecks_saved_binding_after_reading_pdf(self):
        self.library.parent()
        self.library.attachment()
        self.select()
        self.assertTrue(self.sync.step())
        server = InboxServer(0, self.store, Worker(self.store, None, 0), zotero=self.sync)
        self.addCleanup(run_server(server))
        url = f"http://127.0.0.1:{server.server_port}/fulltext/{self.work_id}"
        read_pdf = self.api.read_pdf

        for field, value in (("conflicting_key", "DUPLIC22"), ("item_key", "SECND222"),
                             ("attachment_key", "SECOND22")):
            with self.subTest(field=field):
                original = self.state()

                def change_binding(item):
                    result = read_pdf(item)
                    self.assertEqual(result[0], PDF)
                    with self.store.connection(write=True) as db:
                        db.execute(f"UPDATE zotero_sync SET {field}=? WHERE work_id=?", (value, self.work_id))
                    return result

                try:
                    with patch.object(self.api, "read_pdf", side_effect=change_binding) as opening:
                        self.assert_fulltext_unavailable(url)
                        opening.assert_called_once()
                    self.assertEqual(self.state(), original | {field: value})
                finally:
                    with self.store.connection(write=True) as db:
                        db.execute(f"UPDATE zotero_sync SET {field}=? WHERE work_id=?",
                                   (original[field], self.work_id))
        with self.browser.open(url, timeout=3) as response:
            self.assertEqual(response.headers.get_content_type(), "application/pdf")
            self.assertEqual(response.read(), PDF)

    def test_failed_pdf_read_only_updates_the_binding_it_used(self):
        self.library.parent()
        self.library.attachment()
        self.select()
        self.assertTrue(self.sync.step())
        server = InboxServer(0, self.store, Worker(self.store, None, 0), zotero=self.sync)
        self.addCleanup(run_server(server))
        url = f"http://127.0.0.1:{server.server_port}/fulltext/{self.work_id}"
        read_pdf = self.api.read_pdf
        del self.library.files[ATTACHMENT]

        for field, value in (("conflicting_key", "DUPLIC22"), ("item_key", "SECND222"),
                             ("attachment_key", "SECOND22")):
            with self.subTest(field=field):
                before = self.state()

                def fail_and_change_binding(item):
                    body, detail = read_pdf(item)
                    self.assertIsNone(body)
                    self.assertIn("PDF 文件缺失", detail)
                    with self.store.connection(write=True) as db:
                        db.execute(f"UPDATE zotero_sync SET {field}=? WHERE work_id=?", (value, self.work_id))
                    return body, detail

                try:
                    with patch.object(self.api, "read_pdf", side_effect=fail_and_change_binding) as opening:
                        self.assert_fulltext_unavailable(url)
                        opening.assert_called_once()
                    self.assertEqual(self.state(), before | {field: value})
                finally:
                    with self.store.connection(write=True) as db:
                        db.execute("""UPDATE zotero_sync SET state=:state, checked_at=:checked_at, detail=:detail,
                                      item_key=:item_key, attachment_key=:attachment_key,
                                      conflicting_key=:conflicting_key WHERE work_id=:work_id""", before)

        self.assert_fulltext_unavailable(url, detail="PDF 文件缺失")
        after = self.state()
        self.assertTrue(after["checked_at"])
        self.assertIn("PDF 文件缺失", after["detail"])
        self.assertEqual(after, before | {"state": "unreadable", "attachment_key": None,
                                         "checked_at": after["checked_at"], "detail": after["detail"]})

    def test_topic_decisions_and_retriage_share_the_same_read_only_binding(self):
        self.library.parent()
        self.library.attachment()
        b = self.store.for_topic(2)
        b_version = b.save(dict(DEMO, name="Synthetic B", query="fixture-b"))
        b.enqueue("backfill")
        collect(self.store, Provider(), self.store.claim())
        server, base = self.app(ZoteroSync(self.store, self.api))
        self.select()
        self.wait_state("ready")
        before = self.state()

        def post(action, **fields):
            if action == "/decision":
                fields["revision"] = decision_revision(get("/?topic=2&scope=history"), 2, self.work_id)
            body = urlencode({"csrf": server.token, "work": self.work_id, "topic": 2,
                              "scope": "history", **fields}).encode()
            with self.browser.open(Request(base + action, data=body), timeout=3) as response:
                self.assertIn("topic=2", response.url)
                return response.read().decode()

        def get(path):
            with self.browser.open(base + path, timeout=3) as response:
                return response.read().decode()

        html = post("/decision", decision="skipped")
        self.assertIn('class="decision skipped"', html)
        self.assertIn(f'href="/fulltext/{self.work_id}"', html)
        self.assertIn(f"zotero.org/{LIBRARY}/items/{MAIN}", html)
        for path, count in (("/?topic=2&scope=history&filter=skipped", 1),
                            ("/?topic=2&scope=history&filter=pending", 0),
                            ("/?topic=2&scope=history&arrival=period", 1),
                            ("/?scope=history&filter=included", 1)):
            self.assertEqual(get(path).count('<li class="paper">'), count, path)
        self.assertEqual(get("/catalog").count('<li class="paper">'), 1)
        self.assertIn("主题 A</a> · <a", get("/catalog"))
        snapshot = form_snapshot(get("/?topic=2&scope=history"), self.work_id)
        post("/classification", literature_type="technology", literature_tag="in_vitro",
             classification_snapshot=snapshot)
        post("/triage", version=b_version, tier="background", reason="Synthetic B decision")
        self.assertIn('class="decision pending"', post("/decision", decision="pending"))
        self.assertNotIn("Synthetic B decision", get("/?scope=history&filter=included"))
        for query in ("scope=history&filter=included", "topic=2&scope=history&filter=pending"):
            html = get(f"/?{query}&type=technology&tag=in_vitro")
            self.assertIn("技术与工程 · 体外实验（人工修订）", html)
            self.assertIn(f'href="/fulltext/{self.work_id}"', html)
        self.library.disconnect_once = f"/storage/read/{ATTACHMENT}"
        self.assert_fulltext_unavailable(base + f"/fulltext/{self.work_id}", status=503, detail="刷新此页")
        self.assertEqual(self.state(), before)
        self.assertIn("Synthetic B decision", get("/?topic=2&scope=history&filter=pending"))
        with self.browser.open(base + f"/fulltext/{self.work_id}", timeout=3) as response:
            self.assertEqual(response.read(), PDF)
        self.assertEqual(self.state(), before)
        self.assertEqual((before["item_key"], before["attachment_key"]), (MAIN, ATTACHMENT))
        self.assertEqual(self.store.view("all")[1], {"included": 1})
        self.assertEqual(b.view("all")[1], {"pending": 1})
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))

    def test_http_two_paths_reuse_existing_pdf_under_read_only_mode(self):
        self.library.parent()
        self.library.attachment()
        before = self.library.counts()
        read = ZoteroSync(self.store, self.api)
        server, base = self.app(read)
        revision = decision_revision(self.browser.open(base).read().decode(), 1, self.work_id)
        body = urlencode({"csrf": server.token, "topic": 1, "revision": revision,
                          "work": self.work_id, "decision": "included"}).encode()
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
        self.assert_fulltext_unavailable(base + f"/fulltext/{self.work_id}", detail="PDF 文件缺失")
        self.wait_state("unreadable")
        self.assertNotIn("打开 PDF", self.browser.open(base).read().decode())

    def test_fulltext_connection_failure_keeps_same_inbox_entry_and_binding(self):
        self.library.parent()
        self.library.attachment()
        self.select()
        _, base = self.app(ZoteroSync(self.store, self.api))
        self.wait_state("ready")
        binding = self.state()
        items, files = self.library.items.copy(), self.library.files.copy()
        page = base + "/?filter=included"
        link = f"/fulltext/{self.work_id}"
        with self.browser.open(page, timeout=3) as response:
            self.assertIn(f'href="{link}">打开 PDF</a>', response.read().decode())
        with self.browser.open(base + link, timeout=3) as response:
            original = response.read()
            self.assertEqual(original, PDF)

        for fault, path in (("disconnect_once", f"/{LIBRARY}/items/top"),
                            ("disconnect_once", f"/storage/read/{ATTACHMENT}"),
                            ("truncate_once", f"/storage/read/{ATTACHMENT}")):
            with self.subTest(fault=fault, path=path):
                setattr(self.library, fault, path)
                with self.assertRaises(HTTPError) as unavailable:
                    self.browser.open(base + link, timeout=3)
                with unavailable.exception as response:
                    self.assertEqual(response.code, 503)
                    self.assertEqual(response.headers.get_content_type(), "text/plain")
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    self.assertIn("刷新此页", response.read().decode())
                self.assertIsNone(getattr(self.library, fault))
                self.assertEqual(self.state(), binding)
                with self.browser.open(page, timeout=3) as response:
                    self.assertIn(f'href="{link}">打开 PDF</a>', response.read().decode())

                start = len(self.library.calls)
                with self.browser.open(base + link, timeout=3) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers.get_content_type(), "application/pdf")
                    self.assertEqual(response.read(), original)
                self.assertEqual(self.library.calls[start:], [
                    ("GET", f"/{LIBRARY}/items/top"),
                    ("GET", f"/{LIBRARY}/items/{MAIN}/children"),
                    ("GET", f"/{LIBRARY}/items/{ATTACHMENT}/file"),
                    ("GET", f"/storage/read/{ATTACHMENT}"),
                ])
        self.assertEqual(self.state(), binding)
        self.assertEqual(self.library.items, items)
        self.assertEqual(self.library.files, files)
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))
        self.assert_evidence((1, 1, 1, 0))

    def test_fulltext_upstream_429_and_503_keep_binding_and_respect_backoff(self):
        self.library.parent()
        self.library.attachment()
        self.select()
        read_only = ZoteroSync(self.store, self.api)
        _, base = self.app(read_only)
        self.wait_state("ready")
        binding = self.state()
        page = base + "/?filter=included"
        link = f"/fulltext/{self.work_id}"
        url = base + link
        now = monotonic()
        epoch = 1800000000
        with (patch("inbox.zotero_api.monotonic", side_effect=lambda: now),
              patch("inbox.zotero_api.time") as wall_clock):
            wall_clock.time.return_value = epoch
            for path, status, headers, wait in (
                (f"/{LIBRARY}/items/top", 429, {}, 5),
                (f"/{LIBRARY}/items/top", 429, {"Backoff": 7, "Retry-After": 11}, 11),
                (f"/{LIBRARY}/items/{MAIN}/children", 503, {}, 0),
                (f"/storage/read/{ATTACHMENT}", 503, {"Retry-After": 9}, 9),
                (f"/{LIBRARY}/items/top", 503, {"Retry-After": formatdate(epoch + 13, usegmt=True)}, 13),
            ):
                with self.subTest(path=path, status=status, wait=wait):
                    self.library.reply_once = (path, status, headers)
                    self.assert_fulltext_unavailable(url, status=status, detail="刷新此页", retry_after=wait or None)
                    self.assertIsNone(self.library.reply_once)
                    self.assertEqual(self.state(), binding)
                    with self.browser.open(page, timeout=3) as response:
                        self.assertIn(f'href="{link}">打开 PDF</a>', response.read().decode())
                    during = len(self.library.calls)
                    if wait:
                        now += wait - 1
                        self.assert_fulltext_unavailable(url, status=status, detail="等待约 1 秒后",
                                                         retry_after=1)
                        self.assertEqual(len(self.library.calls), during)
                        self.assertEqual(self.state(), binding)
                        now += 1
                    with self.browser.open(url, timeout=3) as response:
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.read(), PDF)
                    self.assertEqual(self.library.calls[during:], [
                        ("GET", f"/{LIBRARY}/items/top"),
                        ("GET", f"/{LIBRARY}/items/{MAIN}/children"),
                        ("GET", f"/{LIBRARY}/items/{ATTACHMENT}/file"),
                        ("GET", f"/storage/read/{ATTACHMENT}"),
                    ])
        self.assertEqual(self.state(), binding)
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))
        self.assert_evidence((1, 1, 1, 0))

    def test_legacy_fulltext_failure_is_recovered_by_inbox_sync(self):
        self.library.parent()
        self.library.attachment()
        self.select()
        server, base = self.app(ZoteroSync(self.store, self.api))
        self.wait_state("ready")
        # Prepare only the historical row shape. Recovery uses the application action.
        with self.store.connection(write=True) as db:
            db.execute("""UPDATE zotero_sync SET state='failed', attachment_key=NULL,
                              detail='无法连接 Zotero 或文件存储。' WHERE work_id=?""", (self.work_id,))
        self.assertEqual(self.state()["item_key"], MAIN)
        self.assertIsNone(self.state()["attachment_key"])
        link = f"/fulltext/{self.work_id}"
        self.assert_fulltext_unavailable(base + link)
        with self.browser.open(base + "/?filter=included", timeout=3) as response:
            html = response.read().decode()
        self.assertIn("补同步", html)
        self.assertNotIn(f'href="{link}"', html)

        self.library.attachment(key="ATTACH23")
        self.action(server, base, "/zotero-sync")
        self.wait_state("review")
        self.assertIn("多个正文候选", self.state()["detail"])
        self.assert_fulltext_unavailable(base + link)
        del self.library.files["ATTACH23"]
        self.library.install("ATTACH23", self.library.items["ATTACH23"]["data"] | {"deleted": 1})
        self.action(server, base, "/zotero-sync")
        self.wait_state("ready")
        self.assertEqual((self.state()["item_key"], self.state()["attachment_key"]), (MAIN, ATTACHMENT))
        with self.browser.open(base + link, timeout=3) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.read(), PDF)
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))
        self.assert_evidence((1, 2, 1, 0))

    def test_retry_checks_current_identity_file_and_permissions(self):
        self.library.parent()
        self.library.attachment()
        self.select()
        server, base = self.app(ZoteroSync(self.store, self.api))
        self.wait_state("ready")
        url = base + f"/fulltext/{self.work_id}"

        for case, status, detail, state in (
            ("identity", 404, "DOI/PMID 不一致", "review"),
            ("missing", 404, "PDF 文件缺失", "unreadable"),
            ("hash", 404, "校验值与 Zotero 附件记录不一致", "unreadable"),
            ("auth", 403, "拒绝访问", "failed"),
        ):
            with self.subTest(case=case):
                binding = self.state()
                self.library.reply_once = (f"/{LIBRARY}/items/top", 503, {})
                self.assert_fulltext_unavailable(url, status=503, detail="刷新此页")
                self.assertEqual(self.state(), binding)
                if case == "identity":
                    self.library.parent(doi=OTHER_DOI)
                elif case == "missing":
                    del self.library.files[ATTACHMENT]
                elif case == "hash":
                    self.library.files[ATTACHMENT] = PDF + b"\n% stale but parseable"
                else:
                    self.library.denied = True
                first_call = len(self.library.calls)
                self.assert_fulltext_unavailable(url, status=status, detail=detail)
                if case == "identity":
                    self.assertEqual(self.library.calls[first_call:], [("GET", f"/{LIBRARY}/items/top")])
                self.assertEqual((self.state()["state"], self.state()["attachment_key"]), (state, None))
                self.assertIn(detail, self.state()["detail"])
                if case == "auth":
                    self.assertTrue(self.api.denied)
                else:
                    self.library.parent()
                    self.library.files[ATTACHMENT] = PDF
                    self.action(server, base, "/zotero-sync")
                    self.wait_state("ready")
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))
        self.assert_evidence((1, 1, 1, 0))

    def test_open_checks_selection_again_after_concurrent_change(self):
        self.library.parent()
        self.library.attachment()
        self.select()
        _, base = self.app(ZoteroSync(self.store, self.api))
        url = base + f"/fulltext/{self.work_id}"
        top = self.api.top
        for disconnect in (False, True):
            with self.subTest(disconnect=disconnect):
                self.wait_state("ready")
                if disconnect:
                    self.library.disconnect_once = f"/{LIBRARY}/items/top"
                started, released = Barrier(2), Barrier(2)

                def wait_then_read():
                    started.wait(timeout=3)
                    released.wait(timeout=3)
                    return top()

                with patch.object(self.api, "top", side_effect=wait_then_read):
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        request = pool.submit(self.assert_fulltext_unavailable, url)
                        started.wait(timeout=3)
                        self.store.decide(self.work_id, "skipped", zotero_library=LIBRARY)
                        paused = self.state()
                        released.wait(timeout=3)
                        request.result(timeout=3)
                self.assertEqual(paused["state"], "paused")
                self.assertEqual(self.state(), paused)
                self.select()
        self.wait_state("ready")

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

    def test_supplement_before_main_and_changed_attachment_role_on_open(self):
        self.library.parent()
        self.library.attachment(PDF + b"\n% supplement", key="SUPPLE22",
                                title="Supplementary Material", filename="supplement.pdf")
        self.library.attachment()
        self.select()
        self.retry(fetch=True)
        self.sync.step()
        self.assertEqual((self.state()["state"], self.state()["attachment_key"]), ("ready", ATTACHMENT))
        self.assertEqual(self.sync.open_pdf(self.work_id), PDF)
        self.assertNotIn(("GET", "/storage/read/SUPPLE22"), self.library.calls)

        self.library.attachment(body=None, title="Data Package")
        self.assertIsNone(self.sync.open_pdf(self.work_id))
        self.assertEqual(self.state()["state"], "review")
        self.retry(fetch=True)
        self.sync.step()
        self.assertEqual(self.state()["state"], "review")
        self.assertEqual(self.free.fetches, [])
        self.assert_evidence((1, 2, 2, 0))
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))

    def test_multiple_named_main_pdfs_stay_in_review(self):
        self.library.parent()
        self.library.attachment()
        self.library.attachment(key="ATTACH23", title=self.library.items[MAIN]["data"]["title"])
        self.select()
        self.retry(fetch=True)
        self.sync.step()
        self.assertEqual(self.state()["state"], "review")
        self.assertIn("多个正文候选", self.state()["detail"])
        self.assertIsNone(self.sync.open_pdf(self.work_id))
        self.assertEqual(self.free.fetches, [])
        self.assert_evidence((1, 2, 2, 0))
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))

    def assert_fulltext_unavailable(self, url, *, status=404, detail="全文当前不可用", retry_after=None):
        with self.assertRaises(HTTPError) as unavailable:
            self.browser.open(url, timeout=3)
        with unavailable.exception as response:
            self.assertEqual(response.code, status)
            self.assertEqual(response.headers.get_content_type(), "text/plain")
            self.assertEqual(response.headers["Retry-After"], str(retry_after) if retry_after else None)
            self.assertIn(detail, response.read().decode())

    def test_imported_download_reuses_original_without_pdf_location_metadata(self):
        self.library.parent()
        self.library.attachment(linkMode="imported_url", filename="", contentType="",
                                url="https://publisher.invalid/download?file=article.pdf")
        before = self.library.counts()
        self.select()
        server, base = self.app(self.sync)
        fulltext = base + f"/fulltext/{self.work_id}"
        self.wait_state("ready")

        for url, mime in (("download?file=article.pdf", ""), ("delivery", None),
                          ("export/123", "application/octet-stream")):
            with self.subTest(url=url):
                data = self.library.items[ATTACHMENT]["data"].copy()
                data.pop("filename", None)
                data.pop("contentType", None)
                if mime is not None:
                    data["contentType"] = mime
                self.library.install(ATTACHMENT, data | {"url": "https://publisher.invalid/" + url})
                first_call = len(self.library.calls)
                self.action(server, base, "/zotero-fetch")
                self.wait_state("ready")
                self.assertEqual(self.state()["attachment_key"], ATTACHMENT)
                with self.browser.open(fulltext, timeout=3) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers.get_content_type(), "application/pdf")
                    self.assertEqual(response.read(), PDF)
                self.assertEqual(self.library.calls[first_call:].count(
                    ("GET", f"/{LIBRARY}/items/{ATTACHMENT}/file")), 2)
                self.assert_evidence(before)

        self.assertEqual(before, (1, 1, 1, 0))
        self.assertEqual(self.free.fetches, [])
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))

    def test_imported_pdf_with_download_mime_reuses_original(self):
        self.library.parent()
        source = "/publisher/article.pdf"
        attachment = self.library.attachment(linkMode="imported_url", contentType="application/force-download",
                                             url=self.library.base + source)
        data = attachment["data"].copy()
        del data["filename"]
        self.library.install(ATTACHMENT, data)
        before = self.library.items.copy()
        self.select()
        server, base = self.app(self.sync)
        self.wait_state("ready")
        original = ("GET", f"/{LIBRARY}/items/{ATTACHMENT}/file")
        self.assertEqual(self.state()["attachment_key"], ATTACHMENT)

        for action in (None, "/zotero-fetch", "/zotero-sync"):
            first_call = len(self.library.calls)
            if action:
                self.action(server, base, action)
                self.wait_state("ready")
            self.assertEqual(self.state()["attachment_key"], ATTACHMENT)
            with self.browser.open(base + f"/fulltext/{self.work_id}", timeout=3) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers.get_content_type(), "application/pdf")
                self.assertEqual(response.read(), PDF)
            self.assertEqual(self.library.calls[first_call:].count(original), 2 if action else 1)

        self.assertEqual(self.library.items, before)
        self.assert_evidence((1, 1, 1, 0))
        self.assertEqual(self.free.fetches, [])
        self.assertTrue(all(method == "GET" and path != source for method, path in self.library.calls))

    def test_video_does_not_block_read_only_open_or_sync(self):
        self.library.parent()
        self.library.attachment(linkMode="imported_url", url=self.library.base + "/publisher/article.pdf")
        self.select()
        server, base = self.app(ZoteroSync(self.store, self.api))
        self.wait_state("ready")
        self.library.attachment(b"synthetic video", key="VIDATT22", title="Video 1", filename="video.mp4",
                                contentType="video/mp4")
        first_call = len(self.library.calls)
        with self.subTest(entry="existing link"):
            with self.browser.open(base + f"/fulltext/{self.work_id}", timeout=3) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers.get_content_type(), "application/pdf")
                self.assertEqual(response.read(), PDF)
            self.assertEqual(self.state()["attachment_key"], ATTACHMENT)
        with self.subTest(entry="retry sync"):
            self.action(server, base, "/zotero-sync")
            self.wait_state("ready")
            self.assertEqual(self.state()["attachment_key"], ATTACHMENT)

        self.assert_evidence((1, 2, 2, 0))
        self.assertEqual(self.free.fetches, [])
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))
        self.assertFalse(any("VIDATT22" in path or "/publisher/" in path for _, path in self.library.calls))
        self.assertEqual(self.library.calls[first_call:].count(("GET", f"/{LIBRARY}/items/{ATTACHMENT}/file")), 2)

    def test_video_mime_with_pdf_filename_blocks_sync_and_stale_open(self):
        self.library.parent()
        self.library.attachment(filename="article.pdf", linkMode="imported_url",
                                url=self.library.base + "/publisher/delivery")
        self.select()
        server, base = self.app(self.sync)
        self.wait_state("ready")
        first_call = len(self.library.calls)
        self.library.install(ATTACHMENT, self.library.items[ATTACHMENT]["data"] | {"contentType": "video/mp4"})

        with self.subTest(entry="existing link"):
            self.assert_fulltext_unavailable(base + f"/fulltext/{self.work_id}")
            self.assertEqual(self.state()["state"], "review")
            self.assertIsNone(self.state()["attachment_key"])
        for endpoint in ("/zotero-sync", "/zotero-fetch"):
            with self.subTest(entry=endpoint):
                self.action(server, base, endpoint)
                self.wait_state("review")
                self.assertIn("正文身份不明", self.state()["detail"])
                self.assertIsNone(self.state()["attachment_key"])

        self.assert_evidence((1, 1, 1, 0))
        self.assertEqual(self.free.fetches, [])
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))
        self.assertFalse(any(path.endswith("/file") or path.startswith(("/storage/", "/publisher/"))
                             for _, path in self.library.calls[first_call:]))

    def test_media_without_specific_mime_allows_one_explicit_acquisition(self):
        self.library.parent()
        video = self.library.attachment(b"synthetic video", key="VIDATT22", title="Video 1", filename="video.mp4",
                                        contentType="application/octet-stream", linkMode="imported_url",
                                        url=self.library.base + "/publisher/video.mp4")
        self.select()
        server, base = self.app(self.sync)
        self.wait_state("missing")
        self.action(server, base, "/zotero-sync")
        self.wait_state("missing")
        self.assert_evidence((1, 1, 1, 0))
        self.assertEqual(self.free.fetches, [])
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))

        self.action(server, base, "/zotero-fetch")
        self.wait_state("ready")
        new_key = self.state()["attachment_key"]
        self.assertNotEqual(new_key, "VIDATT22")
        first_call = len(self.library.calls)
        self.action(server, base, "/zotero-fetch")
        self.wait_state("ready")
        with self.browser.open(base + f"/fulltext/{self.work_id}", timeout=3) as response:
            self.assertEqual(response.headers.get_content_type(), "application/pdf")
            self.assertEqual(response.read(), PDF)
        self.assertEqual(self.state()["attachment_key"], new_key)
        self.assertEqual(self.free.fetches, [DOI])
        self.assert_evidence((1, 2, 2, 0))
        self.assertEqual(self.library.items["VIDATT22"], video)
        self.assertEqual(self.library.files["VIDATT22"], b"synthetic video")
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls[first_call:]))
        self.assertFalse(any("VIDATT22" in path or "/publisher/" in path for _, path in self.library.calls))

    def test_generic_csv_does_not_block_readable_pdf(self):
        self.library.parent()
        csv = self.library.attachment(b"name,value\nexample,1\n", key="DATAPK22", title="Data package",
                                      filename="data.csv", contentType="application/octet-stream")
        self.library.attachment()
        self.select()
        server, base = self.app(self.sync)
        self.wait_state("ready")
        self.action(server, base, "/zotero-sync")
        self.wait_state("ready")
        self.assertEqual(self.state()["attachment_key"], ATTACHMENT)
        fulltext = base + f"/fulltext/{self.work_id}"
        with self.browser.open(fulltext, timeout=3) as response:
            self.assertEqual(response.read(), PDF)
        self.assertEqual(self.library.items["DATAPK22"], csv)

        self.library.install("DATAPK22", csv["data"] | {"contentType": "application/pdf"})
        first_call = len(self.library.calls)
        self.assert_fulltext_unavailable(fulltext)
        self.wait_state("review")
        self.action(server, base, "/zotero-fetch")
        self.wait_state("review")
        self.assertFalse(any("/file" in path for _, path in self.library.calls[first_call:]))
        self.library.install("DATAPK22", csv["data"])
        self.action(server, base, "/zotero-sync")
        self.wait_state("ready")
        self.assertEqual(self.state()["attachment_key"], ATTACHMENT)
        self.assert_evidence((1, 2, 2, 0))
        self.assertEqual(self.free.fetches, [])
        self.assertNotIn(("GET", f"/{LIBRARY}/items/DATAPK22/file"), self.library.calls)
        self.assertNotIn(("GET", "/storage/read/DATAPK22"), self.library.calls)
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))

    def test_csv_without_mime_allows_one_explicit_acquisition(self):
        parent = self.library.parent()
        contents = b"name,value\nexample,1\n"
        data = self.library.attachment(contents, title="Data package", filename="data.csv")["data"].copy()
        del data["contentType"]
        csv = self.library.install(ATTACHMENT, data)
        self.select()
        server, base = self.app(self.sync)
        self.wait_state("missing")
        with self.browser.open(base + "/?filter=included", timeout=3) as response:
            html = response.read().decode()
        self.assertIn("全文缺失", html)
        self.assertIn("免费获取全文", html)
        self.assertNotIn("打开 PDF", html)
        self.action(server, base, "/zotero-sync")
        self.wait_state("missing")
        self.assert_evidence((1, 1, 1, 0))
        self.assertEqual(self.free.fetches, [])
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))

        self.action(server, base, "/zotero-fetch")
        self.wait_state("ready")
        new_key = self.state()["attachment_key"]
        self.assertNotEqual(new_key, ATTACHMENT)
        self.assert_evidence((1, 2, 2, 0))
        self.assertEqual(self.library.attachment_counts(trashed=False), (2, 2))
        self.assertEqual(self.library.attachment_counts(trashed=True), (0, 0))
        self.assertEqual([(method, path) for method, path in self.library.calls if method != "GET"], [
            ("POST", f"/{LIBRARY}/items"), ("POST", f"/{LIBRARY}/items/{new_key}/file"),
            ("POST", f"/storage/upload/{new_key}"), ("POST", f"/{LIBRARY}/items/{new_key}/file"),
        ])
        first_call = len(self.library.calls)
        self.action(server, base, "/zotero-sync")
        self.wait_state("ready")
        with self.browser.open(base + f"/fulltext/{self.work_id}", timeout=3) as response:
            self.assertEqual(response.read(), PDF)
        self.assertEqual(self.state()["attachment_key"], new_key)
        self.assertEqual(self.library.items[MAIN], parent)
        self.assertEqual(self.library.items[ATTACHMENT], csv)
        self.assertEqual(self.library.files[ATTACHMENT], contents)
        self.assertEqual(self.free.fetches, [DOI])
        self.assert_evidence((1, 2, 2, 0))
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls[first_call:]))
        self.assertNotIn(("GET", f"/{LIBRARY}/items/{ATTACHMENT}/file"), self.library.calls)
        self.assertNotIn(("GET", f"/storage/read/{ATTACHMENT}"), self.library.calls)

    def test_imported_supplement_download_blocks_sync_and_stale_open(self):
        self.library.parent()
        conflict = "https://publisher.invalid/supplementary/download?file=article.pdf"
        self.library.attachment(linkMode="imported_url", filename="", contentType="", url=conflict)
        before = self.library.counts()
        self.select()
        server, base = self.app(self.sync)
        fulltext = base + f"/fulltext/{self.work_id}"
        file_request = ("GET", f"/{LIBRARY}/items/{ATTACHMENT}/file")
        self.wait_state("review")
        self.action(server, base, "/zotero-fetch")
        self.wait_state("review")
        self.assertIn("正文身份不明", self.state()["detail"])
        self.assert_fulltext_unavailable(fulltext)
        self.assertNotIn(file_request, self.library.calls)

        data = self.library.items[ATTACHMENT]["data"]
        self.library.install(ATTACHMENT, data | {"url": "https://publisher.invalid/download?file=article.pdf"})
        self.action(server, base, "/zotero-sync")
        self.wait_state("ready")
        self.assertEqual(self.state()["attachment_key"], ATTACHMENT)
        first_call = len(self.library.calls)
        self.library.install(ATTACHMENT, data)
        self.assert_fulltext_unavailable(fulltext)
        self.wait_state("review")
        self.assertIsNone(self.state()["attachment_key"])
        self.assertIn("正文身份不明", self.state()["detail"])
        self.assertNotIn(file_request, self.library.calls[first_call:])
        self.assertEqual(before, (1, 1, 1, 0))
        self.assert_evidence(before)
        self.assertEqual(self.free.fetches, [])
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))

    def test_ambiguous_import_blocks_pending_pdf_recovery_until_identified(self):
        self.library.parent()
        self.library.attachment(b"<html>Synthetic snapshot</html>", key="SNAPSH22", linkMode="imported_url",
                                filename="snapshot.html", contentType="", title="Snapshot")
        self.library.attachment(b"Synthetic CSV", key="DATAPK22", linkMode="imported_url",
                                filename="", contentType="text/csv", title="Full Text PDF")
        self.library.attachment(body=None, key="PENDIN22", filename="fulltext.pdf", tags=[{"tag": FREE_TAG}])
        self.library.attachment(b"%PDF-invalid", linkMode="imported_url", filename="", contentType="",
                                url="https://publisher.invalid/delivery")
        before = self.library.counts()
        self.select()
        server, base = self.app(self.sync)
        fulltext = base + f"/fulltext/{self.work_id}"
        original = ("GET", f"/{LIBRARY}/items/{ATTACHMENT}/file")
        self.wait_state("unreadable")
        self.action(server, base, "/zotero-fetch")
        self.wait_state("unreadable")
        self.assert_fulltext_unavailable(fulltext)
        self.assertEqual(self.library.calls.count(original), 2)
        self.assert_evidence(before)

        first_call = len(self.library.calls)
        data = self.library.items[ATTACHMENT]["data"]
        self.library.install(ATTACHMENT, data | {"title": "Untitled attachment"})
        self.action(server, base, "/zotero-fetch")
        self.wait_state("review")
        self.assertNotIn(original, self.library.calls[first_call:])
        self.assert_evidence(before)
        self.assertEqual(self.free.fetches, [])
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))

        self.library.install(ATTACHMENT, data | {"title": "Supplementary material"})
        self.action(server, base, "/zotero-fetch")
        self.wait_state("ready")
        self.action(server, base, "/zotero-fetch")
        self.wait_state("ready")
        self.assertEqual(self.state()["attachment_key"], "PENDIN22")
        with self.browser.open(fulltext, timeout=3) as response:
            self.assertEqual(response.read(), PDF)
        self.assertEqual(self.free.fetches, [DOI])
        self.assertEqual(before, (1, 4, 3, 0))
        self.assert_evidence((1, 4, 4, 0))
        self.assertEqual([(method, path) for method, path in self.library.calls if method != "GET"], [
            ("POST", f"/{LIBRARY}/items/PENDIN22/file"), ("POST", "/storage/upload/PENDIN22"),
            ("POST", f"/{LIBRARY}/items/PENDIN22/file"),
        ])
        for key in ("SNAPSH22", "DATAPK22"):
            self.assertNotIn(("GET", f"/{LIBRARY}/items/{key}/file"), self.library.calls)
        self.assertNotIn(original, self.library.calls[first_call:])

    def test_imported_url_role_conflict_blocks_sync_and_open_until_corrected(self):
        origin = "https://publisher.invalid/"
        self.library.parent()
        self.library.attachment(linkMode="imported_url", url=origin + "supplementary-material.pdf")
        before = self.library.counts()
        self.select()
        server, base = self.app(self.sync)
        fulltext = base + f"/fulltext/{self.work_id}"
        file_request = ("GET", f"/{LIBRARY}/items/{ATTACHMENT}/file")
        self.wait_state("review")
        self.assertIn("正文身份不明", self.state()["detail"])
        self.action(server, base, "/zotero-fetch")
        self.wait_state("review")
        self.assert_fulltext_unavailable(fulltext)
        self.assertNotIn(file_request, self.library.calls)

        def change_url(path):
            self.library.install(ATTACHMENT, self.library.items[ATTACHMENT]["data"] | {
                "url": origin + path, "filename": "", "contentType": "",
            })

        change_url("article%2Epdf?label=supplementary-material.pdf#appendix")
        self.action(server, base, "/zotero-sync")
        self.wait_state("ready")
        self.assertEqual(self.state()["attachment_key"], ATTACHMENT)
        with self.browser.open(fulltext, timeout=3) as response:
            self.assertEqual(response.headers.get_content_type(), "application/pdf")
            self.assertEqual(response.read(), PDF)

        first_call = len(self.library.calls)
        change_url("%73upplementary%2Dmaterial%2Epdf?file=article.pdf#full-text")
        self.assert_fulltext_unavailable(fulltext)
        self.wait_state("review")
        self.assertIn("正文身份不明", self.state()["detail"])
        self.assertIsNone(self.state()["attachment_key"])
        self.action(server, base, "/zotero-fetch")
        self.wait_state("review")
        self.assertNotIn(file_request, self.library.calls[first_call:])
        with self.browser.open(base + "/?filter=included", timeout=3) as response:
            html = response.read().decode()
            self.assertIn("待核", html)
            self.assertNotIn("打开 PDF", html)
            self.assertNotIn("免费获取全文", html)

        change_url("article.pdf?download=1#page=1")
        self.action(server, base, "/zotero-sync")
        self.wait_state("ready")
        self.assertEqual(self.state()["attachment_key"], ATTACHMENT)
        with self.browser.open(fulltext, timeout=3) as response:
            self.assertEqual(response.read(), PDF)
        self.assertEqual(before, (1, 1, 1, 0))
        self.assert_evidence(before)
        self.assertEqual(self.free.fetches, [])
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))

    def test_trash_does_not_block_live_pdf_but_stale_link_requires_sync(self):
        self.library.parent()
        self.library.attachment(key="ATTACH23", deleted=1)
        self.library.attachment()
        self.select()
        server, base = self.app(ZoteroSync(self.store, self.api))
        fulltext = base + f"/fulltext/{self.work_id}"
        self.wait_state("ready")
        self.assertEqual(self.state()["attachment_key"], ATTACHMENT)
        self.assertEqual(self.library.attachment_counts(trashed=False), (1, 1))
        self.assertEqual(self.library.attachment_counts(trashed=True), (1, 1))
        self.assert_evidence((1, 2, 2, 0))
        with self.browser.open(fulltext, timeout=3) as response:
            self.assertEqual(response.read(), PDF)

        self.library.attachment(key="SUPPLE22", deleted=1, title="Supplementary Material")
        self.library.attachment(key="ATTACH24", deleted=1, title="Data Package")
        self.action(server, base, "/zotero-sync")
        self.wait_state("ready")
        self.assertEqual(self.state()["attachment_key"], ATTACHMENT)
        self.assertEqual(self.library.attachment_counts(trashed=False), (1, 1))
        self.assertEqual(self.library.attachment_counts(trashed=True), (3, 3))
        self.assert_evidence((1, 4, 4, 0))
        with self.browser.open(fulltext, timeout=3) as response:
            self.assertEqual(response.read(), PDF)

        self.library.disconnect_once = f"/storage/read/{ATTACHMENT}"
        self.assert_fulltext_unavailable(fulltext, status=503, detail="刷新此页")
        self.assertEqual(self.state()["attachment_key"], ATTACHMENT)
        first_call = len(self.library.calls)
        self.library.install(ATTACHMENT, self.library.items[ATTACHMENT]["data"] | {"deleted": 1})
        replacement = PDF + b"\n% different attachment"
        self.library.attachment(replacement, key="ATTACH25")
        self.assert_fulltext_unavailable(fulltext, detail="正文附件已变化")
        self.assertNotIn(("GET", f"/{LIBRARY}/items/ATTACH25/file"), self.library.calls[first_call:])
        self.wait_state("review")
        self.assertIn("正文附件已变化", self.state()["detail"])
        self.assertIsNone(self.state()["attachment_key"])
        self.action(server, base, "/zotero-sync")
        self.wait_state("ready")
        self.assertEqual(self.state()["attachment_key"], "ATTACH25")
        with self.browser.open(fulltext, timeout=3) as response:
            self.assertEqual(response.read(), replacement)
        self.assertEqual(self.library.attachment_counts(trashed=False), (1, 1))
        self.assertEqual(self.library.attachment_counts(trashed=True), (4, 4))
        self.assert_evidence((1, 5, 5, 0))
        self.assertNotIn(("GET", f"/{LIBRARY}/items/{ATTACHMENT}/file"), self.library.calls[first_call:])
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))
        for key in ("ATTACH23", "SUPPLE22", "ATTACH24"):
            self.assertNotIn(("GET", f"/{LIBRARY}/items/{key}/file"), self.library.calls)

    def test_only_trashed_pdf_requires_explicit_acquisition_and_preserves_trash(self):
        self.library.parent()
        self.library.attachment()
        self.select()
        server, base = self.app(self.sync)
        fulltext = base + f"/fulltext/{self.work_id}"
        self.wait_state("ready")
        self.library.install(ATTACHMENT, self.library.items[ATTACHMENT]["data"] | {"deleted": 1})
        self.library.attachment(body=None, key="ATTACH23", deleted=1, filename="fulltext.pdf",
                                tags=[{"tag": FREE_TAG}])
        trashed = {key: self.library.items[key] for key in (ATTACHMENT, "ATTACH23")}
        first_call = len(self.library.calls)
        self.assert_fulltext_unavailable(fulltext)
        self.wait_state("missing")
        self.assertIsNone(self.state()["attachment_key"])
        self.action(server, base, "/zotero-sync")
        self.wait_state("missing")
        self.assertEqual(self.free.fetches, [])
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls[first_call:]))
        self.assertEqual(self.library.attachment_counts(trashed=False), (0, 0))
        self.assertEqual(self.library.attachment_counts(trashed=True), (2, 1))
        self.assert_evidence((1, 2, 1, 0))
        with self.browser.open(base + "/?filter=included", timeout=3) as response:
            html = response.read().decode()
            self.assertIn("免费获取全文", html)
            self.assertNotIn("打开 PDF", html)

        self.action(server, base, "/zotero-fetch")
        self.wait_state("ready")
        active = self.state()["attachment_key"]
        self.assertNotIn(active, trashed)
        self.action(server, base, "/zotero-fetch")
        self.wait_state("ready")
        self.assertEqual(self.state()["attachment_key"], active)
        with self.browser.open(fulltext, timeout=3) as response:
            self.assertEqual(response.read(), PDF)
        self.assertEqual(self.free.fetches, [DOI])
        self.assertEqual(self.library.attachment_counts(trashed=False), (1, 1))
        self.assertEqual(self.library.attachment_counts(trashed=True), (2, 1))
        self.assert_evidence((1, 3, 2, 0))
        for key, item in trashed.items():
            self.assertEqual(self.library.items[key], item)
            self.assertFalse(any(path == f"/{LIBRARY}/items/{key}/file"
                                 for _, path in self.library.calls[first_call:]))

    def test_external_pdf_url_allows_free_acquisition_without_following_url(self):
        self.library.parent()
        self.library.attachment(body=None, linkMode="linked_url", title="Full Text PDF",
                                filename="", contentType="", url="https://example.invalid/article.pdf")
        self.select()
        server, base = self.app(self.sync)
        self.wait_state("missing")
        self.assert_evidence((1, 1, 0, 0))
        self.action(server, base, "/zotero-fetch")
        self.wait_state("ready")
        self.assertNotEqual(self.state()["attachment_key"], ATTACHMENT)
        self.assertEqual(self.sync.open_pdf(self.work_id), PDF)
        self.action(server, base, "/zotero-sync")
        self.wait_state("ready")
        self.assertEqual(self.free.fetches, [DOI])
        self.assert_evidence((1, 2, 1, 0))
        self.assertNotIn(("GET", f"/{LIBRARY}/items/{ATTACHMENT}/file"), self.library.calls)

    def test_storage_hash_mismatch_blocks_open_and_reacquisition_until_repaired(self):
        self.library.parent()
        self.library.attachment()
        self.select()
        self.sync.step()
        self.assertEqual(self.state()["state"], "ready")
        self.library.files[ATTACHMENT] = PDF + b"\n% stale but parseable"
        self.assertIsNone(self.sync.open_pdf(self.work_id))
        self.assertEqual(self.state()["state"], "unreadable")
        self.retry(fetch=True)
        self.sync.step()
        self.assertEqual(self.state()["state"], "unreadable")
        self.assertEqual(self.free.fetches, [])
        self.assert_evidence((1, 1, 1, 0))
        self.library.files[ATTACHMENT] = PDF
        self.retry()
        self.sync.step()
        self.assertEqual(self.state()["attachment_key"], ATTACHMENT)
        self.assertEqual(self.sync.open_pdf(self.work_id), PDF)
        self.assert_evidence((1, 1, 1, 0))
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))

    def test_duplicate_identifiers_across_two_pages_stay_in_review(self):
        self.library.parent()
        for index in range(99):
            label = "".join("23456789"[(index >> shift) & 7] for shift in (6, 3, 0))
            self.library.parent(key="FILLR" + label, doi=f"10.5555/other{index}", pmid="")
        duplicate = "ARTICL23"
        self.library.parent(key=duplicate, pmid="", doi=DOI)
        self.library.attachment()
        self.select()
        self.retry(fetch=True)
        self.sync.step()
        self.assertEqual(self.state()["state"], "review")
        self.assertEqual(self.library.pages, [("top", 0), ("top", 100)])
        self.assert_evidence((101, 1, 1, 0))
        self.retry()
        self.sync.step()
        self.assertEqual(self.state()["state"], "review")
        self.assert_evidence((101, 1, 1, 0))
        del self.library.items[duplicate]
        self.library.version += 1
        self.retry()
        self.sync.step()
        self.assertEqual(self.state()["state"], "ready")
        self.assertEqual(self.sync.open_pdf(self.work_id), PDF)
        self.assert_evidence((100, 1, 1, 0))
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))
        self.assertEqual(self.free.fetches, [])

    def test_merged_local_bindings_recover_read_only_via_inbox_after_remote_review(self):
        self.store = discovered(self.directory / "separate.sqlite3", separate=True)
        self.work_id = self.store.work_id(PMID)
        self.sync = ZoteroSync(self.store, self.api, writable=True, free_pdf=self.free)
        with self.store.connection() as db:
            separate_id = self.store._find_work(db, "doi", DOI)["id"]
        other_key = "ARTICL23"
        self.library.parent(doi="")
        self.library.parent(key=other_key, pmid="")
        self.library.attachment(parentItem=other_key)
        self.select()
        self.store.decide(separate_id, "included", zotero_library=LIBRARY)
        self.sync.step()
        self.sync.step()
        self.assertEqual(self.state()["item_key"], MAIN)
        self.assertEqual(self.state(separate_id)["item_key"], other_key)

        cite(self.store, record("europepmc", "MED:fixture", pmid=PMID, doi=DOI))
        self.assertEqual((self.state()["state"], self.state()["conflicting_key"]), ("review", other_key))
        server, base = self.app(self.sync)
        with self.browser.open(base) as response:
            self.assertIn("请在 Zotero 核对原条目，再补同步", response.read().decode())
        self.action(server, base, "/zotero-sync", separate_id)
        self.wait_state("review")
        self.assertEqual(self.state()["item_key"], MAIN)
        self.assertIn("多个 Zotero 条目", self.state()["detail"])
        self.assertEqual(self.library.counts(), (2, 1, 1, 0))

        # These changes represent actions by a researcher directly in Zotero.
        self.library.install(MAIN, self.library.items[MAIN]["data"] | {"deleted": 1})
        partial = self.library.items[other_key]["data"]
        self.library.install(other_key, partial | {"deleted": 1})
        self.action(server, base, "/zotero-fetch")
        self.wait_state("review")
        self.assertIsNone(self.state()["item_url"])
        self.assertEqual(self.state()["conflicting_key"], other_key)
        self.library.install(other_key, partial)
        self.action(server, base, "/zotero-sync")
        self.wait_state("review")
        self.assertIn("全部 DOI/PMID", self.state()["detail"])
        self.library.parent(key=other_key)
        self.action(server, base, "/zotero-sync")
        self.wait_state("ready")
        self.assertEqual((self.state()["item_key"], self.state()["conflicting_key"]), (other_key, None))
        self.assertEqual(self.sync.open_pdf(separate_id), PDF)
        self.action(server, base, "/zotero-sync")
        self.wait_state("ready")
        self.assertEqual(self.library.counts(), (2, 1, 1, 0))  # includes the trashed parent
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))
        self.assertEqual(self.free.fetches, [])
        _, decisions, works, _, paths, _ = self.store.view("all", history=True)
        self.assertEqual((decisions, len(works), len(paths[self.work_id])), ({"included": 1}, 1, 2))
        with self.store.connection() as db:
            events = db.execute("SELECT origin_id,decision FROM reading_event WHERE work_id=? ORDER BY origin_id",
                                (self.work_id,))
            self.assertEqual([tuple(event) for event in events],
                             [(self.work_id, "included"), (separate_id, "included")])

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
request = api._request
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
def interrupt_registration(url, **options):
    if stage == 'staged_file' and options.get('data', b'').startswith(b'upload='):
        os._exit(73)
    return request(url, **options)
api.create = write_item
api.upload_pdf = write_file
api._request = interrupt_registration
ZoteroSync(Store(sys.argv[1]), api, writable=True, free_pdf=SyntheticFreePDF()).step()
"""
        states = [
            ("before", (0, 0, 0, 0)),
            ("journalArticle", (1, 0, 0, 0)),
            ("attachment", (1, 1, 0, 0)),
            ("staged_file", (1, 1, 0, 0)),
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
                if stage == "staged_file":
                    self.assertEqual(list(self.library.pending.values()), [PDF])
                self.assert_evidence(counts)
        reopened = ZoteroSync(Store(self.path), self.api, writable=True, free_pdf=self.free)
        self.assertTrue(reopened.step())
        self.assertEqual(self.state()["state"], "ready")
        self.assertEqual(reopened.open_pdf(self.work_id), PDF)
        self.assertEqual(self.free.fetches, [])
        self.assert_evidence((1, 1, 1, 0))
        self.assertEqual(sum("/items" == path.removeprefix("/" + LIBRARY)
                             for method, path in self.library.calls if method == "POST"), 2)
        self.assertEqual(self.library.pending, {})
        self.assertEqual(sum(method == "POST" and path.startswith("/storage/upload/")
                             for method, path in self.library.calls), 2)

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

    def free_cli(self):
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
        return script

    def test_free_cli_adapter_requires_doi_evidence_and_does_not_inherit_zotero_key(self):
        script = self.free_cli()
        with patch.dict(os.environ, {"ZOTERO_API_KEY": "synthetic-secret"}):
            acquisition = FreePDF(str(script), self.directory, self.api.pdfinfo)
            self.assertEqual(acquisition.get(DOI), PDF)
        script.write_text(script.read_text().replace("'doi_matched'", "'unverified'"))
        with self.assertRaises(IdentityReview):
            acquisition.get(DOI)
        self.assertEqual(list(self.directory.glob("radar-pdf-*")), [])

    def test_scratch_failures_are_sanitized_and_leave_worker_available(self):
        scratch = self.directory / "fixture-nas"
        scratch.mkdir()
        self.sync.free_pdf = FreePDF(str(self.free_cli()), scratch, self.api.pdfinfo)
        self.library.parent()
        other_key = "ARTICL23"
        next_record = record("europepmc", "MED:next", pmid="900000001", doi=OTHER_DOI)
        cite(self.store, next_record)
        self.library.parent(key=other_key, pmid=next_record.pmid, doi=next_record.doi)
        self.library.attachment(key="ATTACH23", parentItem=other_key)
        next_work = self.store.work_id(next_record.pmid)
        self.select()
        self.retry(fetch=True)
        self.store.decide(next_work, "included", zotero_library=LIBRARY)

        detached = scratch.rename(self.directory / "detached")
        server, base = self.app(self.sync)
        self.wait_state("failed")
        self.wait_state("ready", next_work)
        with self.browser.open(base) as response:
            page = response.read().decode()
        self.assertIn("全文暂存目录或文件不可用，可补同步", page)
        self.assertNotIn(str(scratch), page)
        self.assertEqual(self.library.counts(), (2, 1, 1, 0))
        detached.rename(scratch)

        original_stat = Path.stat

        def unavailable_stat(path, *args, **options):
            if path.parent == scratch and path.name.startswith("radar-pdf-"):
                raise PermissionError(str(scratch))
            return original_stat(path, *args, **options)

        with patch.object(Path, "stat", unavailable_stat):
            self.action(server, base, "/zotero-sync")
            self.wait_state("failed")
        self.assertEqual(self.library.counts(), (2, 1, 1, 0))

        original_cleanup = TemporaryDirectory.cleanup

        def unavailable_cleanup(temporary):
            original_cleanup(temporary)
            if Path(temporary.name).parent == scratch:
                raise OSError(str(scratch))

        with patch.object(TemporaryDirectory, "cleanup", unavailable_cleanup):
            self.action(server, base, "/zotero-sync")
            self.wait_state("failed")
        self.assertEqual(self.library.counts(), (2, 1, 1, 0))
        self.assertNotIn(str(scratch), self.state()["detail"])
        self.assertEqual(list(scratch.iterdir()), [])
        self.assertTrue(all(method == "GET" for method, _ in self.library.calls))

        self.action(server, base, "/zotero-sync")
        self.wait_state("ready")
        self.assertEqual(self.sync.open_pdf(self.work_id), PDF)
        self.action(server, base, "/zotero-sync")
        self.wait_state("ready")
        self.assertEqual(self.library.counts(), (2, 2, 2, 0))
        self.assertEqual(sum(method == "POST" and path == f"/{LIBRARY}/items"
                             for method, path in self.library.calls), 1)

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
