"""Owner-only journal yield, from a single read snapshot of the inbox."""

import argparse
import json
from collections import defaultdict
from contextlib import nullcontext

from .monitor import DAY, REVIEW_ACTIONS, _review_state
from .monitor_sources import utc_day
from .monitor_windows import _coverage, _hits
from .store import Store, TOPIC_OBSERVATIONS, TOPIC_OBSERVATION_ROWS


def _status(attempts, complete, hits):
    if complete:
        return "complete" if hits else "zero"
    if not attempts:
        return "unchecked"
    if all(a["state"] == "failed" for a in attempts):
        return "failed"
    return "partial"


def _topic_windows(db, topic, start, end, *, cutoff=None):
    # A rolling search can prove absence over a subwindow, but cannot
    # date an individual match inside it. Keep those matches separate.
    paths = defaultdict(list)
    attempts = []
    cursor = start
    for run in db.execute("""SELECT r.*,
                   CASE WHEN length(r.finished_at)>=19 THEN datetime(r.finished_at) END AS completed
            FROM run r JOIN topic USING(version)
            WHERE topic_id=? AND r.start<? AND r.end>?
              AND (? IS NULL OR coalesce(datetime(r.finished_at),datetime(r.created_at),'') < ?)
            ORDER BY r.start,r.id""", (topic["topic_id"], end, start, cutoff, cutoff)):
        receipt = {k: run[k] for k in ("id", "version", "kind", "start", "end", "state")}
        attempts.append(receipt)
        papers = dict(db.execute("""SELECT d.work_id,i.value FROM discovery d
            LEFT JOIN identifier i ON i.work_id=d.work_id AND i.kind='pmid'
            WHERE d.run_id=? ORDER BY d.work_id""", (run["id"],)))
        try:
            ids = json.loads(run["pmids"] or "null")
        except json.JSONDecodeError:
            ids = None
        valid = (run["state"] == "complete" and isinstance(ids, list) and len(ids) == len(papers)
                 and all(isinstance(i, str) and i.isdigit() for i in ids)
                 and set(ids) == set(papers.values()) and run["completed"] is not None
                 and run["next_offset"] == len(ids))
        contained = start <= run["start"] and run["end"] <= end
        # A snapshot can survive a failed fetch or a lost discovery row.
        # Positive evidence blocks exclusivity even when it cannot prove overlap.
        works = set(papers)
        if not valid and isinstance(ids, list):
            works.update(row[0] for row in db.execute("""
                SELECT i.work_id FROM json_each(?) j JOIN identifier i
                ON i.kind='pmid' AND i.value=j.value WHERE j.type='text'
            """, (run["pmids"],)))
        if not valid:
            # Staged summaries can link a new PMID to a journal DOI before
            # publication. Keep both candidates if their identifiers disagree.
            works.update(row[0] for row in db.execute("""
                SELECT i.work_id FROM staging s JOIN identifier i
                ON (i.kind='doi' AND i.value=s.doi) OR (i.kind='pmid' AND i.value=s.pmid)
                WHERE s.run_id=?
            """, (run["id"],)))
        receipt.update(verified=valid, contained=contained, work_ids=sorted(works))
        if valid and run["version"] == topic["version"] and run["start"] <= cursor:
            cursor = max(cursor, run["end"])
        for work in works:
            paths[work].append(receipt)
    complete = cursor >= end
    hits = any(a["verified"] and a["work_ids"] for a in attempts)
    return dict(version=topic["version"], attempts=attempts, complete=complete,
                status=_status(attempts, complete, hits)), paths


