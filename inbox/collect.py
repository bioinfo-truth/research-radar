"""Collect every PMID in a date window, with splitting and paging.

This is the product entry used to check a real window end to end:

    python -m inbox.collect --query '...' --start 1990-01-01 --end 2026-01-01 \
        --out /tmp/u --spacing 1.25

It writes pmids.txt, trace.jsonl and summary.json. It does not touch the inbox
database, any watermark, or a notification path.
"""

import argparse
import json
import platform
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path

from .pubmed import LEAF_LIMIT, PAGE_SIZE, PubMed


def digest(values):
    return sha256(json.dumps(sorted(values), ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def collect(query, start, end, kind, spacing, client=None):
    client = client or PubMed()
    client.min_interval = spacing
    started = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    pmids, trace = client.collect_ids(query, start, end, kind)
    finished = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    windows = {}
    for row in trace:
        windows.setdefault(tuple(row["window"]), row["count"])
    leaves = [{"window": list(window), "count": count}
              for window, count in windows.items() if count <= LEAF_LIMIT]
    return {
        "query": query, "start": str(start), "end": str(end), "kind": kind,
        "page_size": PAGE_SIZE, "leaf_limit": LEAF_LIMIT, "spacing_seconds": spacing,
        "requests": len(trace),
        "pages": sum(1 for row in trace if row["count"] <= LEAF_LIMIT),
        "splits": sum(1 for row in trace if row["count"] > LEAF_LIMIT),
        "ids": len(pmids), "ids_sha256": digest(pmids),
        "leaves": leaves, "started_utc": started, "finished_utc": finished,
        "python": platform.python_version(), "platform": platform.platform(),
    }, pmids, trace


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--query", required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--kind", choices=("backfill", "incremental"), default="backfill")
    parser.add_argument("--out", required=True)
    parser.add_argument("--spacing", type=float, default=0.55)
    args = parser.parse_args()
    summary, pmids, trace = collect(args.query, date.fromisoformat(args.start),
                                    date.fromisoformat(args.end), args.kind, args.spacing)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "pmids.txt").write_text("".join(pmid + "\n" for pmid in pmids))
    (out / "trace.jsonl").write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in trace))
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    print(json.dumps(summary, ensure_ascii=False, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
