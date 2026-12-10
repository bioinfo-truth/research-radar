import hashlib
import json
import sys
from pathlib import Path


SEMANTIC = (
    "first-window", "interrupted", "outage", "recovery", "restart-3", "restart-4", "scheduler-process",
    "pubmed", "notification-first", "notification-final", "notification-process", "guards", "cleanup",
)


def load(directory, name):
    return json.loads((directory / f"{name}.json").read_text())


def main(before, after):
    left = {name: load(before, name) for name in SEMANTIC}
    right = {name: load(after, name) for name in SEMANTIC}
    differences = [name for name in SEMANTIC if left[name] != right[name]]
    isolation = [load(path, "isolation") for path in (before, after)]
    valid = all(r["internal_network"] and r["published_host_ports"] == 0 and r["readiness_workflow_completed"] for r in isolation)
    clean = all(r["cleanup"] == {"cleaned": True, "leftovers": False, "verification_exit": 0} for r in (left, right))
    hashes = {name: hashlib.sha256(json.dumps(left[name], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
              for name in SEMANTIC if name not in differences}
    result = {"semantic_differences": differences, "matching_sha256": hashes,
              "isolation": isolation, "both_clean": clean, "passed": not differences and valid and clean}
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: compare.py FIRST_RECEIPT_DIRECTORY SECOND_RECEIPT_DIRECTORY")
    raise SystemExit(main(Path(sys.argv[1]), Path(sys.argv[2])))
