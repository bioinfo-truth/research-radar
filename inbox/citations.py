"""Official Europe PMC and OpenAlex clients for one-hop citation discovery."""

import json
import os
import re
import time
from dataclasses import dataclass
from http.client import IncompleteRead
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, build_opener

from .store import normalize_doi

EUROPE_BASE = "https://www.ebi.ac.uk/europepmc/webservices/rest/"
OPENALEX_BASE = "https://api.openalex.org/"
PAGE_SIZE = 200
OPENALEX_BATCH = 50
ENRICH_BATCH = 10
MAX_RECORDS = 1000
ATTEMPTS = 3
TIMEOUT = 60
MAX_BYTES = 5_000_000
OPENALEX_SELECT = ("id,doi,ids,title,publication_date,publication_year,"
                   "primary_location,referenced_works,referenced_works_count")
TAGS = re.compile(r"</?[a-zA-Z][^>]{0,30}>")


def clean_title(value):
    return TAGS.sub("", value or "").strip()


class CitationError(RuntimeError):
    """A source query that could not be completed. kind: http, auth, missing, invalid."""

    def __init__(self, message, kind="http"):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class Record:
    source: str
    source_key: str
    pmid: str | None
    doi: str | None
    title: str
    date: str
    date_basis: str
    journal: str
    url: str

    @property
    def sort_date(self):
        if len(self.date) == 10:
            return self.date
        return f"{self.date}-00-00" if len(self.date) == 4 else ""


@dataclass(frozen=True)
class Page:
    records: tuple
    next_cursor: object
    total: int | None
    truncated: bool = False
    degraded: bool = False


def doi_url(doi):
    return f"https://doi.org/{doi}"


