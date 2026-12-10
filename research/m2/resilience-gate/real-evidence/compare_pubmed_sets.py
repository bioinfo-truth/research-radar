"""Compare two PubMed identifier sets and classify the differences.

Inputs are run directories produced by ``pubmed_same_point_probe.py``: each holds
``pmids.txt`` and ``summary.json``. The script reports set sizes, duplicates on
both sides, missed and extra identifiers, per-leaf count movement, and a
classification of the reasons. It never calls a provider.
"""

import argparse
import json
from datetime import date
from hashlib import sha256
from pathlib import Path


def digest(values):
    payload = json.dumps(sorted(values), ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    return sha256(payload).hexdigest()


def load(directory):
    path = Path(directory)
    ids = [line.strip() for line in (path / "pmids.txt").read_text().splitlines() if line.strip()]
    summary = json.loads((path / "summary.json").read_text())
    return {"ids": ids, "unique": set(ids), "summary": summary, "dir": str(path)}


def leaves(summary):
    return {(date.fromisoformat(item["window"][0]), date.fromisoformat(item["window"][1])): item["count"]
            for item in summary["leaves"]}


def classify(missed, extra, reference, candidate):
    """Name a cause, or say it is undetermined, from counts and leaf movement."""
    ref_total = len(reference["unique"])
    cand_total = len(candidate["unique"])
    ref_leaves, cand_leaves = leaves(reference["summary"]), leaves(candidate["summary"])
    movement = {f"{start}|{end}": cand_leaves.get((start, end), 0) - ref_leaves.get((start, end), 0)
                for (start, end) in ref_leaves}
    moved = {key: value for key, value in movement.items() if value}
    newest = max(ref_leaves, key=lambda window: window[0]) if ref_leaves else None
    if not missed and not extra:
        reason = "identical"
    elif not missed and extra and cand_total > ref_total:
        window = f"{newest[0]}|{newest[1]}" if newest else ""
        reason = "index_growth" if moved and window in moved and moved[window] > 0 else "undetermined"
    elif missed and not extra and cand_total < ref_total:
        reason = "index_shrink"
    elif missed and extra and cand_total == ref_total:
        reason = "index_replacement"
    else:
        reason = "undetermined"
    return reason, movement


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference", required=True, help="run directory treated as R")
    parser.add_argument("--candidate", required=True, help="run directory treated as U")
    parser.add_argument("--out", default="")
    parser.add_argument("--sample", type=int, default=50)
    args = parser.parse_args()

    reference, candidate = load(args.reference), load(args.candidate)
    missed = reference["unique"] - candidate["unique"]
    extra = candidate["unique"] - reference["unique"]
    reason, movement = classify(missed, extra, reference, candidate)
    report = {
        "reference": {"dir": reference["dir"], "lines": len(reference["ids"]), "unique": len(reference["unique"]),
                      "duplicates": len(reference["ids"]) - len(reference["unique"]),
                      "sha256": digest(reference["unique"]),
                      "started_utc": reference["summary"].get("started_utc"),
                      "finished_utc": reference["summary"].get("finished_utc")},
        "candidate": {"dir": candidate["dir"], "lines": len(candidate["ids"]), "unique": len(candidate["unique"]),
                      "duplicates": len(candidate["ids"]) - len(candidate["unique"]),
                      "sha256": digest(candidate["unique"]),
                      "started_utc": candidate["summary"].get("started_utc"),
                      "finished_utc": candidate["summary"].get("finished_utc")},
        "missed": {"count": len(missed), "sample": sorted(missed)[:args.sample]},
        "extra": {"count": len(extra), "sample": sorted(extra)[:args.sample]},
        "leaf_movement": movement,
        "reason": reason,
        "equal": not missed and not extra,
    }
    text = json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True)
    if args.out:
        Path(args.out).write_text(text + "\n")
    print(text)
    raise SystemExit(0 if report["equal"] else 1)


if __name__ == "__main__":
    main()
