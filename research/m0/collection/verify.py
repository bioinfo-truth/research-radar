"""A bounded, credential-free collection experiment. Uses only Python's standard library."""

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
import hashlib
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


SOURCES = ("pubmed", "europe_pmc")
ENDPOINTS = {
    "pubmed": "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
    "europe_pmc": "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
}
QUERY_VERSION = "sleep-memory-created-v1"
PAGE_SIZE = 8
MAX_HITS = 100
MAX_RESPONSE_BYTES = 1_000_000
ONE_DAY = timedelta(days=1)
EUROPE_SORTS = {"relevance": None, "publication-date": "P_PDATE_D asc"}


def digest(value):
    return hashlib.sha256(value).hexdigest()


def set_digest(values):
    return digest(json.dumps(sorted(values), separators=(",", ":")).encode())


def check(condition, reason):
    if not condition:
        raise IncompleteWindow(reason)


class IncompleteWindow(RuntimeError):
    pass


@dataclass(frozen=True)
class Window:
    start: date
    end: date

    @classmethod
    def from_strings(cls, start, end):
        return cls(date.fromisoformat(start), date.fromisoformat(end))

    def __post_init__(self):
        if self.start >= self.end:
            raise ValueError("date window must be non-empty")

    def label(self):
        return f"[{self.start},{self.end})"

    def params(self, source, marker, europe_sort=None):
        last = self.end - ONE_DAY
        if source == "pubmed":
            return {
                "db": "pubmed", "retmode": "json", "retmax": PAGE_SIZE, "retstart": marker,
                "tool": "ResearchRadarM0",
                "term": f"sleep[tiab] AND memory[tiab] AND {self.start:%Y/%m/%d}:{last:%Y/%m/%d}[crdt]",
            }
        params = {
            "query": f"TITLE_ABS:sleep AND TITLE_ABS:memory AND CREATION_DATE:[{self.start} TO {last}]",
            "resultType": "idlist", "format": "json", "pageSize": PAGE_SIZE, "cursorMark": marker,
        }
        if europe_sort:
            params["sort"] = europe_sort
        return params


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def live_request(source, params):
    url = ENDPOINTS[source] + "?" + urlencode(params)
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "ResearchRadarM0/1.0"})
    opener = build_opener(NoRedirects())
    try:
        with opener.open(request, timeout=18) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
            check(len(body) <= MAX_RESPONSE_BYTES, "response body exceeded the trial limit")
            return response.status, response.headers, body
    except HTTPError as error:
        with error:
            return error.code, error.headers, b""