class CitationClient:
    """Bounded requests with three attempts per query; a failed query is skipped by the worker."""

    def __init__(self, openalex_mailto=None, enrich_europepmc=None):
        self.opener = build_opener()
        self.mailto = openalex_mailto or os.getenv("RR_OPENALEX_MAILTO")
        self.enrich_europepmc = (os.getenv("RR_EPMC_ENRICH") == "1"
                                 if enrich_europepmc is None else enrich_europepmc)
        self.last_start = 0

    def _get(self, url, label):
        headers = {"Accept": "application/json", "User-Agent": "ResearchRadarInbox/1.1"}
        last = None
        for attempt in range(ATTEMPTS):
            time.sleep(max(0, 0.15 - (time.monotonic() - self.last_start)))
            self.last_start = time.monotonic()
            try:
                with self.opener.open(Request(url, headers=headers), timeout=TIMEOUT) as response:
                    raw = response.read(MAX_BYTES + 1)
                if len(raw) > MAX_BYTES:
                    raise CitationError(f"{label} 响应超出大小上限", "invalid")
                try:
                    return json.loads(raw)
                except (UnicodeError, ValueError):
                    last = CitationError(f"{label} 返回了无效 JSON", "invalid")
            except HTTPError as error:
                with error:
                    if error.code in (401, 403):
                        raise CitationError(f"{label} 拒绝访问（HTTP {error.code}），已停止同类请求", "auth") from None
                    if error.code == 404:
                        raise CitationError(f"{label} 未找到记录（HTTP 404）", "missing") from None
                    last = CitationError(f"{label} HTTP {error.code}", "http")
                    if error.code not in (408, 429, 500, 502, 503, 504):
                        break
            except (URLError, TimeoutError, IncompleteRead, ConnectionError, OSError) as error:
                last = CitationError(f"{label} 请求失败：{error}", "http")
            if attempt + 1 < ATTEMPTS:
                time.sleep(2 ** attempt)
        raise last or CitationError(f"{label} 请求失败", "http")

    # -- Europe PMC ---------------------------------------------------------
    def _europe_handle(self, seed):
        if seed["pmid"]:
            return {"epmc_source": "MED", "epmc_id": seed["pmid"]}
        if seed["doi"]:
            query = f'DOI:"{seed["doi"]}"'
            payload = self._get(
                EUROPE_BASE + "search?" + urlencode(
                    {"query": query, "format": "json", "resultType": "lite", "pageSize": 5}),
                "Europe PMC 种子检索",
            )
            for row in (payload.get("resultList") or {}).get("result", []) or []:
                if normalize_doi(row.get("doi")) == seed["doi"] and row.get("id"):
                    return {"epmc_source": row.get("source") or "MED", "epmc_id": row["id"]}
            raise CitationError("Europe PMC 未收录该种子（无匹配 DOI）", "missing")
        raise CitationError("种子缺少 PMID 或 DOI", "invalid")

    def _enrich(self, rows):
        """Fill DOI and verifiable dates from the official core records."""
        keys = [(row.get("source"), row.get("id")) for row in rows
                if row.get("source") and row.get("id")]
        found = {}
        for start in range(0, len(keys), ENRICH_BATCH):
            batch = keys[start:start + ENRICH_BATCH]
            query = " OR ".join(f'(EXT_ID:"{identifier}" AND SRC:"{source}")'
                                for source, identifier in batch)
            payload = self._get(
                EUROPE_BASE + "search?" + urlencode(
                    {"query": query, "format": "json", "resultType": "core", "pageSize": 100}),
                "Europe PMC 书目补全",
            )
            for row in (payload.get("resultList") or {}).get("result", []) or []:
                found[(row.get("source"), row.get("id"))] = row
        return found

    def _europe_page(self, handle, direction, cursor):
        endpoint = "references" if direction == "backward" else "citations"
        page = int(cursor or 1)
        source = handle["epmc_source"]
        identifier = handle["epmc_id"]
        payload = self._get(
            f"{EUROPE_BASE}{quote(source)}/{quote(identifier)}/{endpoint}?"
            + urlencode({"format": "json", "pageSize": PAGE_SIZE, "page": page}),
            f"Europe PMC {endpoint}",
        )
        raw_total = payload.get("hitCount")
        total = None if raw_total is None else int(raw_total)
        key = "referenceList" if direction == "backward" else "citationList"
        inner = "reference" if direction == "backward" else "citation"
        rows = (payload.get(key) or {}).get(inner) or []
        degraded = False
        if rows and self.enrich_europepmc:
            try:
                core = self._enrich(rows)
            except CitationError as error:
                if error.kind == "auth":
                    raise
                core, degraded = {}, True
        else:
            core = {}
        records = []
        for row in rows:
            source_id = row.get("source")
            local_id = row.get("id")
            if not source_id or not local_id:
                continue
            book = core.get((source_id, local_id)) or {}
            year = book.get("pubYear") or row.get("pubYear")
            first = book.get("firstPublicationDate") or ""
            if len(first) == 10:
                published, basis = first, "europepmc:firstPublicationDate"
            elif year:
                published, basis = str(year), f"europepmc:pubYear={year}"
            else:
                published, basis = "", "europepmc:none"
            pmid = str(book.get("pmid") or "") if str(book.get("pmid") or "").isdigit() else (
                str(local_id) if source_id == "MED" and str(local_id).isdigit() else None)
            records.append(Record(
                source="europepmc",
                source_key=f"{source_id}:{local_id}",
                pmid=pmid,
                doi=normalize_doi(book.get("doi")),
                title=clean_title(book.get("title") or row.get("title")),
                date=published,
                date_basis=basis,
                journal=(book.get("journalInfo", {}).get("journal", {}).get("title")
                         or row.get("journalAbbreviation") or ""),
                url=f"https://europepmc.org/article/{quote(str(source_id))}/{quote(str(local_id))}",
            ))
        offset = (page - 1) * PAGE_SIZE
        if rows and total is None:
            next_cursor = page + 1 if len(rows) >= PAGE_SIZE else None
        elif rows:
            next_cursor = page + 1 if offset + len(rows) < total else None
        else:
            next_cursor = None
        truncated = total is not None and total > MAX_RECORDS and offset + len(rows) >= MAX_RECORDS
        if truncated:
            next_cursor = None
        return Page(tuple(records), next_cursor, total, truncated, degraded)

    # -- OpenAlex -----------------------------------------------------------
    def _openalex_handle(self, seed, direction):
        if seed["pmid"]:
            url = OPENALEX_BASE + "works?" + urlencode({
                "filter": f"pmid:{seed['pmid']}", "per-page": 1, "select": OPENALEX_SELECT})
        elif seed["doi"]:
            url = f"{OPENALEX_BASE}works/https://doi.org/{quote(seed['doi'], safe='/')}?select={OPENALEX_SELECT}"
        else:
            raise CitationError("种子缺少 PMID 或 DOI", "invalid")
        payload = self._get(url, "OpenAlex 种子检索")
        if seed["pmid"]:
            results = payload.get("results") or []
            if seed["doi"]:
                exact = [row for row in results
                         if normalize_doi(row.get("doi")) == seed["doi"]]
                results = exact or results
            if len({row.get("id") for row in results}) > 1:
                raise CitationError("OpenAlex 的种子 PMID 匹配到多篇作品，需人工核对", "invalid")
            work = results[0] if results else None
        else:
            work = payload if payload.get("id") else None
        if not work:
            raise CitationError("OpenAlex 未收录该种子", "missing")
        handle = {"work": str(work["id"]).rsplit("/", 1)[-1]}
        if direction == "backward":
            references = [str(value).rsplit("/", 1)[-1] for value in work.get("referenced_works") or []]
            handle["references"] = references
            count = work.get("referenced_works_count")
            handle["ref_count"] = None if count is None else int(count)
        return handle

    @staticmethod
    def _openalex_record(work):
        identifier = str(work["id"]).rsplit("/", 1)[-1]
        ids = work.get("ids") or {}
        pmid = str(ids.get("pmid") or "").rstrip("/").rsplit("/", 1)[-1]
        first = work.get("publication_date") or ""
        if len(first) == 10:
            published, basis = first, "openalex:publication_date"
        elif work.get("publication_year"):
            published, basis = str(work["publication_year"]), (
                f"openalex:publication_year={work['publication_year']}")
        else:
            published, basis = "", "openalex:none"
        location = work.get("primary_location") or {}
        landing_page = location.get("landing_page_url") or ""
        try:
            landing = urlsplit(landing_page)
            valid_landing = landing.scheme in ("http", "https") and landing.hostname
        except (TypeError, ValueError):
            valid_landing = False
        return Record(
            source="openalex",
            source_key=identifier,
            pmid=pmid if pmid.isdigit() else None,
            doi=normalize_doi(work.get("doi")),
            title=clean_title(work.get("title")),
            date=published,
            date_basis=basis,
            journal=(location.get("source") or {}).get("display_name") or "",
            url=landing_page if valid_landing else f"https://openalex.org/{identifier}",
        )

    def _openalex_page(self, handle, direction, cursor):
        work = handle["work"]
        if direction == "backward":
            references = handle.get("references") or []
            raw_count = handle.get("ref_count")
            ref_count = None if raw_count is None else int(raw_count)
            index = int(cursor or 0)
            batch = references[index * OPENALEX_BATCH:(index + 1) * OPENALEX_BATCH]
            if not batch:
                return Page(tuple(), None, ref_count,
                            bool(ref_count is not None and len(references) < ref_count))
            url = OPENALEX_BASE + "works?" + urlencode({
                "filter": "openalex:" + "|".join(batch),
                "per-page": OPENALEX_BATCH,
                "select": OPENALEX_SELECT,
            })
            payload = self._get(url, "OpenAlex 参考文献书目")
            records = tuple(self._openalex_record(work) for work in payload.get("results") or [])
            next_cursor = index + 1 if (index + 1) * OPENALEX_BATCH < len(references) else None
            at_limit = (index + 1) * OPENALEX_BATCH >= MAX_RECORDS
            truncated = ref_count is not None and ref_count > len(references)
            if at_limit and next_cursor is not None:
                truncated = True
                next_cursor = None
            return Page(records, next_cursor, ref_count, truncated)
        params = {
            "filter": f"cites:{work}",
            "per-page": PAGE_SIZE,
            "cursor": cursor or "*",
            "select": OPENALEX_SELECT,
        }
        if self.mailto:
            params["mailto"] = self.mailto
        payload = self._get(OPENALEX_BASE + "works?" + urlencode(params), "OpenAlex 前向引用")
        meta = payload.get("meta") or {}
        raw_count = meta.get("count")
        total = None if raw_count is None else int(raw_count)
        records = tuple(self._openalex_record(row) for row in payload.get("results") or [])
        next_cursor = meta.get("next_cursor")
        return Page(records, next_cursor, total, False)

    # -- public interface ---------------------------------------------------
    def handle(self, seed, source, direction):
        if source == "europepmc":
            return self._europe_handle(seed)
        if source == "openalex":
            return self._openalex_handle(seed, direction)
        raise CitationError(f"未知来源：{source}", "invalid")

    def page(self, source, handle, direction, cursor):
        if source == "europepmc":
            return self._europe_page(handle, direction, cursor)
        if source == "openalex":
            return self._openalex_page(handle, direction, cursor)
        raise CitationError(f"未知来源：{source}", "invalid")
