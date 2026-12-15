"""Stateless POST /api/pubmed/search adapter for a single-process guest server.

The server checks path, origin, media type and length before reading the body.
Call handle_search(raw_bytes) for (HTTP status, JSON-ready dictionary).
"""

import json
import re
import threading
import time
from datetime import date
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from .pubmed import BASE, IncompleteWindow, NoRedirects, parse_summary

MAX_BODY = 4096
MAX_RESPONSE = 2_000_000
LIMIT = 50
TIMEOUT = 15
INTERVAL = 0.55
_slot = threading.BoundedSemaphore(1)
_next_start = 0.0


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _parameters(body):
    if not isinstance(body, bytes) or len(body) > MAX_BODY:
        raise ValueError
    fields = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(fields, dict) or fields.keys() != {"query", "start", "end"}:
        raise ValueError
    if not all(isinstance(value, str) for value in fields.values()):
        raise ValueError
    term = fields["query"].strip()
    if not 1 <= len(term) <= 300 or re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", term):
        raise ValueError
    params = dict(term=term, retmax=LIMIT, retstart=0)
    start, end = fields["start"], fields["end"]
    if start or end:
        for day in (start, end):
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError
        if start > end:
            raise ValueError
        params.update(datetype="crdt", mindate=start.replace("-", "/"), maxdate=end.replace("-", "/"))
    return params


def _request(endpoint, params, deadline):
    # Only one worker owns the slot, including during spacing and late I/O.
    global _next_start
    if endpoint not in ("esearch.fcgi", "esummary.fcgi"):
        raise ValueError
    data = urlencode(dict(params, db="pubmed", retmode="json", tool="ResearchRadarInbox"))
    request = Request(BASE + endpoint, data=data.encode("ascii"),
                      headers={"Accept": "application/json", "User-Agent": "ResearchRadarInbox/1.0"})
    opener = build_opener(ProxyHandler({}), NoRedirects())
    if _next_start >= deadline:
        raise TimeoutError
    time.sleep(max(0, _next_start - time.monotonic()))
    now = time.monotonic()
    if now >= deadline:
        raise TimeoutError
    _next_start = now + INTERVAL
    with opener.open(request, timeout=deadline - now) as response:
        if response.status != 200:
            raise ValueError
        raw = bytearray()
        while len(raw) <= MAX_RESPONSE:
            if time.monotonic() >= deadline:
                raise TimeoutError
            chunk = response.read1(MAX_RESPONSE + 1 - len(raw))
            if not chunk:
                break
            raw.extend(chunk)
        if len(raw) > MAX_RESPONSE or response.headers.get("Content-Length") not in (None, str(len(raw))):
            raise ValueError
    if not raw:
        return {}
    payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(payload, dict) or payload.get("error") or payload.get("ERROR"):
        raise ValueError
    return payload


def _page(payload):
    page = payload["esearchresult"]
    count = page["count"]
    if not isinstance(count, str) or not re.fullmatch(r"0|[1-9][0-9]{0,14}", count):
        raise ValueError
    warnings = page.get("warninglist")
    if warnings:
        if (count != "0" or warnings.get("outputmessages") != ["No items found."]
                or any(key not in ("phrasesignored", "quotedphrasesnotfound") or value != []
                       for key, value in warnings.items() if key != "outputmessages")):
            raise ValueError
    if (page.get("errorlist") or page.get("ERROR") or page.get("error")
            or page.get("retstart", "0") != "0"):
        raise ValueError
    ids = page["idlist"]
    total = int(count)
    if not isinstance(ids, list) or len(ids) > min(total, LIMIT):
        raise ValueError
    valid = dict.fromkeys(i for i in ids if isinstance(i, str) and re.fullmatch(r"[1-9][0-9]{0,9}", i))
    return total, list(valid)


def _items(result, ids):
    uids = result["uids"]
    if not isinstance(uids, list) or len(uids) > LIMIT or result.get("error") or result.get("ERROR"):
        raise ValueError
    for pmid in ids:
        row = result.get(pmid)
        if uids.count(pmid) != 1 or not isinstance(row, dict) or row.get("ERROR"):
            continue
        try:
            paper = parse_summary(pmid, row)
            names = row.get("authors") or []
            authors = ", ".join(a["name"].strip() for a in names if isinstance(a, dict)
                                and isinstance(a.get("name"), str) and a["name"].strip())
            year = re.search(r"\b[1-9][0-9]{3}\b", paper.date)
            item = dict(pmid=pmid, title=paper.title, authors=authors, journal=paper.journal,
                        year=year.group() if year else "", doi=paper.doi or "")
            for value in item.values():
                value.encode("utf-8")
        except (IncompleteWindow, KeyError, TypeError, AttributeError, ValueError):
            continue
        yield item


def _response(status, reason, total=None, items=None, state="failed"):
    return status, dict(source="PubMed", state=state, reason=reason, hit_count=total,
                        fetched_count=len(items or []), limit=LIMIT, items=items or [])


def _search(params, deadline, confirm_hits):
    total = None
    try:
        total, ids = _page(_request("esearch.fcgi", params, deadline))
        confirm_hits(total)
        if not total:
            return _response(200, "", 0, state="complete")
        if not ids:
            return _response(502, "missing_response", total)
        payload = _request("esummary.fcgi", dict(id=",".join(ids), version="2.0"), deadline)
        items = list(_items(payload["result"], ids))
        if not items:
            return _response(502, "missing_response", total)
        if len(items) < min(total, LIMIT):
            return _response(200, "missing_records", total, items, "partial")
        if total > LIMIT:
            return _response(200, "limit", total, items, "truncated")
        return _response(200, "", total, items, "complete")
    except HTTPError as error:
        error.close()
        if error.code == 429:
            return _response(429, "rate_limited", total)
        if error.code in (408, 504):
            return _response(504, "timeout", total)
    except TimeoutError:
        return _response(504, "timeout", total)
    except URLError as error:
        if isinstance(error.reason, TimeoutError):
            return _response(504, "timeout", total)
    except KeyError:
        return _response(502, "missing_response", total)
    except (ValueError, TypeError, AttributeError, OSError, HTTPException, RecursionError):
        return _response(502, "upstream_error", total)
    return _response(502, "upstream_error", total)


def handle_search(body):
    try:
        params = _parameters(body)
    except (ValueError, RecursionError):
        return _response(400, "invalid_input")
    if not _slot.acquire(blocking=False):
        return _response(429, "rate_limited")

    # Socket timeouts alone do not bound DNS or slow streaming responses.
    deadline = time.monotonic() + TIMEOUT
    result = _response(502, "upstream_error")

    # Publish only the validated count. A late worker cannot mutate the response.
    confirmed = None

    def confirm_hits(total):
        nonlocal confirmed
        if time.monotonic() < deadline:
            confirmed = total

    def run():
        nonlocal result
        try:
            result = _search(params, deadline, confirm_hits)
        except Exception:
            # Never expose provider text or request details to stderr or a visitor.
            pass
        finally:
            _slot.release()

    worker = threading.Thread(target=run, daemon=True)
    try:
        worker.start()
    except RuntimeError:
        _slot.release()
        return _response(429, "rate_limited")
    worker.join(max(0, deadline - time.monotonic()))
    if worker.is_alive() or time.monotonic() >= deadline:
        return _response(504, "timeout", confirmed)
    return result
