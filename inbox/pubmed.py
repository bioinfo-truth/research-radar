"""Bounded, official PubMed E-utilities client."""

import json
import os
import time
from dataclasses import dataclass
from datetime import timedelta
from http.client import IncompleteRead
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from research.m0.collection.verify import (
    IncompleteWindow, NoRedirects, check, digest, parse_page, retry_after, validate_page,
)

BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
MAX_HITS = 500
BATCH_SIZE = 50
ONE_DAY = timedelta(days=1)


@dataclass(frozen=True)
class Paper:
    pmid: str
    title: str
    date: str
    sort_date: str
    journal: str
    doi: str | None = None


class PubMed:
    def __init__(self):
        self.opener = build_opener(NoRedirects())
        self.contact = os.getenv("RR_EUTILS_CONTACT_EMAIL")
        self.last_start = 0

    def request(self, endpoint, params):
        args = dict(params, db="pubmed", retmode="json", tool="ResearchRadarInbox")
        if self.contact:
            args["email"] = self.contact
        request = Request(BASE + endpoint + "?" + urlencode(args),
                          headers={"Accept": "application/json", "User-Agent": "ResearchRadarInbox/1.0"})
        for attempt in range(3):
            time.sleep(max(0, 0.55 - (time.monotonic() - self.last_start)))
            self.last_start = time.monotonic()
            try:
                with self.opener.open(request, timeout=15) as response:
                    raw = response.read(2_000_001)
                check(len(raw) <= 2_000_000, "PubMed 响应超出大小上限")
                try:
                    return json.loads(raw), digest(raw)
                except (UnicodeError, ValueError) as error:
                    raise IncompleteWindow("PubMed 返回了无效 JSON") from error
            except HTTPError as error:
                with error:
                    check(error.code in (408, 429, 500, 502, 503, 504), f"PubMed HTTP {error.code}")
                    wait = retry_after(error.headers.get("Retry-After"))
                check(wait <= 15, "PubMed 要求稍后重试")
            except (URLError, TimeoutError, IncompleteRead, ConnectionError):
                wait = 0
            if attempt < 2:
                time.sleep(max(wait, 2 ** attempt))
        raise IncompleteWindow("PubMed 请求失败，已用完重试次数")

    def search(self, query, start, end, kind):
        dates = f"{start}:{end - ONE_DAY}".replace("-", "/")
        date_filter = f"{dates}[crdt]"
        if kind == "incremental":
            date_filter = f"({date_filter} OR {dates}[mdat])"
        payload, sha = self.request("esearch.fcgi", {
            "term": f"({query}) AND {date_filter}", "retmax": MAX_HITS, "retstart": 0,
        })
        # PubMed uses this informational message for some valid empty windows.
        if isinstance(payload, dict) and isinstance(data := payload.get("esearchresult"), dict):
            if data.get("warninglist") == {"outputmessages": ["No items found."]} and data.get("count") == "0":
                data = {key: value for key, value in data.items() if key != "warninglist"}
                payload = dict(payload, esearchresult=data)
        count, records, _ = parse_page("pubmed", payload, 0, sha)
        check(count <= MAX_HITS, f"命中 {count} 篇，超过 {MAX_HITS} 篇上限。请缩小检索范围。")
        pmids = [record.source_key for record in records]
        check(validate_page(count, pmids, set(), MAX_HITS, MAX_HITS), "PubMed 未返回全部 PMID")
        return pmids, sha

    def summaries(self, pmids):
        payload, sha = self.request("esummary.fcgi", {"id": ",".join(pmids), "version": "2.0"})
        try:
            result = payload["result"]
            ids = result["uids"]
            check(len(ids) == len(pmids) and set(ids) == set(pmids), "PubMed 书目批次缺失或重复")
            papers = []
            for pmid in pmids:
                row = result[pmid]
                check(row["uid"] == pmid and not row.get("error"), "PubMed 书目标识不符")
                title = row["title"].strip()
                check(bool(title), "PubMed 书目缺少标题")
                published = row.get("pubdate") or row.get("epubdate") or ""
                sort_date = row.get("sortpubdate") or ""
                journal = row.get("source") or ""
                check(all(isinstance(field, str) for field in (published, sort_date, journal)),
                      "PubMed 返回了无效书目字段")
                article_ids = row.get("articleids")
                doi = next((item["value"] for item in article_ids
                            if isinstance(item, dict) and item.get("idtype") == "doi"
                            and isinstance(item.get("value"), str)), None) if isinstance(article_ids, list) else None
                papers.append(Paper(pmid, title, published, sort_date[:10], journal, doi))
            return papers, sha
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise IncompleteWindow("PubMed 返回了无效书目") from error
