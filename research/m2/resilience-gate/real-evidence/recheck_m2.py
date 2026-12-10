"""Re-check the two remaining M2 items on the final tree, without a provider call.

Scheduler: re-read each round's verdict, require the frozen commit, empty failure
list, passed checks and observed times inside the frozen limits, and verify the
compressed trace against its recorded digest.

PubMed: re-compare the product run with the fixed reference list and recompute
both identifier digests from the stored lists.

Writes a JSON receipt and exits non-zero if anything does not hold.
"""

import gzip
import json
import sys
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EVIDENCE = ROOT / "evidence"
FROZEN = "8dd01eab028577fe7fb6baa738995a2e6ee71b73d3df5335a421ed7a404f5e83"
ROUNDS = {"two-1": ("first_dispatch", 5), "two-2": ("first_dispatch", 5),
          "seven-1": ("first_dispatch", 5), "seven-2": ("first_dispatch", 5)}


def digest(values):
    return sha256(json.dumps(sorted(values), ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def scheduler():
    report = {}
    for name in ROUNDS:
        directory = EVIDENCE / "retest-native" / name
        verdict = json.loads((directory / "verdict.json").read_text())
        entries = {}
        for key, measurement in verdict["measurements"].items():
            entries[key] = {"observed": measurement["observed_upper_s"], "limit": measurement["limit_s"],
                            "status": measurement["status"]}
        stored = (directory / "trace.sha256").read_text().split()[0]
        actual = sha256(gzip.decompress((directory / "trace.jsonl.gz").read_bytes())).hexdigest()
        ok = (verdict["correctness"] == "passed" and verdict["cleanup"]["cleaned"] is True
              and verdict["frozen_commit"] == FROZEN and not verdict["failures"]
              and all(item["status"] == "passed" for item in entries.values())
              and stored == actual)
        report[name] = {"ok": ok, "measurements": entries, "trace_sha256": actual}
    return report


def pubmed():
    reference = EVIDENCE / "pubmed-same-point-2026-12-10-done"
    product = EVIDENCE / "pubmed-product-2026-12-10"
    result = {}
    for side, directory in (("reference", reference), ("product", product)):
        ids = (directory / "pmids.txt").read_text().split()
        summary = json.loads((directory / "summary.json").read_text())
        result[side] = {"ids": len(ids), "unique": len(set(ids)), "duplicates": len(ids) - len(set(ids)),
                        "sha256": digest(set(ids)), "declared_sha256": summary["ids_sha256"],
                        "requests": summary["requests"]}
    r = set((reference / "pmids.txt").read_text().split())
    u = set((product / "pmids.txt").read_text().split())
    result["missed"] = len(r - u)
    result["extra"] = len(u - r)
    result["equal"] = not (r - u) and not (u - r)
    result["ok"] = (result["equal"] and result["reference"]["duplicates"] == 0
                    and result["product"]["duplicates"] == 0
                    and result["reference"]["sha256"] == result["reference"]["declared_sha256"]
                    and result["product"]["sha256"] == result["product"]["declared_sha256"])
    return result


def main():
    receipt = {"scheduler": scheduler(), "pubmed": pubmed()}
    receipt["ok"] = all(item["ok"] for item in receipt["scheduler"].values()) and receipt["pubmed"]["ok"]
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "evidence" / "final-recheck.json"
    out.write_text(json.dumps(receipt, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    print(json.dumps(receipt, ensure_ascii=False, indent=1, sort_keys=True))
    raise SystemExit(0 if receipt["ok"] else 1)


if __name__ == "__main__":
    main()