def _journals(db, start, end, profile, *, cutoff=None):
    last = str(utc_day(end) - DAY)
    sources = {}
    gaps = []
    for source in _coverage(db, last, since=start, cutoff=cutoff):
        fields = ("id", "start", "end", "profile_version", "state",
                  "checked", "matched", "stored", "stored_hits", "unverified")
        attempts = [{k: row[k] for k in fields if k in row}
                    for row in source["attempts"] if row["profile_version"] == profile]
        history = source["prior_gaps"]
        if not source["complete"]:
            history.append((last, end))
        gaps.extend(history)
        successes = [a for a in attempts if a["state"] == "succeeded" and not a.get("unverified")]
        complete = (source["initial_start"] <= start
                    and len(successes) == (utc_day(end) - utc_day(start)).days
                    and not any(b > start for a, b in history))
        sources[source["id"]] = dict(name=source["name"], attempts=attempts, gaps=history,
            status=_status(attempts, complete, any(a["matched"] for a in successes)))
    papers = defaultdict(list)
    unresolved = []
    earliest = {}
    unknown = []
    for row in _hits(db, last, cutoff=cutoff):
        work = row["work_id"]
        hit = {k: row[k] for k in ("source_id", "start", "run_id", "item_id", "profile_version")}
        if work is None:
            unknown.append(hit)
        else:
            earliest.setdefault(work, hit)
        if row["start"] < start or row["profile_version"] != profile:
            continue
        if work is None:
            unresolved.append(hit)
        else:
            papers[work].append(dict(hit, recommendation_id=row["recommendation_id"],
                                     doi=row["doi"], pmid=row["pmid"]))
    first_gap = min([a for a, _ in gaps] + [h["start"] for h in unknown], default=end)
    return sources, papers, earliest, first_gap, unknown, unresolved


def _snapshot(db, topic_id):
    actions = defaultdict(list)
    for event in db.execute("""SELECT recommendation_id,id,action FROM discovery_action
            WHERE topic_id IS NULL OR topic_id=? ORDER BY id""", (topic_id,)):
        actions[event["recommendation_id"]].append(dict(event))
    intake = defaultdict(list)
    for event in db.execute(f"""
        SELECT e.*,date(e.observed) AS day FROM ({TOPIC_OBSERVATION_ROWS}) e
        JOIN ({TOPIC_OBSERVATIONS}) first USING(topic_id,work_id,observed)
        JOIN topic_work tw USING(topic_id,work_id)
        WHERE e.topic_id=? AND NOT tw.observation_unknown
        ORDER BY e.work_id,e.kind,e.run_id,e.seed_id,e.source,e.direction
    """, (topic_id,)):
        intake[event["work_id"]].append({k: v for k, v in dict(event).items() if v is not None})
    return {row["work_id"]: dict(row, actions=actions[row["rec_id"]],
                                 intake_receipts=intake[row["work_id"]]) for row in db.execute("""
        SELECT rec.id AS rec_id,rec.work_id,w.identity,w.reader_merge_review,tw.decision,tw.reading_conflict,
               tw.observation_unknown,sel.selected_at,
               (SELECT max(id) FROM reading_event e WHERE e.topic_id=? AND e.work_id=w.id) AS reading_event
        FROM discovery_recommendation rec JOIN work w ON w.id=rec.work_id
        LEFT JOIN topic_work tw ON tw.work_id=w.id AND tw.topic_id=?
        LEFT JOIN topic_selection sel ON sel.work_id=w.id AND sel.topic_id=?
        """, (topic_id, topic_id, topic_id))}


METRICS = ("unique", "first", "repeat", "history_unknown", "overlap", "journal_only",
           "exclusive", "unattributed", "historical", "new_to_topic", "reviewed",
           "retained", "selected", "selected_pending", "included", "exclusive_included")


def _summary(rows, unresolved):
    groups = {key: [] for key in METRICS}
    for row in rows:
        for key in row["metrics"]:
            groups[key].append(row["work_id"])
    return dict(counts={key: len(ids) for key, ids in groups.items()}, sets=groups,
                unresolved_count=len(unresolved), unresolved=unresolved)


