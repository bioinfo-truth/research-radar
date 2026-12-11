"""Reconcile included works with Zotero and verify PDFs at their point of use."""

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import time
from mimetypes import MimeTypes
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from urllib.parse import unquote, urlsplit

from .store import normalize_doi
from .zotero_api import MAX_PDF, ZoteroAPI, ZoteroError, ZoteroRetryableError, pdf_bytes, web_url

FREE_TAG = "research-radar:free-fulltext"
FREE_VERSION = "ablesci, version 0.5.0"
PMID = re.compile(r"[0-9]{1,12}")
MAIN_TITLES = {"full text", "full text pdf", "正文", "全文"}
SUPPLEMENT = re.compile(r"\b(?:supplement\w*|supporting (?:information|material\w*)|"
                        r"appendix\w*|appendices)\b|补充材料|补充资料|附录")
PDF_MIMES = {"application/pdf", "application/x-pdf"}
GENERIC_MIMES = {"", "application/octet-stream", "binary/octet-stream", "application/force-download",
                 "application/download", "application/x-download"}
MEDIA_MIME = re.compile(r"(?:audio|video|image|text|model)/[a-z0-9][a-z0-9!#$&^_.+-]*")
# A separate instance uses Python's built-in mappings, independent of host MIME files.
BUILTIN_MIMES = MimeTypes()
# Keep common formats covered across supported Python versions as the tables change.
STORED_MIMES = BUILTIN_MIMES.types_map[False] | BUILTIN_MIMES.types_map[True] | {
    ".7z": "application/x-7z-compressed",
    ".bz2": "application/x-bzip2",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".epub": "application/epub+zip",
    ".flac": "audio/flac",
    ".glb": "model/gltf-binary",
    ".gltf": "model/gltf+json",
    ".gz": "application/gzip",
    ".m4a": "audio/mp4",
    ".md": "text/markdown",
    ".mkv": "video/matroska",
    ".odp": "application/vnd.oasis.opendocument.presentation",
    ".ods": "application/vnd.oasis.opendocument.spreadsheet",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".ogg": "audio/ogg",
    ".ogv": "video/ogg",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".rar": "application/vnd.rar",
    ".tsv": "text/tab-separated-values",
    ".xhtml": "application/xhtml+xml",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xz": "application/x-xz",
    ".zst": "application/zstd",
}
KNOWN_MIMES = frozenset(STORED_MIMES.values()) | {
    "application/xml", "application/x-gzip", "application/x-rar-compressed", "application/x-zip-compressed",
}
COMPRESSED_SUFFIXES = {suffix.casefold() for suffix in BUILTIN_MIMES.encodings_map} | BUILTIN_MIMES.suffix_map.keys()


class Superseded(Exception):
    """The queued intent no longer applies to the current work."""


class IdentityReview(Exception):
    """The available identifiers are insufficient or disagree."""


class FulltextUnavailable(Exception):
    def __init__(self, message, *, status, retry_after=0):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def identifiers(item):
    data = item["data"]
    values = {"doi": set(), "pmid": set()}

    def add(kind, value):
        value = str(value or "").strip()
        if kind == "doi":
            value = normalize_doi(value)
        elif not PMID.fullmatch(value):
            value = None
        if value:
            values[kind].add(value)

    add("doi", data.get("DOI"))
    add("pmid", data.get("PMID"))
    for line in data.get("extra", "").splitlines():
        key, _, value = line.partition(":")
        if key.strip().lower() in values:
            add(key.strip().lower(), value)
    try:
        url = urlsplit(data.get("url") or "")
    except ValueError:
        return values
    if url.hostname in ("pubmed.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov"):
        add("pmid", url.path.strip("/").removeprefix("pubmed/"))
    if url.hostname in ("doi.org", "dx.doi.org"):
        add("doi", unquote(url.path.lstrip("/")))
    return values


def enabled_item(item):
    return not item["data"].get("deleted") and item["data"].get("itemType") not in (
        "attachment", "note", "annotation",
    )


