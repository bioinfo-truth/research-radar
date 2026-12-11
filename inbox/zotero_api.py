"""The versioned Zotero Web API calls used by the inbox."""

import hashlib
import json
import re
import ssl
import subprocess
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException, InvalidURL
from math import ceil
from threading import Lock
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

API_ROOT = "https://api.zotero.org"
ITEM_KEY = re.compile(r"[23456789A-NP-Z]{8}")
MAX_PDF = 64 * 1024 * 1024
MAX_JSON = 16 * 1024 * 1024


class ZoteroError(Exception):
    def __init__(self, message, *, status=None):
        super().__init__(message)
        self.status = status


class ZoteroRetryableError(ZoteroError):
    """A connection failure or an upstream response that permits retrying."""

    def __init__(self, message, *, status=503, retry_after=0):
        super().__init__(message, status=status)
        self.retry_after = retry_after


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def web_url(item, library):
    href = item.get("links", {}).get("alternate", {}).get("href", "")
    try:
        parsed = urlsplit(href)
        if (parsed.scheme == "https" and parsed.netloc in ("www.zotero.org", "zotero.org")
                and parsed.path.rstrip("/").endswith("/items/" + item["key"])
                and not (parsed.query or parsed.fragment)):
            return href
    except ValueError:
        pass
    return f'https://www.zotero.org/{library}/items/{item["key"]}'


