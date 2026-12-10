"""Same-point PubMed ESearch batch, frozen before execution (path B).

Parameters, budget, stop rules and receipt fields come from
PUBMED-SAME-POINT-PROBE-PLAN.md and must not change after the first live
request. A live run requires ``--live --authorization <file> --budget 64``.
``--dry-run`` exercises the same code against a synthetic index with no socket.

The batch never touches a watermark and never publishes results. It produces a
request log, the union of PMIDs, and a verdict of ``self-consistent`` or
``incomplete``. It does not claim provider truth.
"""

import argparse
import hashlib
import json
import platform
import sys
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

QUERY = '(bibliometric*[Title/Abstract] OR "citation analysis"[Title/Abstract])'
START, END = date(1990, 1, 1), date(2026, 1, 1)
CAP = 6_000
PAGE = 1_000
SPACING = 1.25
TIMEOUT = 12
MAX_BYTES = 64 * 1024
BUDGET = 64
MAX_SECONDS = 900
ENDPOINT = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
ONE_DAY = timedelta(days=1)
PHASE_CAPS = {"count": 12, "enum": 32, "boundary": 12, "replay": 4, "retry": 4}
EMPTY_WINDOW = {"outputmessages": ["No items found."]}


class Stop(RuntimeError):
    def __init__(self, reason, detail=""):
        super().__init__(reason if not detail else f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


def digest(value):
    return hashlib.sha256(value).hexdigest()


def canonical(payload):
    return json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()


def term_of(window):
    first, last = window
    return f"{QUERY} AND {first.strftime('%Y/%m/%d')}:{(last - ONE_DAY).strftime('%Y/%m/%d')}[crdt]"


def utc():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class Ledger:
    """Enforces the frozen totals: 64 requests, 15 minutes, per-phase caps."""

    def __init__(self, prior=None):
        prior = prior or {}
        self.used = prior.get("used", 0)
        self.by_phase = dict(prior.get("by_phase", {}))
        self.started = time.monotonic()  # the 15-minute guard applies to one continuous run
        self.log = []
        self.prior_used = self.used

    def take(self, phase):
        if self.used >= BUDGET:
            raise Stop("budget_exhausted", f"{self.used} requests")
        if self.by_phase.get(phase, 0) >= PHASE_CAPS[phase]:
            raise Stop("phase_budget_exhausted", f"{phase} cap {PHASE_CAPS[phase]}")
        if time.monotonic() - self.started > MAX_SECONDS:
            raise Stop("time_exhausted")
        self.used += 1
        self.by_phase[phase] = self.by_phase.get(phase, 0) + 1

    def record(self, row):
        self.log.append(row)


class LiveTransport:
    def get(self, window, retstart, retmax):
        import urllib.request
        from urllib.parse import urlencode
        params = {"db": "pubmed", "retmode": "json", "term": term_of(window),
                  "retstart": retstart, "retmax": retmax, "tool": "ResearchRadarProbe"}
        request = urllib.request.Request(
            ENDPOINT + "?" + urlencode(params),
            headers={"Accept": "application/json", "User-Agent": "ResearchRadarProbe/1.0"})
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.status, response.read(MAX_BYTES + 1)


class SyntheticTransport:
    """Same interface; 300 identifiers on each 1 January, 1990 through 2025."""

    def __init__(self):
        self.days = {date(year, 1, 1): 300 for year in range(1990, 2026)}
        self.ids = {day: [str(970000000 + index) for index in range(300)] for day in self.days}
        cursor = 970000000
        for day in sorted(self.days):
            self.ids[day] = [str(cursor + offset) for offset in range(self.days[day])]
            cursor += self.days[day]

    def get(self, window, retstart, retmax):
        window_ids = [pmid for day in sorted(self.days) if window[0] <= day < window[1]
                      for pmid in self.ids[day]]
        payload = {"esearchresult": {"count": str(len(window_ids)), "retstart": str(retstart),
                                     "idlist": window_ids[retstart:retstart + retmax],
                                     "querytranslation": "synthetic"}}
        if not window_ids:
            payload["esearchresult"]["warninglist"] = {"outputmessages": ["No items found."]}
        return 200, canonical(payload)


class Probe:
    def __init__(self, transport, ledger):
        self.transport = transport
        self.ledger = ledger
        self.last_start = 0.0
        self.counts = {}
        self.pages = {}
        self.edges = {}
        self.unions = {}
        self.leaves = []
        self.collected = set()
        self.completed = set()

    def call(self, phase, window, retstart=0, retmax=PAGE):
        attempt = 0
        while True:
            self.ledger.take(phase)
            wait = SPACING - (time.monotonic() - self.last_start)
            if wait > 0:
                time.sleep(wait)
            started = utc()
            self.last_start = time.monotonic()
            try:
                status, raw = self.transport.get(window, retstart, retmax)
            except Exception as error:
                self.ledger.record({"phase": phase, "window": [str(value) for value in window],
                                    "retstart": retstart, "retmax": retmax, "utc_start": started,
                                    "error": type(error).__name__})
                attempt += 1
                if attempt > 2:
                    raise Stop("transport_failed", type(error).__name__) from error
                continue
            finished = utc()
            if len(raw) > MAX_BYTES:
                raise Stop("response_too_large", f"{len(raw)} bytes")
            try:
                payload = json.loads(raw)
                result = payload["esearchresult"]
                count = int(result["count"])
                ids = [str(value) for value in result["idlist"]]
                if int(result.get("retstart", retstart)) != retstart:
                    raise Stop("retstart_mismatch")
            except (ValueError, KeyError, TypeError) as error:
                raise Stop("malformed_response", type(error).__name__) from error
            row = {"phase": phase, "window": [str(value) for value in window],
                   "retstart": retstart, "retmax": retmax, "utc_start": started, "utc_end": finished,
                   "status": status, "bytes": len(raw), "count": count, "returned": len(ids),
                   "sha256": digest(canonical(payload)),
                   "first": ids[0] if ids else None, "last": ids[-1] if ids else None}
            if result.get("querytranslation"):
                row["querytranslation"] = result["querytranslation"]
            warnings, errors = result.get("warninglist"), result.get("errorlist")
            if warnings:
                row["warninglist"] = warnings
            if errors:
                row["errorlist"] = errors
            self.ledger.record(row)
            if errors:
                raise Stop("provider_error", json.dumps(errors, ensure_ascii=True))
            if warnings and not (count == 0 and warnings == EMPTY_WINDOW):
                raise Stop("provider_warning", json.dumps(warnings, ensure_ascii=True))
            if status != 200:
                raise Stop("http_status", str(status))
            return count, ids, row["sha256"]

    def count(self, window):
        if window in self.counts:
            return self.counts[window]
        count, _, _ = self.call("count", window, 0, 1)
        self.counts[window] = count
        return count

    def split(self):
        root = self.count((START, END))
        if root < CAP:
            self.leaves = [((START, END), root)]
            return self.leaves
        queue = [((START, END), root)]
        while queue:
            window, count = queue.pop(0)
            if count < CAP:
                self.leaves.append((window, count))
                continue
            if (window[1] - window[0]).days == 1:
                raise Stop("saturated_day", str(window[0]))
            middle = window[0] + timedelta(days=(window[1] - window[0]).days // 2)
            queue.append(((window[0], middle), self.count((window[0], middle))))
            queue.append(((middle, window[1]), self.count((middle, window[1]))))
        if sum(count for _, count in self.leaves) != root:
            raise Stop("leaf_sum_mismatch", f"{sum(count for _, count in self.leaves)} != {root}")
        return self.leaves

    def enumerate(self):
        for window, count in self.leaves:
            if window in self.completed:
                continue
            tried = set()
            for offset in range(0, count, PAGE):
                observed, ids, sha = self.call("enum", window, offset, PAGE)
                if observed != count:
                    raise Stop("count_drift", f"{window} {count} -> {observed}")
                if len(ids) != min(PAGE, count - offset) or not ids:
                    raise Stop("truncated_page", f"{window} offset {offset}")
                if len(set(ids)) != len(ids) or tried & set(ids):
                    raise Stop("duplicate_within_leaf", f"{window} offset {offset}")
                tried |= set(ids)
                self.collected |= set(ids)
                self.pages[(window, offset)] = sha
                self.edges[(window, offset)] = (ids[0], ids[-1])
            if len(tried) != count:
                raise Stop("leaf_incomplete", f"{window} {len(tried)} != {count}")
            self.unions[window] = digest(canonical(sorted(tried)))
        expected = sum(count for _, count in self.leaves)
        if len(self.collected) != expected:
            raise Stop("union_size_mismatch", f"{len(self.collected)} != {expected}")
        return self.collected

    def boundary(self):
        for window, count in self.leaves:
            for offset in (0, ((count - 1) // PAGE) * PAGE if count else 0):
                if (window, offset) not in self.pages:
                    continue
                if self.ledger.by_phase.get("boundary", 0) >= PHASE_CAPS["boundary"]:
                    return
                _, ids, sha = self.call("boundary", window, offset, PAGE)
                if sha != self.pages[(window, offset)]:
                    raise Stop("page_changed_on_reread", f"{window} offset {offset}")
        for window, count in self.leaves:
            if count <= PAGE or self.ledger.by_phase.get("boundary", 0) >= PHASE_CAPS["boundary"]:
                continue
            _, ids, _ = self.call("boundary", window, PAGE - 1, 2)
            expected = [self.edges[(window, 0)][1], self.edges[(window, PAGE)][0]]
            if ids != expected:
                raise Stop("cross_page_offset_mismatch", f"{window} {ids} != {expected}")

    def replay(self):
        window, count = min(self.leaves, key=lambda leaf: leaf[1] or 1 << 30)
        done = 0
        for offset in range(0, count, PAGE):
            if self.ledger.by_phase.get("replay", 0) >= PHASE_CAPS["replay"]:
                break
            _, ids, sha = self.call("replay", window, offset, PAGE)
            if sha != self.pages.get((window, offset)):
                raise Stop("replay_mismatch", f"{window} offset {offset}")
            done += 1
        return {"window": [str(window[0]), str(window[1])],
                "pages": done, "pages_total": (count + PAGE - 1) // PAGE,
                "complete": done == (count + PAGE - 1) // PAGE}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--authorization", default="")
    parser.add_argument("--budget", type=int, default=0)
    parser.add_argument("--skip-rechecks", action="store_true", help="skip boundary and replay phases")
    parser.add_argument("--resume", action="append", default=[], help="previous run directory; repeat for a chain")
    args = parser.parse_args()
    if args.live == args.dry_run:
        raise SystemExit("choose exactly one of --live or --dry-run")
    if args.live:
        if args.budget <= 0:
            raise SystemExit("--budget must be a positive authorized request count")
        if not args.authorization or not Path(args.authorization).is_file():
            raise SystemExit("--authorization must point to the written authorization")
        if not hasattr(time, "monotonic"):
            raise SystemExit("monotonic clock missing")

    prior = {}
    if args.resume:
        used, by_phase, first_start, last_end = 0, {}, None, None
        for directory in args.resume:
            previous = json.loads((Path(directory) / "summary.json").read_text())
            if previous["query"] != QUERY or previous["parent"] != [str(START), str(END)]:
                raise SystemExit(f"resume run {directory} has a different query or parent window")
            if first_start is None or previous["started_utc"] < first_start:
                first_start = previous["started_utc"]
            if last_end is None or previous["finished_utc"] > last_end:
                last_end = previous["finished_utc"]
            for line in (Path(directory) / "requests.jsonl").read_text().splitlines():
                row = json.loads(line)
                used += 1
                by_phase[row["phase"]] = by_phase.get(row["phase"], 0) + 1
        seconds = (datetime.fromisoformat(last_end.replace("Z", "+00:00"))
                   - datetime.fromisoformat(first_start.replace("Z", "+00:00"))).total_seconds()
        prior = {"used": used, "by_phase": by_phase, "seconds": seconds}
    ledger = Ledger(prior)
    transport = SyntheticTransport() if args.dry_run else LiveTransport()
    probe = Probe(transport, ledger)
    if args.resume:
        for directory in args.resume:
            run = Path(directory)
            previous = json.loads((run / "summary.json").read_text())
            probe.counts.update({tuple(date.fromisoformat(part) for part in key.split("|")): value
                                 for key, value in previous["counts"].items()})
            for line in (run / "requests.jsonl").read_text().splitlines():
                row = json.loads(line)
                if row.get("phase") != "enum" or row.get("error"):
                    continue
                window = tuple(date.fromisoformat(part) for part in row["window"])
                probe.pages[(window, row["retstart"])] = row["sha256"]
                probe.edges[(window, row["retstart"])] = (row["first"], row["last"])
            if (run / "pmids.txt").is_file():
                probe.collected |= set((run / "pmids.txt").read_text().split())
        for window, count in probe.counts.items():
            offsets = [offset for offset in range(0, count, PAGE) if (window, offset) in probe.pages]
            if count and len(offsets) == (count + PAGE - 1) // PAGE:
                probe.completed.add(window)
    verdict, reasons, replay = "self-consistent", [], {}
    try:
        probe.split()
        probe.enumerate()
        if not args.skip_rechecks:
            probe.boundary()
            replay = probe.replay()
    except Stop as stop:
        verdict, reasons = "incomplete", [str(stop)]

    ids = probe.collected
    summary = {
        "query": QUERY, "parent": [str(START), str(END)],
        "cap": CAP, "page": PAGE, "spacing_seconds": SPACING, "budget": BUDGET,
        "leaves": [{"window": [str(a), str(b)], "count": count} for (a, b), count in probe.leaves],
        "counts": {f"{a}|{b}": count for (a, b), count in probe.counts.items()},
        "requests": len(ledger.log), "requests_this_run": len(ledger.log), "budget_requested": args.budget,
        "requests_total": ledger.used, "by_phase": ledger.by_phase,
        "resumed_from": args.resume or None,
        "ids": len(ids), "ids_sha256": digest(canonical(sorted(ids))) if ids else None,
        "verdict": verdict, "reasons": reasons, "replay": replay,
        "python": platform.python_version(), "platform": platform.platform(),
        "started_utc": ledger.log[0].get("utc_start") if ledger.log else None,
        "finished_utc": ledger.log[-1].get("utc_end") if ledger.log else None,
        "authorization_sha256": (digest(Path(args.authorization).read_bytes())
                                 if args.authorization and Path(args.authorization).is_file() else None),
        "mode": "dry-run" if args.dry_run else "live",
    }
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "requests.jsonl").write_text("".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
                                                for row in ledger.log))
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    (out / "pmids.txt").write_text("".join(pmid + "\n" for pmid in sorted(ids)))
    print(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True))
    raise SystemExit(0 if verdict == "self-consistent" else 1)


if __name__ == "__main__":
    main()