def match(items, expected, title, bound):
    exact = []
    weak = False
    normalized_title = " ".join(title.casefold().split())
    for item in items:
        data = item["data"]
        if data.get("itemType") in ("attachment", "note", "annotation"):
            continue
        ids = identifiers(item)
        if any(value in ids[kind] for kind, value in expected.items()):
            exact.append((item, ids))
        elif normalized_title and " ".join(data.get("title", "").casefold().split()) == normalized_title:
            weak = True
    # A verified binding remains usable after a researcher trashes a duplicate.
    if any(item["key"] == bound and enabled_item(item) for item, _ in exact):
        exact = [(item, ids) for item, ids in exact if enabled_item(item)]
    if len(exact) > 1:
        raise IdentityReview("多个 Zotero 条目命中标识，需核对。")
    if exact:
        item, ids = exact[0]
        if (not enabled_item(item) or (bound and item["key"] != bound)
                or any(len(values) > 1 for values in ids.values())
                or any(ids[kind] and value not in ids[kind] for kind, value in expected.items())):
            raise IdentityReview("Zotero 条目与已有绑定或 DOI/PMID 不一致，需核对。")
        return item, ids
    if bound or weak:
        raise IdentityReview("原绑定未命中或存在同题名条目，需核对 DOI/PMID。")
    return None, {}


def recover_binding(items, expected, title, previous_keys):
    """Resolve merged bindings from an active, unambiguous library snapshot."""
    active = [item for item in items if enabled_item(item)]
    item, ids = match(active, expected, title, None)
    if (item is None or any(ids[kind] != {value} for kind, value in expected.items())
            or any(other["key"] in previous_keys and other["key"] != item["key"] for other in active)):
        raise IdentityReview("原绑定冲突：请在 Zotero 核对原条目，保留唯一有效条目及全部 DOI/PMID 后补同步。")
    return item


def bibliographic_data(work, ids):
    """Use provenance already collected by Radar. Extra preserves strong identifiers."""
    fields = {"itemType": "journalArticle" if work["journal"] else "document",
              "title": work["title"], "date": work["date"], "tags": [], "collections": [], "relations": {}}
    extra = [f"PMID: {ids['pmid']}"] if "pmid" in ids else []
    if work["journal"]:
        fields["publicationTitle"] = work["journal"]
        fields["DOI"] = ids.get("doi", "")
    elif "doi" in ids:
        extra.append(f"DOI: {ids['doi']}")
    fields["extra"] = "\n".join(extra)
    return fields


def attachment_url_path(data):
    try:
        return unquote(urlsplit(str(data.get("url") or "")).path)
    except ValueError:
        return ""


def mime_format(mime):
    if mime in PDF_MIMES:
        return "pdf"
    if mime in GENERIC_MIMES:
        return None
    if mime in KNOWN_MIMES or (MEDIA_MIME.fullmatch(mime)
                               and mime.partition("/")[2] not in ("unknown", "x-unknown")):
        return "non_pdf"
    return None


def stored_format(name):
    _, dot, extension = name.rpartition(".")
    suffix = dot + extension.casefold()
    # The outer compression suffix describes the stored file, including article.pdf.gz.
    if suffix in COMPRESSED_SUFFIXES:
        return "non_pdf"
    return mime_format(STORED_MIMES.get(suffix, ""))


def pdf_role(child, parent):
    """Classify format evidence, then the role of a possible PDF."""
    data = child["data"]
    mode = data.get("linkMode")
    if (data.get("itemType") != "attachment" or data.get("parentItem") != parent["key"]
            or data.get("deleted") or mode not in ("imported_url", "imported_file", "linked_file")):
        return None

    filename = data.get("filename") or ""
    path = (data.get("path") or "").removeprefix("attachments:").replace("\\", "/").rsplit("/", 1)[-1]
    mime = (data.get("contentType") or "").partition(";")[0].strip().lower()
    source_path = attachment_url_path(data) if mode == "imported_url" else ""
    formats = {mime_format(mime), stored_format(filename), stored_format(path)}
    # Only the PDF suffix of a source URL is a format clue. Other URL suffixes
    # can name an endpoint, so require storage metadata to exclude a non-PDF.
    pdf_format = "pdf" in formats or source_path.casefold().endswith(".pdf")
    if "non_pdf" in formats:
        return "unknown" if pdf_format else None

    def label(value):
        return " ".join(re.sub(r"[-_]+", " ", value.casefold()).split())

    title = label(data.get("title") or "")
    parent_title = label(parent["data"].get("title") or "")
    main = title in MAIN_TITLES or (title and title == parent_title)
    supplement = any(SUPPLEMENT.search(label(value)) for value in (title, filename, path, source_path))
    if supplement and not main:
        return "supplement"
    # Missing and download MIME types allow Zotero's stored bytes to establish
    # the format when the title already identifies the role.
    if main and not supplement and (pdf_format or mime in GENERIC_MIMES):
        return "main"
    return "unknown"