def retry_after(value):
    if not value:
        return 0
    try:
        return max(0, int(value))
    except ValueError:
        try:
            return max(0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return 0


class Client:
    def __init__(self, request, raw_path, sleep=time.sleep, europe_sort=None):
        self.request = request
        self.raw_path = raw_path
        self.raw_path.mkdir(mode=0o700)
        self.sleep = sleep
        self.europe_sort = europe_sort
        self.events = []
        self.last_request = None

    def archive(self, response):
        sha = digest(response)
        body_path = self.raw_path / sha
        # Archive first. A process death can leave an unreferenced object; no committed
        # evidence row may point at a body that was never written or verified.
        if not body_path.exists():
            with tempfile.NamedTemporaryFile(dir=self.raw_path, delete=False) as output:
                output.write(response)
                output.flush()
                os.fsync(output.fileno())
            os.replace(output.name, body_path)
        check(digest(body_path.read_bytes()) == sha, "archived response failed readback")
        return sha

    def get(self, source, window, marker, page):
        params = window.params(source, marker, self.europe_sort)
        for attempt in range(1, 4):
            if self.last_request is not None:
                self.sleep(max(0, 0.55 - (time.monotonic() - self.last_request)))
            self.last_request = time.monotonic()
            event = {
                "source": source, "window": window.label(), "page": page, "attempt": attempt,
                "request_sha256": digest((ENDPOINTS[source] + "?" + urlencode(params)).encode()),
            }
            self.events.append(event)
            try:
                status, headers, body = self.request(source, params)
                event["status"] = status
                if status == 200:
                    sha = self.archive(body)
                    event.update(body_sha256=sha, bytes=len(body))
                    try:
                        return json.loads(body), sha
                    except (UnicodeDecodeError, json.JSONDecodeError) as error:
                        raise IncompleteWindow("malformed JSON response") from error
                check(status in (408, 429, 500, 502, 503, 504), f"non-retryable HTTP {status}")
                wait = retry_after(headers.get("Retry-After"))
            except (TimeoutError, ConnectionError, IncompleteRead, URLError) as error:
                event["status"] = type(getattr(error, "reason", error)).__name__
                wait = 0
            if attempt < 3:
                check(wait <= 60, "provider requested a longer wait; no in-run retry")
                delay = max(wait, 2 ** (attempt - 1))
                event["retry_wait_seconds"] = delay
                self.sleep(delay)
        raise IncompleteWindow("provider retries exhausted")


@dataclass(frozen=True)
class Record:
    source_key: str
    canonical_key: str
    body_sha256: str


def pmid_key(value):
    check(isinstance(value, str) and value.isascii() and value.isdigit() and not value.startswith("0"),
          "invalid PubMed identifier")
    return f"pmid:{value}"


def parse_page(source, payload, marker, sha):
    try:
        if source == "pubmed":
            data = payload["esearchresult"]
            check(not data.get("errorlist") and not data.get("warninglist") and not data.get("ERROR"),
                  "PubMed reported an API error or warning")
            check(int(data["retstart"]) == marker, "PubMed retstart did not match request")
            check(isinstance(data["idlist"], list), "invalid PubMed identifier list")
            records = [Record(value, pmid_key(value), sha) for value in data["idlist"]]
            return int(data["count"]), records, marker + len(records)

        check(payload["request"]["cursorMark"] == marker, "Europe PMC cursor did not match request")
        records = []
        for item in payload["resultList"]["result"]:
            origin, value = item["source"], item["id"]
            check(isinstance(origin, str) and isinstance(value, str) and origin and value
                  and ":" not in origin and ":" not in value, "invalid Europe PMC source identifier")
            source_key = f"{origin}:{value}"
            if origin == "MED":
                check(item.get("pmid", value) == value, "conflicting Europe PMC MED identifiers")
                canonical_key = pmid_key(value)
            else:
                canonical_key = f"europe_pmc:{source_key}"
            records.append(Record(source_key, canonical_key, sha))
        return int(payload["hitCount"]), records, payload.get("nextCursorMark")
    except (KeyError, TypeError, ValueError) as error:
        raise IncompleteWindow("provider response schema mismatch") from error


def validate_page(count, keys, seen, page_size, max_hits, previous_count=None):
    """Validate a page against the count and identifiers already committed."""
    check(0 <= count <= max_hits, "count outside bound; split the window")
    check(previous_count is None or previous_count == count, "provider count drift")
    ids = set(keys)
    check(len(ids) == len(keys) <= page_size and not (seen & ids),
          "duplicate or oversized source page")
    returned = len(seen) + len(ids)
    check(returned <= count, "provider returned more identifiers than reported")
    return returned == count


def fetch(client, source, window):
    marker = 0 if source == "pubmed" else "*"
    markers = set()
    records = {}
    page_hashes = []
    expected = None
    for page in range(1, MAX_HITS + 2):
        markers.add(marker)
        payload, sha = client.get(source, window, marker, page)
        page_hashes.append(sha)
        count, rows, next_marker = parse_page(source, payload, marker, sha)
        check(0 <= count <= MAX_HITS, "count outside bound; split the window")
        if expected is None:
            expected = count
        check(count == expected, "provider count drifted between pages")
        check(len(rows) <= PAGE_SIZE, "provider exceeded requested page size")
        for row in rows:
            check(row.source_key not in records, "duplicate source identifier during pagination")
            records[row.source_key] = row
        check(len(records) <= expected, "provider returned more identifiers than reported")
        if len(records) == expected:
            return records, page_hashes
        check(rows and next_marker is not None and next_marker not in markers, "truncated or stuck pagination")
        marker = next_marker
    raise IncompleteWindow("page budget exhausted")


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS paper (canonical_key TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS observation (
    source TEXT NOT NULL,
    source_key TEXT NOT NULL,
    canonical_key TEXT NOT NULL REFERENCES paper,
    PRIMARY KEY (source, source_key)
);
CREATE TABLE IF NOT EXISTS evidence (
    source TEXT NOT NULL,
    source_key TEXT NOT NULL,
    body_sha256 TEXT NOT NULL,
    PRIMARY KEY (source, source_key, body_sha256),
    FOREIGN KEY (source, source_key) REFERENCES observation
);
CREATE TABLE IF NOT EXISTS completed_window (
    source TEXT NOT NULL,
    query_version TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    id_set_sha256 TEXT NOT NULL,
    PRIMARY KEY (source, query_version, start_date, end_date, id_set_sha256)
);
CREATE TABLE IF NOT EXISTS checkpoint (
    source TEXT NOT NULL,
    query_version TEXT NOT NULL,
    end_date TEXT NOT NULL,
    PRIMARY KEY (source, query_version)
);
"""


def open_db(path):
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    return db


def checkpoint(db, source):
    row = db.execute("SELECT end_date FROM checkpoint WHERE source=? AND query_version=?",
                     (source, QUERY_VERSION)).fetchone()
    return row[0] if row else None


def db_counts(db):
    return {
        "papers": db.execute("SELECT count(*) FROM paper").fetchone()[0],
        "observations": db.execute("SELECT count(*) FROM observation").fetchone()[0],
        "evidence_links": db.execute("SELECT count(*) FROM evidence").fetchone()[0],
        "windows": db.execute("SELECT count(*) FROM completed_window").fetchone()[0],
    }


def ingest(db, client, source, window, fail_before_checkpoint=False):
    previous = checkpoint(db, source)
    check(previous is None or window.start.isoformat() <= previous, "gap before requested window")
    rows, hashes = fetch(client, source, window)
    before = db_counts(db)
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = checkpoint(db, source)
        check(current == previous, "checkpoint changed during fetch; recompute from current window")
        for row in rows.values():
            db.execute("INSERT OR IGNORE INTO paper VALUES (?)", (row.canonical_key,))
            db.execute("INSERT OR IGNORE INTO observation VALUES (?, ?, ?)",
                       (source, row.source_key, row.canonical_key))
            canonical = db.execute("SELECT canonical_key FROM observation WHERE source=? AND source_key=?",
                                   (source, row.source_key)).fetchone()[0]
            check(canonical == row.canonical_key, "canonical identity conflict")
            db.execute("INSERT OR IGNORE INTO evidence VALUES (?, ?, ?)",
                       (source, row.source_key, row.body_sha256))
        db.execute("INSERT OR IGNORE INTO completed_window VALUES (?, ?, ?, ?, ?)",
                   (source, QUERY_VERSION, str(window.start), str(window.end), set_digest(rows)))
        if fail_before_checkpoint:
            raise IncompleteWindow("injected failure inside the write transaction")
        db.execute("""INSERT INTO checkpoint VALUES (?, ?, ?)
                      ON CONFLICT(source, query_version) DO UPDATE
                      SET end_date = max(checkpoint.end_date, excluded.end_date)""",
                   (source, QUERY_VERSION, str(window.end)))
    after = db_counts(db)
    return rows, {
        "window": window.label(), "unique_source_records": len(rows), "id_set_sha256": set_digest(rows),
        "pages": len(hashes), "body_sha256": hashes, "checkpoint_before": previous,
        "checkpoint_after": checkpoint(db, source),
        "delta": {key: after[key] - before[key] for key in after},
    }


def safe_receipt(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write("\n")


def live(db, client, receipt, providers):
    first = Window.from_strings("2025-01-15", "2025-01-18")
    second = Window.from_strings("2025-01-18", "2025-01-21")
    reference = Window(first.start, second.end)
    lookback = Window.from_strings("2025-01-19", "2025-01-23")
    tail = Window(second.end, lookback.end)
    receipt["providers"] = {}
    results = {}
    for source in providers:
        item = {"status": "running", "windows": {}}
        receipt["providers"][source] = item
        windows = item["windows"]
        try:
            left, windows["history_first"] = ingest(db, client, source, first)
            right, windows["history_second"] = ingest(db, client, source, second)
            complete, hashes = fetch(client, source, reference)
            windows["history_reference"] = {
                "window": reference.label(), "unique_source_records": len(complete),
                "id_set_sha256": set_digest(complete), "pages": len(hashes), "body_sha256": hashes,
            }
            check(not (left.keys() & right.keys()) and left.keys() | right.keys() == complete.keys(),
                  "historical partitions disagreed with the independent full window")
            incremental, windows["incremental_lookback"] = ingest(db, client, source, lookback)
            only_tail, hashes = fetch(client, source, tail)
            windows["new_dates_reference"] = {
                "window": tail.label(), "unique_source_records": len(only_tail),
                "id_set_sha256": set_digest(only_tail), "pages": len(hashes), "body_sha256": hashes,
            }
            overlap = complete.keys() & incremental.keys()
            check(bool(overlap) and incremental.keys() - complete.keys() == only_tail.keys(),
                  "incremental overlap/tail did not match independent windows")
            replay, windows["same_window_replay"] = ingest(db, client, source, lookback)
            check(replay.keys() == incremental.keys()
                  and windows["same_window_replay"]["delta"]["papers"] == 0
                  and windows["same_window_replay"]["delta"]["observations"] == 0
                  and checkpoint(db, source) == str(lookback.end), "same-window replay was not idempotent")
            results[source] = {
                row.canonical_key for row in list(complete.values()) + list(incremental.values())
            }
            item.update(status="passed", overlap_records=len(overlap), new_date_records=len(only_tail))
        except IncompleteWindow as error:
            item.update(status="failed", error=str(error), checkpoint_after=checkpoint(db, source))
    if results.keys() == set(SOURCES):
        common = results["pubmed"] & results["europe_pmc"]
        observed = db.execute("""SELECT canonical_key FROM observation
                               GROUP BY canonical_key HAVING count(DISTINCT source) = 2""")
        check(common == {row[0] for row in observed} and bool(common), "cross-source ledger mismatch")
        receipt["cross_source"] = {
            "status": "passed", "shared_canonical_pmids": len(common),
            "shared_id_set_sha256": set_digest(common), "distinct_papers": len(set.union(*results.values())),
            "provenance_observations": sum(map(len, results.values())),
        }
    else:
        receipt["cross_source"] = {"status": "unverified"}
    receipt["counts"] = db_counts(db)
    return len(results) == len(providers)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True, help="opt in to bounded official API reads")
    parser.add_argument("--receipt", required=True, type=Path, help="new file for safe aggregate results")
    parser.add_argument("--raw-parent", type=Path, help="private parent for generated raw-body and SQLite directory")
    parser.add_argument("--provider", choices=SOURCES, action="append", help="default: both providers")
    parser.add_argument("--europe-sort", choices=EUROPE_SORTS, default="publication-date")
    args = parser.parse_args()
    if len(set(args.provider or SOURCES)) != len(args.provider or SOURCES):
        parser.error("duplicate provider")
    if args.receipt.exists():
        parser.error("receipt already exists; provide a new path")
    os.umask(0o077)
    work = Path(tempfile.mkdtemp(prefix="rr-m0-collection-", dir=args.raw_parent))
    print(f"Private response bodies and ledger: {work}", flush=True)
    client = Client(live_request, work / "responses", europe_sort=EUROPE_SORTS[args.europe_sort])
    receipt = {
        "started_utc": datetime.now(UTC).isoformat(), "query_version": QUERY_VERSION,
        "europe_pmc_sort": args.europe_sort, "harness_sha256": digest(Path(__file__).read_bytes()),
        "page_size": PAGE_SIZE, "max_hits_per_window": MAX_HITS,
    }
    db = open_db(work / "state.sqlite3")
    try:
        passed = live(db, client, receipt, tuple(args.provider or SOURCES))
    except IncompleteWindow as error:
        receipt["error"] = str(error)
        passed = False
    finally:
        db.close()
        receipt.update(finished_utc=datetime.now(UTC).isoformat(), requests=client.events,
                       response_count_by_status=dict(Counter(str(event.get("status", "no-status"))
                                                            for event in client.events)))
        safe_receipt(args.receipt, receipt)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
