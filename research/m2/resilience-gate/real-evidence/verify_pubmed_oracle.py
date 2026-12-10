"""Re-derive the M2 PubMed receipts from the frozen protocol without a database.

The M2 gate records ``evidence/first/pubmed.json`` and ``evidence/second/pubmed.json``
from an isolated PostgreSQL run. Those receipts contain an independent identifier
oracle: identifiers are generated from ``identity_origin`` in ``protocol.json``, so the
published set digest can be recomputed offline. This script does that, plus the
internal consistency checks that do not need the database, and prints a verdict per
case. No network and no database connection.
"""

import argparse
import json
from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path


def canonical_json(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()


def digest(value):
    return sha256(value).hexdigest()


def period(case):
    start = date.fromisoformat(case["start"])
    return start, start + timedelta(days=len(case["daily_counts"]))


def oracle(case):
    start, end = period(case)
    ids = sorted(str(case["identity_origin"] + sequence) for sequence in range(case["expected_count"]))
    return str(end), len(ids), digest(canonical_json(ids))


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def verdict(name, case, receipt):
    """Return the checks performed for one fixture case."""
    checks = []
    before, trial, after = receipt["before"], receipt["trial"], receipt["after"]

    if "failure" in case:
        checks.append(("failure reason", trial["outcome"] == "incomplete" and trial["reason"] == case["failure"],
                       f'{trial["outcome"]}/{trial.get("reason")}'))
        checks.append(("no publish, no watermark move", before == after, json.dumps(after, sort_keys=True)))
        if case["failure"] == "truncated_page":
            pages = trial["requests"]
            short = [page for page in pages[1:] if page["returned"] < case["page_size"]]
            checks.append(("short page after a full first page", len(pages) >= 2 and bool(short),
                           f'{len(pages)} pages, returns {[page["returned"] for page in pages]}'))
        if case["failure"] == "count_drift":
            counts = [page["count"] for page in trial["requests"]]
            checks.append(("reported count changed between pages", len(set(counts)) > 1, str(counts)))
        if case["failure"] == "duplicate_across_windows":
            checks.append(("window was split before the duplicate was seen", bool(trial["splits"]),
                           str(trial["splits"])))
        if case["failure"] == "saturated_day":
            checks.append(("split reached a one-day window", bool(trial["splits"]),
                           str(trial["splits"])))
        if case["failure"] == "before_commit":
            checks.append(("rollback kept the parent uncovered", before == after, "unchanged"))
    else:
        end, count, ids_sha = oracle(case)
        checks.append(("published set matches the identifier oracle",
                       after == {"covered_until": end, "generation": 1, "count": count, "ids_sha256": ids_sha},
                       json.dumps(after, sort_keys=True)))
        checks.append(("trial completed", trial["outcome"] == "complete", trial["outcome"]))
        if "expected_leaves" in case:
            checks.append(("date partition matches the oracle",
                           [leaf["window"] for leaf in trial["leaves"]] == case["expected_leaves"],
                           str([leaf["window"] for leaf in trial["leaves"]])))
        if "replay" in receipt:
            checks.append(("replay re-read the same parent window",
                           receipt["replay"]["outcome"] == "complete"
                           and receipt["replay"]["leaves"] == trial["leaves"],
                           f'{receipt["replay"]["outcome"]}, {len(receipt["replay"]["leaves"])} leaves'))

    if "resume" in receipt:
        checks.append(("resume completed after rollback", receipt["resume"]["outcome"] == "complete",
                       receipt["resume"]["outcome"]))
        end, count, ids_sha = oracle(case)
        checks.append(("resumed state matches the identifier oracle",
                       receipt.get("after_resume") == {"covered_until": end, "generation": 1,
                                                       "count": count, "ids_sha256": ids_sha},
                       json.dumps(receipt.get("after_resume"), sort_keys=True)))
    return checks


def audit(name, case, receipt, audit_events):
    events = [event for event in audit_events if event["subject"] == name]
    outcomes = [(event["event"], event["details"].get("reason")) for event in events]
    if case.get("expected_count") and "failure" not in case:
        return [("audit records one completion", outcomes.count(("complete", None)) == 1, str(outcomes))]
    return [("audit records the closed outcome", ("incomplete", case.get("failure")) in outcomes, str(outcomes))]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--protocol", default=str(Path(__file__).resolve().parents[1] / "protocol.json"))
    parser.add_argument("--evidence", default=str(Path(__file__).resolve().parents[1] / "evidence"))
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    protocol = json.loads(Path(args.protocol).read_bytes())
    cases = protocol["pubmed"]["cases"]
    evidence = Path(args.evidence)
    receipts = {name: json.loads((evidence / name / "pubmed.json").read_bytes())
                for name in ("first", "second")}
    identical = (evidence / "first" / "pubmed.json").read_bytes() == (evidence / "second" / "pubmed.json").read_bytes()

    report = {"runs": sorted(receipts), "receipts_byte_identical": identical, "cases": {}, "failed": []}
    for run, receipt in receipts.items():
        check(receipt["live_api_requests"] == 0, f"{run}: receipt claims live API requests")
        check(set(receipt["cases"]) == set(cases), f"{run}: case set differs from the protocol")
        run_report = {}
        for name in sorted(cases):
            checks = verdict(name, cases[name], receipt["cases"][name])
            checks += audit(name, cases[name], receipt["cases"][name], receipt["audit"])
            run_report[name] = [{"check": label, "passed": passed, "observed": observed}
                                for label, passed, observed in checks]
            report["failed"] += [f"{run}/{name}: {label}" for label, passed, _ in checks if not passed]
        report["cases"][run] = run_report

    report["checks"] = sum(len(checks) for run in report["cases"].values() for checks in run.values())
    report["verdict"] = "failed" if report["failed"] else "passed"
    text = json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True)
    if args.out:
        Path(args.out).write_text(text + "\n")
    print(text)
    raise SystemExit(1 if report["failed"] else 0)


if __name__ == "__main__":
    main()