class FreePDF:
    """Run the reviewed free-only CLI with private scratch and an empty session."""

    def __init__(self, executable, directory, pdfinfo):
        self.executable = executable
        self.directory = directory
        self.pdfinfo = pdfinfo
        self.env = {key: value for key, value in os.environ.items()
                    if key in ("PATH", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR")}
        try:
            result = subprocess.run([executable, "--version"], env=self.env,
                                    capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError("无法检查科研通 CLI 版本。") from None
        if result.returncode or result.stdout.strip() != FREE_VERSION:
            raise ValueError("免费全文命令需要已核对的 ablesci 0.5.0。")

    def get(self, doi):
        try:
            return self._download(doi)
        except OSError:
            raise ZoteroError("全文暂存目录或文件不可用，可补同步。") from None

    def _download(self, doi):
        with TemporaryDirectory(prefix="radar-pdf-", dir=self.directory) as name:
            directory = Path(name).resolve()
            if directory.stat().st_mode & 0o077:
                raise ZoteroError("全文暂存目录无法提供私有权限。")
            manifest = directory / "manifest.json"
            try:
                result = subprocess.run(
                    [self.executable, "fetch", "--no-browser", "--no-supp", "--config",
                     str(directory / "no-session.json"), "--output-dir", str(directory),
                     "--manifest", str(manifest), "--", doi],
                    env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, timeout=180,
                )
                if result.returncode:
                    raise ZoteroError("免费全文获取未完成，可补同步。")
                entry, = json.loads(manifest.read_text())["papers"]
                if entry["status"] != "downloaded" or entry["doi"] != doi:
                    raise ZoteroError("免费全文清单与请求不一致，可补同步。")
                path = Path(entry["file_path"]).resolve(strict=True)
                if not path.is_relative_to(directory) or not path.is_file():
                    raise ZoteroError("免费全文文件不在本次暂存区。")
                with path.open("rb") as file:
                    body = file.read(MAX_PDF + 1)
                evidence = entry["verification"]
                if evidence["identity"] != "doi_matched":
                    raise IdentityReview("免费 PDF 的首页 DOI 未核实，请在 Zotero 核对后补同步。")
                if (evidence["sha256"] != hashlib.sha256(body).hexdigest()
                        or not pdf_bytes(body, self.pdfinfo)):
                    raise ZoteroError("免费全文文件校验失败，可补同步。")
                return body
            except (ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
                raise ZoteroError("免费全文获取或校验失败，可补同步。") from None


def configure(linked_root, free_dir):
    executable = shutil.which("pdfinfo")
    if not executable:
        raise ValueError("启用 Zotero 需要可执行的 pdfinfo。")
    library_id, key = os.getenv("ZOTERO_LIBRARY_ID", ""), os.getenv("ZOTERO_API_KEY", "")
    if not library_id or not key or any(char.isspace() for char in key):
        raise ValueError("请配置 ZOTERO_LIBRARY_ID 和 ZOTERO_API_KEY。")
    library_type = os.getenv("ZOTERO_LIBRARY_TYPE", "user")
    for directory in (linked_root, free_dir):
        if directory and not directory.expanduser().is_dir():
            raise ValueError("Zotero 全文目录不可用。")
    free_pdf = None
    if free_dir:
        ablesci = shutil.which("ablesci")
        if not ablesci:
            raise ValueError("启用免费全文需要可执行的 ablesci。")
        free_pdf = FreePDF(ablesci, free_dir.expanduser().resolve(), executable)
    api = ZoteroAPI(library_type, library_id, key, executable,
                    linked_root=linked_root.expanduser().resolve() if linked_root else None)
    return api, free_pdf


class ZoteroSync:
    def __init__(self, store, api, *, writable=False, free_pdf=None):
        self.store = store
        self.api = api
        self.writable = writable
        self.free_pdf = free_pdf
        self.lock = Lock()
        self.stop = Event()
        self.wake = Event()

    @property
    def library(self):
        return self.api.library

    def _inputs(self, db, sync):
        work = self.store._work(db, sync["work_id"])
        ids = self.store._identifiers(db, work["id"])
        return work, {kind: ids[kind] for kind in ("pmid", "doi") if kind in ids}

    def _current(self, db, sync, ids, *, state="queued", topic_id=None):
        row = db.execute("SELECT * FROM zotero_sync WHERE work_id=? AND library=?",
                         (sync["work_id"], self.library)).fetchone()
        if not row or row["revision"] != sync["revision"] or row["state"] != state:
            raise Superseded
        work, current_ids = self._inputs(db, sync)
        if (not self.store.is_included(db, work["id"], resolved=True, topic_id=topic_id)
                or work["identity"] == "review"
                or current_ids != ids):
            raise Superseded
        return row

    def run(self):
        while not self.stop.is_set():
            self.wake.clear()
            try:
                if self.step():
                    continue
            except sqlite3.OperationalError as error:
                if "locked" not in str(error).lower():
                    logging.error("SQLite error stopped Zotero synchronization: %s", error.sqlite_errorname)
                    return
            if self.api.denied:
                self.wake.wait()
            else:
                self.wake.wait(5)

    def step(self):
        """Run one durable intent. A process exit leaves it queued for reconciliation."""
        if (self.api.denied or time.monotonic() < self.api.backoff_until
                or not self.lock.acquire(blocking=False)):
            return False
        try:
            with self.store.connection() as db:
                sync = db.execute("""SELECT zotero_sync.* FROM zotero_sync
                                     WHERE library=? AND state='queued' AND EXISTS (
                                         SELECT 1 FROM topic_work WHERE work_id=zotero_sync.work_id
                                         AND decision='included')
                                     ORDER BY work_id LIMIT 1""", (self.library,)).fetchone()
                if not sync:
                    return False
                work, ids = self._inputs(db, sync)
                included = self.store.is_included(db, work["id"], resolved=True)
            if work["identity"] == "review" or not included:
                with self.store.connection(write=True) as db:
                    db.execute("""UPDATE zotero_sync SET state='review', checked_at=CURRENT_TIMESTAMP,
                                      detail='请先核对文献身份和阅读决定。'
                                  WHERE work_id=? AND library=? AND revision=? AND state='queued'""",
                               (sync["work_id"], self.library, sync["revision"]))
                return True
            try:
                self._sync(sync, work, ids)
            except Superseded:
                pass
            return True
        finally:
            self.lock.release()

    def _sync(self, sync, work, ids):
        def still_selected():
            with self.store.connection() as db:
                self._current(db, sync, ids)

        item = None
        attachment = None
        recovered = False
        detail = ""
        try:
            if not ids:
                raise IdentityReview("缺少可核对的 DOI/PMID。")
            version, items = self.api.top()
            if sync["conflicting_key"]:
                item = recover_binding(
                    items, ids, work["title"], {sync["item_key"], sync["conflicting_key"]},
                )
                recovered = True
                state, attachment, _, detail = self._fulltext(item, version)
            else:
                item, remote_ids = match(items, ids, work["title"], sync["item_key"])
            if item is None and self.writable:
                if not work["title"]:
                    raise IdentityReview("缺少题名，无法创建 Zotero 条目。")
                still_selected()
                created = self.api.create(bibliographic_data(work, ids), version)
                version, items = self.api.top()
                item, remote_ids = match(items, ids, work["title"], created["key"])
            if item is None:
                state = "not_found"
            elif not recovered:
                with self.store.connection(write=True) as db:
                    self._current(db, sync, ids)
                    db.execute("UPDATE zotero_sync SET item_key=? WHERE work_id=? AND library=?",
                               (item["key"], work["id"], self.library))
                state, attachment, _, detail = self._fulltext(item, version)
                doi = ids.get("doi") or next(iter(remote_ids.get("doi", ())), None)
                if state == "missing" and sync["fetch_pdf"] and self.writable and self.free_pdf:
                    if not doi:
                        raise IdentityReview("缺少可核对的 DOI，无法获取免费全文。")
                    still_selected()
                    body = self.free_pdf.get(doi)
                    # The library can change while acquisition runs. Reconcile again before creating a child.
                    version, items = self.api.top()
                    upload_ids = ids | {"doi": doi}
                    item, refreshed_ids = match(items, upload_ids, work["title"], item["key"])
                    if "doi" not in ids and doi not in refreshed_ids["doi"]:
                        raise IdentityReview("下载期间 Zotero 条目的 DOI 已变化。")
                    state, attachment, _, detail = self._fulltext(item, version)
                    if state == "missing":
                        still_selected()
                        if attachment is None:
                            attachment = self.api.create(
                                {"itemType": "attachment", "parentItem": item["key"], "linkMode": "imported_file",
                                 "title": "Full text", "filename": "fulltext.pdf", "contentType": "application/pdf",
                                 "tags": [{"tag": FREE_TAG}], "relations": {}}, version,
                            )
                        self.api.upload_pdf(attachment["key"], body, still_selected)
                        version, items = self.api.top()
                        item, _ = match(items, ids, work["title"], item["key"])
                        state, attachment, _, detail = self._fulltext(item, version)
                        if state != "ready":
                            raise ZoteroError("上传后未能读回 Zotero 全文，可补同步。")
        except IdentityReview as error:
            state, detail = "review", str(error)
        except ZoteroError as error:
            state, detail = "failed", str(error)
            recovered = False
        with self.store.connection(write=True) as db:
            self._current(db, sync, ids)
            if recovered:
                db.execute("""UPDATE zotero_sync SET item_key=?, conflicting_key=NULL, fetch_pdf=0
                              WHERE work_id=? AND library=?""", (item["key"], work["id"], self.library))
            db.execute("""UPDATE zotero_sync SET state=?, checked_at=CURRENT_TIMESTAMP, detail=?,
                              pmid=?, doi=?, item_url=?, attachment_key=?,
                              fetch_pdf=CASE WHEN ?='ready' THEN 0 ELSE fetch_pdf END
                          WHERE work_id=? AND library=?""",
                       (state, detail, ids.get("pmid"), ids.get("doi"),
                        web_url(item, self.library) if item and state != "review" else None,
                        attachment["key"] if state == "ready" else None, state, work["id"], self.library))

    def _fulltext(self, item, version, *, bound_attachment=None):
        current, children = self.api.children(item["key"])
        if current != version:
            raise ZoteroError("核对附件时 Zotero 文库已变化，可补同步。")
        main, pending = [], []
        for child in children:
            role = pdf_role(child, item)
            if role in (None, "supplement"):
                continue
            if role == "unknown":
                raise IdentityReview("已有附件的正文身份不明，请在 Zotero 核对附件后补同步。")
            data = child["data"]
            owned = (data.get("linkMode") == "imported_file" and data.get("filename") == "fulltext.pdf"
                     and not data.get("md5") and any(tag.get("tag") == FREE_TAG for tag in data.get("tags", [])))
            (pending if owned else main).append(child)
        if len(pending) > 1:
            raise IdentityReview("存在多条待恢复的 PDF 附件，需核对。")
        if len(main) > 1:
            raise IdentityReview("存在多个正文候选，请在 Zotero 核对附件后补同步。")
        candidates = main or pending
        if not candidates:
            return "missing", None, None, "原条目当前没有可核对的正文附件。"
        child = candidates[0]
        if bound_attachment and child["key"] != bound_attachment:
            raise IdentityReview("正文附件已变化，请补同步后打开。")
        body, detail = self.api.read_pdf(child)
        if body is not None:
            return "ready", child, body, ""
        if main or bound_attachment:
            return "unreadable", None, None, detail
        return "missing", child, None, detail

    def open_pdf(self, work_id, *, report_unavailable=False, topic_id=None):
        with self.store.connection() as db:
            work = self.store._work(db, work_id)
            if topic_id is not None and work["id"] != work_id:
                return None
            sync = db.execute("SELECT * FROM zotero_sync WHERE work_id=? AND library=?",
                              (work["id"], self.library)).fetchone()
            if not sync or sync["conflicting_key"] or not sync["attachment_key"]:
                return None
            ids = {kind: sync[kind] for kind in ("pmid", "doi") if sync[kind]}
            try:
                self._current(db, sync, ids, state="ready", topic_id=topic_id)
            except Superseded:
                return None
        body = None
        status = 404
        retry_after = 0
        try:
            version, items = self.api.top()
            current, _ = match(items, ids, work["title"], sync["item_key"])
            state, _, body, detail = self._fulltext(current, version, bound_attachment=sync["attachment_key"])
        except IdentityReview as error:
            state, detail = "review", str(error)
        except ZoteroRetryableError as error:
            state, status, retry_after = None, error.status, error.retry_after
            when = f"等待约 {retry_after} 秒后" if retry_after else "稍后"
            detail = f"{error} 请{when}刷新此页，或返回收件箱再次点击「打开 PDF」。"
        except ZoteroError as error:
            state, detail = "failed", str(error)
            if error.status in (401, 403):
                status = 403
        invalidate = state not in (None, "ready")
        persist = invalidate and not self.store.read_only
        with self.store.connection(write=persist) as db:
            try:
                current_binding = self._current(db, sync, ids, state="ready", topic_id=topic_id)
            except Superseded:
                return None
            # Binding fields can change without changing the queue revision.
            binding_fields = ("library", "item_key", "attachment_key", "conflicting_key", "pmid", "doi")
            if any(current_binding[field] != sync[field] for field in binding_fields):
                return None
            if persist:
                db.execute("""UPDATE zotero_sync SET state=?, detail=?, checked_at=CURRENT_TIMESTAMP,
                                  attachment_key=NULL WHERE work_id=? AND library=?""",
                           (state, detail, sync["work_id"], self.library))
        if body is not None or not report_unavailable:
            return body
        if invalidate:
            detail = f"全文当前不可用。{detail} 请返回收件箱刷新状态。"
        raise FulltextUnavailable(detail, status=status, retry_after=retry_after)