def _attribution(state, hits, first, first_gap, sources, search, paths, start, end):
    day = first["start"]
    history_gap = first_gap < day
    group = "repeat" if day < start else "history_unknown" if history_gap else "first"
    metrics = ["unique", group]
    reasons = []
    intake = state["intake_day"]
    if state["observation_unknown"] or (state["decision"] and not intake):
        reasons.append("unknown_intake")
    elif intake and intake < start:
        metrics.append("historical")
    elif intake and intake < end:
        metrics.append("new_to_topic")
    if state["identity"] != "resolved" or state["reader_merge_review"]:
        reasons.append("identity")
    elif any(p["verified"] and p["contained"] for p in paths):
        metrics.append("overlap")
    else:
        if paths:
            reasons.append("uncertain_search_day")
        if not search["complete"]:
            reasons.append("incomplete_search")
        if all(any(a <= h["start"] < b for a, b in sources[h["source_id"]]["gaps"])
               for h in hits):
            reasons.append("journal_gap")
        if group == "history_unknown":
            reasons.append("journal_history")
        if not reasons:
            metrics.append("journal_only")
            if group == "first" and "historical" not in metrics:
                metrics.append("exclusive")
    if "overlap" not in metrics and "journal_only" not in metrics:
        metrics.append("unattributed")
    return metrics, reasons


def _decisions(state, metrics):
    actions = state["actions"]
    if any(a["action"] in REVIEW_ACTIONS for a in actions):
        metrics.append("reviewed")
    if _review_state(actions) == "retained":
        metrics.append("retained")
    if state["selected_at"]:
        metrics.append("selected")
        if state["decision"] == "pending" and not state["reading_conflict"]:
            metrics.append("selected_pending")
    if state["decision"] == "included" and not state["reading_conflict"]:
        metrics.append("included")
        if "exclusive" in metrics:
            metrics.append("exclusive_included")


def _report(store, start, end, profile, *, connection=None):
    if utc_day(start) >= utc_day(end):
        raise ValueError("Expected a nonempty UTC window.")
    with (store.connection() if connection is None else nullcontext(connection)) as db:
        topic = store.topic(db)
        if not topic or not db.execute("SELECT 1 FROM research_profile WHERE version=?", (profile,)).fetchone():
            raise ValueError("Unknown topic or profile.")
        cutoff = db.execute("SELECT strftime('%Y-%m-%dT%H:%M:%SZ','now')").fetchone()[0]
        search, paths = _topic_windows(db, topic, start, end)
        sources, papers, earliest, first_gap, unknown, unresolved = _journals(db, start, end, profile)
        states = _snapshot(db, store.topic_id)
        rows = []
        for work, hits in sorted(papers.items()):
            state = states[work]
            receipts = state["intake_receipts"]
            state["intake_day"] = receipts[0]["day"] if receipts else None
            first = earliest[work]
            metrics, reasons = _attribution(state, hits, first, first_gap, sources, search,
                                            paths[work], start, end)
            _decisions(state, metrics)
            runs = [r["id"] for r in paths[work]]
            for receipt in receipts:
                if receipt["kind"] == "search" and receipt["run_id"] not in runs:
                    runs.append(receipt["run_id"])
            rows.append(dict(state, hits=hits, earliest=first, metrics=metrics,
                             reasons=reasons, topic_runs=runs))
        for source_id, source in sources.items():
            subset = [r for r in rows if any(h["source_id"] == source_id for h in r["hits"])]
            source.update(_summary(subset, [h for h in unresolved if h["source_id"] == source_id]))
        return dict(topic_id=store.topic_id, profile_version=profile, start=start, end=end,
                    cutoff_utc=cutoff, snapshot_fields=["review", "selection", "decision"],
                    search=search, sources=sources, history_unresolved=unknown,
                    total=_summary(rows, unresolved), papers=rows)


def source_yield(store, start, end, profile):
    """UI entry. Global subscriptions are restricted to the owner."""
    if store.read_only:
        raise PermissionError("Owner access required.")
    return _report(store, start, end, profile)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    parser.add_argument("--topic", type=int, required=True)
    parser.add_argument("--profile", type=int, required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    args = parser.parse_args()
    store = Store(args.db, read_only=True).for_topic(args.topic)
    print(json.dumps(_report(store, args.start, args.end, args.profile), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
