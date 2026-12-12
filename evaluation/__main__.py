"""Compare two offline collection and screening snapshots."""

import argparse
import json
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from inbox.store import normalize_doi
from inbox.triage import TIERS
from inbox.web import effective_tier


def utc(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() != timedelta(0):
        raise ValueError("UTC timestamp required")
    return stamp


def normalize(raw):
    kind, value = raw.strip().lower().split(":", 1)
    if kind == "doi":
        value = normalize_doi(value)
    if kind == "pmid":
        value = str(int(value))
    if not value:
        raise ValueError("invalid identifier")
    return f"{kind}:{value}"


def cohort(freeze):
    start, end = map(utc, freeze["window"])
    if start >= end:
        raise ValueError("empty window")
    seen = set()
    for sample in freeze["samples"]:
        keys = {"id:" + sample["id"], *map(normalize, sample["raw"])}
        if seen & keys or len(keys) < 2:
            raise ValueError("duplicate or unidentified holdout")
        seen.update(keys)
    for group in ("seed", "regression", "tuning"):
        for item in freeze["excluded"][group]:
            if seen.intersection({"id:" + item["id"], *map(normalize, item["raw"])}):
                raise ValueError(f"holdout overlap with {group}")
    return [s for s in freeze["samples"] if start <= utc(s["at"]) < end]


def trace(sample, receipt):
    """A positive path suffices. Negative evidence needs a complete list."""
    if receipt is None:
        return {"stage": "search", "status": "unknown"}
    raw = set(map(normalize, sample["raw"]))
    hits = {normalize("pmid:" + p) for p in receipt.get("pmids") or []}
    hits.update(map(normalize, receipt.get("other_hits") or []))
    matched = raw & hits
    row = {"stage": "search", "status": "unknown"}
    if matched:
        row.update(hits=sorted(matched), stage="fetch")
    elif all(receipt.get(k) is not None for k in ("pmids", "other_hits")):
        row.update(hits=[], status="miss")
        return row
    if receipt.get("fetched") is None:
        return row
    # Missing search lists must never hide a fetched alias or its conflicts.
    fetched = raw.intersection(map(normalize, receipt["fetched"]))
    row["fetched"] = sorted(fetched)
    if not fetched:
        if matched:
            row["status"] = "not_fetched"
        return row
    if matched & fetched:
        row["stage"] = "merge"
    if receipt.get("identifier") is None:
        return row
    mapping = {normalize(k): v for k, v in receipt["identifier"].items()}
    row["mapping"] = {key: mapping.get(key) for key in sorted(fetched)}
    works = set(row["mapping"].values())
    if None in works or len(works) != 1:
        row.update(stage="merge", status="merge_error")
        return row
    if not (matched & fetched):
        return row
    work = works.pop()
    row.update(work=work, stage="topic")
    if receipt.get("topic_work") is None:
        return row
    if work not in receipt["topic_work"]:
        row.update(linked=False, status="unlinked")
        return row
    row.update(linked=True, stage="screen")
    papers = [p for p in receipt.get("papers") or [] if p["id"] == work]
    if len(papers) > 1:
        raise ValueError("duplicate paper")
    if not papers:
        return row
    paper = papers[0]
    decision = paper.get("decision")
    if decision not in (None, "include", "exclude"):
        raise ValueError("invalid review")
    row["decision"] = decision
    triage = paper.get("triage") or {}
    revisions = triage.get("revisions")
    if revisions is None or not (revisions or triage.get("auto")):
        row["error"] = triage.get("error")
        return row
    tier = effective_tier(paper)
    if tier not in TIERS:
        raise ValueError("invalid tier")
    row.update(tier=tier, error=triage.get("error"), revisions=triage["revisions"],
               auto=triage.get("auto"), status="not_recommended" if tier == "review" else "recommended")
    if tier == "review" and sample.get("abstract", "") is None and not triage["revisions"]:
        row["status"] = "insufficient"
    return row


def ratio(n, d):
    return {"n": n, "d": d, "value": n / d if d else None}


def metrics(rows):
    relevant = [r for r in rows if r["label"] == "include"]
    linked = [r for r in rows if r.get("linked")]
    reviewed = [r for r in linked if r.get("decision")]
    unknown_reviews = sum("decision" not in r for r in linked)
    included = [r for r in reviewed if r["decision"] == "include"]
    tiers = {}
    for tier in TIERS:
        group = [r for r in linked if r.get("tier") == tier]
        done = [r for r in group if r.get("decision")]
        tiers[tier] = dict(ratio(sum(r["decision"] == "include" for r in done), len(done)),
                           pending=len(group) - len(done))
    return {
        "discovery": ratio(sum(bool(r.get("linked")) for r in relevant), len(relevant)),
        "unknown_discovery": sum(r["status"] == "unknown" and not r.get("linked") for r in relevant),
        "tiers": tiers, "unknown_tier": sum("tier" not in r for r in linked),
        "pending": len(linked) - len(reviewed) - unknown_reviews,
        "unknown_reviews": unknown_reviews,
        "reviews_per_include": ratio(len(reviewed), len(included)),
    }


def first_change(a, b):
    for stage, key in (("search", "hits"), ("fetch", "fetched"), ("merge", "mapping"),
                       ("topic", "linked"), ("screen", "tier"), ("review", "decision")):
        if (key in a) != (key in b) or a.get(key) != b.get(key):
            return stage
        if a["stage"] == stage or b["stage"] == stage:
            if (a["stage"], a["status"]) != (b["stage"], b["status"]):
                return stage
    return None


def evaluate(freeze, runs, topics):
    samples = cohort(freeze)
    before, after = freeze["versions"]
    if {before, after} & {"raw", "id", "history", "label", "first_change"}:
        raise ValueError("reserved version name")
    if before == after or set(runs) != {before, after}:
        raise ValueError("version mismatch")
    if not topics or not topics <= {t for s in samples for t in s["topics"]}:
        raise ValueError("invalid topic scope")
    report = {"window": freeze["window"], "versions": freeze["versions"],
              "source": freeze["source"], "basis": freeze["basis"], "topics": {}}
    for topic in sorted(topics):
        pairs = []
        for sample in samples:
            if topic not in sample["topics"]:
                continue
            pair = {"id": sample["id"], "raw": sample["raw"], "label": sample["topics"][topic],
                    "history": topic in sample.get("history", [])}
            for version in (before, after):
                pair[version] = trace(sample, runs[version].get(topic))
            pairs.append(pair)
        stats = {}
        for version in (before, after):
            # Distinct frozen works collapsed into one must not share a decision.
            owners = {}
            for pair in pairs:
                row = pair[version]
                for work in set(row.get("mapping", {}).values()) - {None}:
                    owners.setdefault(work, []).append(row)
            for group in owners.values():
                if len(group) > 1:
                    for row in group:
                        for key in list(row):
                            if key not in ("hits", "fetched", "mapping", "work"):
                                del row[key]
                        row.update(stage="merge", status="merge_error")
            stats[version] = metrics([dict(p[version], label=p["label"]) for p in pairs if not p["history"]])
        for pair in pairs:
            pair["first_change"] = first_change(pair[before], pair[after])
        delta = None
        if not any(m["unknown_reviews"] for m in stats.values()) and not any(
            p[v]["status"] == "unknown" and not p[v].get("linked")
            for p in pairs if not p["history"] for v in (before, after)
        ):
            delta = stats[after]["reviews_per_include"]["n"] - stats[before]["reviews_per_include"]["n"]
        report["topics"][topic] = dict(rows=pairs, metrics=stats, extra_reviews=delta)
    return report


def display(r):
    value = "不可计算" if r["value"] is None else f"{r['value']:.2f}"
    return f"{r['n']}/{r['d']} ({value})"


def markdown(report):
    start, end = report["window"]
    a, b = report["versions"]
    yield f"# 离线对照 [{start}, {end})"
    yield f"{report['source']} · {report['basis']} · 真实质量待测"
    for topic, data in report["topics"].items():
        delta = data["extra_reviews"]
        change = "未知" if delta is None else f"{delta:+d}"
        yield f"\n## {topic} · 复核变化 {change}"
        for version in (a, b):
            m = data["metrics"][version]
            yield (f"\n- {version} 发现 {display(m['discovery'])}，发现未知 {m['unknown_discovery']}，"
                   f"每收录复核 {display(m['reviews_per_include'])}，未复核 {m['pending']}，"
                   f"复核未知 {m['unknown_reviews']}，分层未知 {m['unknown_tier']}")
            for tier, score in m["tiers"].items():
                yield f"  - {TIERS[tier]} {display(score)}，未复核 {score['pending']}"
        yield f"\n|样本|标注|{a}|{b}|首个变化|"
        yield "|---|---|---|---|---|"
        for pair in data["rows"]:
            cells = []
            for version in (a, b):
                row = pair[version]
                decision = ""
                if row.get("linked"):
                    decision = row.get("decision", "复核未知") or "未复核"
                cells.append(f"{row['stage']}/{row['status']} {row.get('tier', '')} {decision}")
            history = " (历史)" if pair["history"] else ""
            yield f"|{pair['id']}{history}|{pair['label']}|{cells[0]}|{cells[1]}|{pair['first_change'] or '—'}|"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path(__file__).parent)
    parser.add_argument("--topic", action="append", required=True)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    inputs = {name: (args.directory / name).read_bytes() for name in ("freeze.json", "runs.json")}
    hashes = {name: sha256(content).hexdigest() for name, content in inputs.items()}
    if hashes != json.loads((args.directory / "hashes.json").read_bytes()):
        parser.error("input digest mismatch")
    report = evaluate(json.loads(inputs["freeze.json"]), json.loads(inputs["runs.json"]), set(args.topic))
    report["sha256"] = hashes
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) if args.json else "\n".join(markdown(report)))


if __name__ == "__main__":
    main()
