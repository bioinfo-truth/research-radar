"""Bounded public Crossref reads and authorized WeChat window imports."""

import json
import re
from datetime import date, datetime
from html.parser import HTMLParser
from http.client import HTTPException
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from .store import normalize_doi

MAX_ITEMS = 25000
MAX_BYTES = 32 * 1024 * 1024
ISSN = re.compile(r"[0-9]{4}-?[0-9]{3}[0-9X]")
SOURCE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


def utc_day(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Use a UTC date in YYYY-MM-DD format.")
    return date.fromisoformat(value)


def text_field(value, *, required=False, limit=16000):
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ValueError("Missing or invalid text field.")
    return value.strip()


def public_url(value):
    value = text_field(value, limit=2048)
    if value:
        url = urlsplit(value)
        if (url.scheme not in ("https", "http") or not url.hostname or
                url.username is not None or url.password is not None or any(c.isspace() for c in value)):
            raise ValueError("Expected an HTTP(S) article link without credentials.")
    return value


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def _plain(value):
    parser = _Text()
    parser.feed(text_field(value, limit=200000))
    parser.close()
    return " ".join(" ".join(parser.parts).split())[:16000]


def _publication(row, key):
    value = row.get(key)
    if not value:
        return ""
    parts = value["date-parts"][0]
    if not parts or not 1 <= len(parts) <= 3 or any(type(part) is not int for part in parts):
        raise ValueError("Invalid Crossref publication date.")
    year, month, day = (parts + [1, 1])[:3]
    date(year, month, day)
    return "-".join(f"{part:0{width}d}" for part, width in zip(parts, (4, 2, 2)))


def _first_text(row, key):
    fields = row.get(key) or []
    if not isinstance(fields, list):
        raise ValueError("Invalid Crossref text list.")
    return text_field(fields[0]) if fields else ""


def _journal_record(row):
    doi = normalize_doi(text_field(row.get("DOI"), required=True))
    if not doi:
        raise ValueError("Crossref record has no valid DOI.")
    online = _publication(row, "published-online")
    printed = _publication(row, "published-print")
    volume, issue = text_field(row.get("volume")), text_field(row.get("issue"))
    return {
        "external_id": doi, "kind": "paper", "doi": doi, "pmid": "",
        "title": _plain(_first_text(row, "title")), "summary": _plain(row.get("abstract")),
        "url": public_url(row.get("URL")) or f"https://doi.org/{doi}",
        "journal": _first_text(row, "container-title"), "volume": volume, "issue": issue,
        "online_date": online, "print_date": printed,
        "date": printed or online or _publication(row, "published") or _publication(row, "issued"),
        "stage": "issue" if printed else "online",
    }


def _crossref_request(url):
    request = Request(url, headers={"User-Agent": "ResearchRadar/1.0 (public journal monitoring)"})
    with urlopen(request, timeout=20) as response:
        raw = response.read(MAX_BYTES + 1)
        length = response.headers.get("Content-Length") if not response.headers.get("Transfer-Encoding") else None
    if len(raw) > MAX_BYTES:
        raise ValueError("Crossref response exceeded the byte limit.")
    if length is not None and len(raw) != int(length):
        raise HTTPException("Incomplete Crossref response body.")
    return json.loads(raw)


def journal_window(issn, start, end, *, request=_crossref_request):
    """Verify a whole cursor scan before publishing any items."""
    cursor = "*"
    rows = {}
    total = None
    page_size = 200
    lower, upper = (f"{day}T00:00:00.000000+00:00" for day in (start, end))
    for _ in range(MAX_ITEMS // page_size + 1):
        query = urlencode({
            "filter": f"type:journal-article,from-index-date:{start}T00:00:00,until-index-date:{end}T00:00:00",
            "rows": page_size, "cursor": cursor,
        })
        response = request(f"https://api.crossref.org/journals/{issn}/works?{query}")
        if response.get("status") != "ok":
            raise ValueError("Crossref did not return a successful listing.")
        message = response["message"]
        count, items = message["total-results"], message["items"]
        if type(count) is not int or not 0 <= count <= MAX_ITEMS or not isinstance(items, list):
            raise ValueError("Invalid or oversized Crossref result set.")
        if total is None:
            total = count
        if count != total or len(items) != min(page_size, total - len(rows)):
            raise ValueError("Crossref count or page length changed during the scan.")
        for item in items:
            record = _journal_record(item)
            indexed = datetime.fromisoformat(item["indexed"]["date-time"].replace("Z", "+00:00"))
            stamp = indexed.isoformat(timespec="microseconds")
            if indexed.utcoffset() is None or indexed.utcoffset().total_seconds() != 0:
                raise ValueError("Crossref index time did not use UTC.")
            if not lower <= stamp <= upper:
                raise ValueError("Crossref returned a record outside the requested index window.")
            key = record["external_id"]
            if key in rows:
                raise ValueError("Crossref repeated a DOI during pagination.")
            rows[key] = dict(record, indexed_at=stamp) if stamp < upper else None
        if len(rows) == total:
            return [row for row in rows.values() if row is not None]
        cursor = text_field(message.get("next-cursor"), required=True, limit=10000)
    raise ValueError("Crossref cursor scan exceeded the page limit.")


def wechat_window(root, account, start, end):
    if root is None:
        raise ValueError("No authorized WeChat export directory was configured.")
    root = root.resolve()
    path = (root / account / f"{start}_{end}.json").resolve()
    if not path.is_relative_to(root):
        raise ValueError("WeChat export must be inside the authorized export directory.")
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_BYTES + 1)
    except FileNotFoundError as error:
        raise ValueError("No authorized full-window WeChat export is available.") from error
    if len(raw) > MAX_BYTES:
        raise ValueError("WeChat export exceeded the byte limit.")
    envelope = json.loads(raw)
    if ((envelope.get("account"), envelope.get("start"), envelope.get("end")) != (account, start, end)
            or envelope.get("complete") is not True):
        raise ValueError("WeChat export does not attest completeness for this account and window.")
    items = envelope.get("items")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError("Invalid or oversized WeChat export.")
    rows = []
    for row in items:
        day = str(utc_day(row.get("date")))
        if not start <= day < end:
            raise ValueError("WeChat article falls outside the requested publication window.")
        rows.append({
            "external_id": text_field(row.get("id"), required=True, limit=512), "kind": "post",
            "title": text_field(row.get("title")), "summary": text_field(row.get("summary")),
            "url": public_url(row.get("url")), "date": day,
        })
    return rows
