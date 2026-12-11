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
    IncompleteWindow, NoRedirects, check, digest, parse_page, retry_after,
)

from .classification import normalize_publication_types

BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
MAX_HITS = 500          # one request for a small window; kept for callers that bound a window
PAGE_SIZE = 1_000       # page size when a window needs paging
LEAF_LIMIT = 6_000      # largest window that offset paging can still retrieve in full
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
    publication_types: tuple[str, ...] = ()


class PubMed:
    def __init__(self):
        self.opener = build_opener(NoRedirects())
        self.contact = os.getenv("RR_EUTILS_CONTACT_EMAIL")
        self.last_start = 0
        self.min_interval = 0.55

    def request(self, endpoint, params):
        args = dict(params, db="pubmed", retmode="json", tool="ResearchRadarInbox")
        if self.contact:
            args["email"] = self.contact
        request = Request(BASE + endpoint + "?" + urlencode(args),
                          headers={"Accept": "application/json", "User-Agent": "ResearchRadarInbox/1.0"})
        for attempt in range(3):
            time.sleep(max(0, self.min_interval - (time.monotonic() - self.last_start)))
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
        """Collect every PMID in the window, splitting and paging when needed."""
        pmids, trace = self.collect_ids(query, start, end, kind)
        return pmids, digest(json.dumps([row["sha256"] for row in trace]).encode())

    def collect_ids(self, query, start, end, kind):
        """Return (pmids, trace) for a window of any size.

        A window larger than LEAF_LIMIT is split by date until every leaf can be
        paged out in full; PubMed stops serving offsets above roughly 7,000, so a
        leaf that never falls below the limit is reported as incomplete rather
        than silently truncated.
        """
        trace = []

        def request(first, last, offset):
            dates = f"{first}:{last - ONE_DAY}".replace("-", "/")
            date_filter = f"{dates}[crdt]"
            if kind == "incremental":
                date_filter = f"({date_filter} OR {dates}[mdat])"
            payload, sha = self.request("esearch.fcgi", {
                "term": f"({query}) AND {date_filter}", "retmax": PAGE_SIZE, "retstart": offset,
            })
            # PubMed uses this informational message for some valid empty windows.
            if isinstance(payload, dict) and isinstance(data := payload.get("esearchresult"), dict):
                warnings = data.get("warninglist")
                if (data.get("count") == "0" and isinstance(warnings, dict)
                        and warnings.get("outputmessages") == ["No items found."]
                        and all(key in ("phrasesignored", "quotedphrasesnotfound") and value == []
                                for key, value in warnings.items() if key != "outputmessages")):
                    data = {key: value for key, value in data.items() if key != "warninglist"}
                    payload = dict(payload, esearchresult=data)
            count, records, _ = parse_page("pubmed", payload, offset, sha)
            return count, [record.source_key for record in records], sha

        def scan(first, last):
            count, page, sha = request(first, last, 0)
            trace.append({"window": [str(first), str(last)], "offset": 0, "count": count,
                          "returned": len(page), "sha256": sha})
            if count > LEAF_LIMIT:
                check((last - first) > ONE_DAY, f"{first} 单日命中 {count} 篇，无法再拆窗")
                window = f"拆窗 {first} 至 {last}"
                expected = min(PAGE_SIZE, count)
                check(len(page) == expected, f"{window}：父窗首屏返回 {len(page)} 条，预期 {expected} 条")
                check(len(set(page)) == len(page), f"{window}：父窗首屏返回重复编号")
                middle = first + timedelta(days=(last - first).days // 2)
                found = scan(first, middle)
                # A PMID may match crdt in one child and mdat in another.
                found.update(scan(middle, last))
                check(len(found) == count,
                      f"{window} 的唯一编号数 {len(found)} 与报告计数 {count} 不符")
                missing = sum(pmid not in found for pmid in page)
                check(missing == 0, f"{window}：子窗并集缺少父窗首屏中的 {missing} 个编号")
                return found
            found = {}
            check(count != 0 or not page, "返回条数与报告计数不符")
            for offset in range(0, count, PAGE_SIZE):
                if offset:
                    observed, page, sha = request(first, last, offset)
                    trace.append({"window": [str(first), str(last)], "offset": offset, "count": observed,
                                  "returned": len(page), "sha256": sha})
                    check(observed == count, "分页期间报告计数发生变化")
                expected = min(PAGE_SIZE, count - offset)
                check(len(page) == expected, "返回条数与报告计数不符")
                page_ids = dict.fromkeys(page)
                check(len(page_ids) == len(page) and found.keys().isdisjoint(page_ids), "分页返回重复编号")
                found.update(page_ids)
            check(len(found) == count, "窗口内编号数与报告计数不符")
            return found

        return list(scan(start, end)), trace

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
                types = row.get("pubtype")
                publication_types = (
                    normalize_publication_types(types)
                    if isinstance(types, list) and all(isinstance(value, str) for value in types) else ()
                )
                papers.append(Paper(pmid, title, published, sort_date[:10], journal, doi, publication_types))
            return papers, sha
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise IncompleteWindow("PubMed 返回了无效书目") from error