def pdf_bytes(data, pdfinfo):
    if not data.startswith(b"%PDF-") or len(data) > MAX_PDF:
        return None
    try:
        check = subprocess.run([pdfinfo, "-"], input=data, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise ZoteroError("PDF 核验工具不可用或超时。") from None
    return data if check.returncode == 0 else None


class ZoteroAPI:
    def __init__(self, library_type, library_id, key, pdfinfo, *, linked_root=None):
        if library_type not in ("user", "group") or not re.fullmatch(r"[1-9][0-9]*", library_id):
            raise ValueError("Zotero 文库类型或标识无效。")
        self.library = f"{library_type}s/{library_id}"
        self.headers = {"Zotero-API-Version": "3", "Zotero-API-Key": key}
        self.pdfinfo = pdfinfo
        self.linked_root = linked_root
        self.opener = build_opener(NoRedirect())
        self._wait = (0, 429)
        self._wait_lock = Lock()
        self.denied = False
        self.cached_top = None

    @property
    def backoff_until(self):
        return self._wait[0]

    def _request(self, url, *, method="GET", data=None, headers=None, api=True, limit=MAX_JSON):
        if api and self.denied:
            raise ZoteroError("Zotero 已拒绝访问，修复权限后重启收件箱。", status=403)
        deadline, wait_status = self._wait
        remaining = ceil(deadline - monotonic())
        if remaining > 0:
            raise self._unavailable(wait_status, remaining)
        # Only origin requests receive the API key. Signed file URLs use a fresh request.
        try:
            request = Request(url, data=data, headers=(self.headers if api else {}) | (headers or {}),
                              method=method)
            response = self.opener.open(request, timeout=25)
        except HTTPError as error:
            with error:
                self._backoff(error.headers, api, error.code)
                if api and error.code in (401, 403):
                    self.denied = True
                if error.code in (429, 503):
                    raise self._unavailable(error.code, ceil(self.backoff_until - monotonic())) from None
                return error.code, error.headers, b""
        except (OSError, HTTPException, ValueError) as error:
            cause = error.reason if isinstance(error, URLError) else error
            if isinstance(cause, ssl.SSLCertVerificationError):
                raise ZoteroError("无法验证 Zotero 或文件存储的证书。") from None
            if isinstance(cause, (InvalidURL, ValueError)):
                raise ZoteroError("Zotero 或文件存储的请求地址无效。") from None
            raise ZoteroRetryableError("Zotero 或文件存储的连接暂时中断。") from None
        with response:
            self._backoff(response.headers, api, response.status)
            try:
                body = response.read(limit + 1)
            except (OSError, HTTPException):
                raise ZoteroRetryableError("Zotero 响应未完整读取。") from None
            if len(body) > limit:
                raise ZoteroError("Zotero 响应超过收件箱大小限制。")
            # A bounded HTTPResponse.read can return short at EOF without raising.
            if response.length:
                raise ZoteroRetryableError("Zotero 响应未完整读取。")
            return response.status, response.headers, body

    def _backoff(self, headers, api, status):
        if not api and status not in (429, 503):
            return
        backoff = headers.get("Backoff", "")
        retry_after = headers.get("Retry-After", "")
        delay = int(backoff) if backoff.isascii() and backoff.isdigit() else 0
        if retry_after.isascii() and retry_after.isdigit():
            delay = max(delay, int(retry_after))
        elif retry_after:
            try:
                retry_at = parsedate_to_datetime(retry_after)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                delay = max(delay, ceil(retry_at.timestamp() - time.time()))
            except (ValueError, OverflowError, OSError):
                pass
        if status == 429:
            delay = max(delay, 5)
        if delay:
            until = monotonic() + delay
            with self._wait_lock:
                if until > self.backoff_until:
                    self._wait = (until, 503 if status == 503 else 429)

    @staticmethod
    def _unavailable(status, retry_after):
        message = ("Zotero 请求达到限额。" if status == 429 else
                   "Zotero 或文件存储暂时不可用。")
        return ZoteroRetryableError(message, status=status, retry_after=max(0, retry_after))

    def _url(self, path):
        return f"{API_ROOT}/{self.library}/{path}"

    @staticmethod
    def _check(status, expected=200):
        if status == expected:
            return
        detail = {
            401: "Zotero 拒绝认证，修复配置后重启收件箱。",
            403: "Zotero 拒绝访问，修复权限后重启收件箱。",
            409: "Zotero 文库暂时锁定，可补同步。",
            412: "Zotero 中的数据已变化，可补同步重新核对。",
            413: "Zotero 文件存储配额或大小限制阻止了上传。",
            429: "Zotero 请求达到限额，请稍后补同步。",
        }.get(status, f"Zotero 请求失败（HTTP {status}），可补同步。")
        raise ZoteroError(detail, status=status)

    @staticmethod
    def _json(body, kind):
        try:
            result = json.loads(body)
        except (ValueError, UnicodeError):
            result = None
        if not isinstance(result, kind):
            raise ZoteroError("Zotero 返回的数据格式无法核对。")
        return result

    def _list(self, path, *, cached=None):
        items = []
        version = None
        while True:
            headers = {"If-Modified-Since-Version": str(cached[0])} if not items and cached else None
            query = urlencode({"limit": 100, "start": len(items), "includeTrashed": 1})
            status, meta, body = self._request(self._url(f"{path}?{query}"), headers=headers)
            if status == 304 and cached and not items:
                return cached
            self._check(status)
            try:
                current, total = int(meta["Last-Modified-Version"]), int(meta["Total-Results"])
            except (TypeError, ValueError):
                raise ZoteroError("Zotero 未提供可核对的文库版本或分页计数。") from None
            if version is not None and version != current:
                raise ZoteroError("读取时 Zotero 文库已变化，可补同步。")
            version = current
            batch = self._json(body, list)
            self._validate_items(batch)
            items.extend(batch)
            if len(items) == total and len({row["key"] for row in items}) == total:
                return version, items
            if len(items) >= total or not batch:
                raise ZoteroError("Zotero 分页不完整，可补同步。")

    @staticmethod
    def _validate_items(items):
        for item in items:
            if (not isinstance(item, dict) or not ITEM_KEY.fullmatch(str(item.get("key", "")))
                    or not isinstance(item.get("data"), dict)):
                raise ZoteroError("Zotero 返回了无法核对的条目。")

    def top(self):
        self.cached_top = self._list("items/top", cached=self.cached_top)
        return self.cached_top

    def children(self, key):
        return self._list(f"items/{key}/children")

    def item(self, key):
        status, _, body = self._request(self._url(f"items/{key}"))
        if status == 404:
            return None
        self._check(status)
        item = self._json(body, dict)
        self._validate_items([item])
        if item["key"] != key:
            raise ZoteroError("Zotero 返回了不同的条目。")
        return item

    def create(self, data, version):
        headers = {"If-Unmodified-Since-Version": str(version), "Content-Type": "application/json"}
        status, _, body = self._request(self._url("items"), method="POST",
                                        data=json.dumps([data]).encode(), headers=headers)
        self._check(status)
        result = self._json(body, dict)
        item = result.get("successful", {}).get("0")
        if item is None:
            code = result.get("failed", {}).get("0", {}).get("code")
            if code in (401, 403):
                self.denied = True
            if isinstance(code, int) and code >= 400:
                self._check(code)
            raise ZoteroError("Zotero 未确认条目创建。")
        self._validate_items([item])
        return item

    def read_pdf(self, item):
        data = item["data"]
        mode = data.get("linkMode")
        if mode == "linked_file":
            return self._linked_pdf(data.get("path", ""))
        if mode not in ("imported_file", "imported_url"):
            return None, "Zotero 附件类型无法核验。"
        status, headers, body = self._request(self._url(f'items/{item["key"]}/file'), limit=MAX_PDF)
        if status in (301, 302, 303, 307, 308):
            target = headers.get("Location", "")
            try:
                parsed = urlsplit(target)
                valid = parsed.scheme == "https" and parsed.hostname and not (parsed.username or parsed.password)
            except ValueError:
                valid = False
            if not valid:
                raise ZoteroError("Zotero 返回了不可用的文件地址。")
            status, headers, body = self._request(target, api=False, limit=MAX_PDF)
            if status in (401, 403):
                raise ZoteroError("Zotero 文件存储拒绝访问，请核对附件权限后补同步。", status=status)
        if status == 404:
            return None, "Zotero 存储中的 PDF 文件缺失。"
        self._check(status)
        # A stale Zotero Storage copy may exist when a personal library uses WebDAV.
        digest = data.get("md5")
        if digest and hashlib.md5(body, usedforsecurity=False).hexdigest() != digest.lower():
            return None, "PDF 文件校验值与 Zotero 附件记录不一致。"
        return self._verified_pdf(body)

    def _verified_pdf(self, body):
        verified = pdf_bytes(body, self.pdfinfo)
        return (verified, "") if verified else (None, "文件未通过 PDF 格式或大小核验。")

    def _linked_pdf(self, value):
        if not self.linked_root or not value:
            return None, "未配置可用的 Zotero 链接文件路径。"
        try:
            path = self.linked_root / value.removeprefix("attachments:")
            path = path.resolve(strict=True)
            if not path.is_relative_to(self.linked_root) or not path.is_file():
                return None, "Zotero 链接文件不在获准目录内或路径无效。"
            with path.open("rb") as file:
                return self._verified_pdf(file.read(MAX_PDF + 1))
        except FileNotFoundError:
            return None, "Zotero 链接的 PDF 文件缺失。"
        except PermissionError:
            return None, "Zotero 链接的 PDF 文件拒绝访问。"
        except (OSError, ValueError, RuntimeError):
            return None, "Zotero 链接文件无法读取。"

    def upload_pdf(self, key, body, still_selected):
        url = self._url(f"items/{key}/file")
        headers = {"If-None-Match": "*", "Content-Type": "application/x-www-form-urlencoded"}
        form = {"md5": hashlib.md5(body, usedforsecurity=False).hexdigest(), "filename": "fulltext.pdf",
                "filesize": len(body), "mtime": int(time.time() * 1000)}
        still_selected()
        status, _, payload = self._request(url, method="POST", data=urlencode(form).encode(), headers=headers)
        self._check(status)
        grant = self._json(payload, dict)
        if grant.get("exists") == 1:
            return
        target = urlsplit(grant.get("url", ""))
        if (target.scheme != "https" or not target.hostname or target.username or target.password
                or not all(isinstance(grant.get(key), str) for key in
                           ("contentType", "prefix", "suffix", "uploadKey"))):
            raise ZoteroError("Zotero 返回了不可用的上传授权。")
        still_selected()
        status, _, _ = self._request(
            grant["url"], method="POST", data=grant["prefix"].encode() + body + grant["suffix"].encode(),
            headers={"Content-Type": grant["contentType"]}, api=False,
        )
        self._check(status, 201)
        still_selected()
        status, _, _ = self._request(url, method="POST", data=urlencode({"upload": grant["uploadKey"]}).encode(),
                                     headers=headers)
        self._check(status, 204)
