"""Read the journal window and its coverage from committed collection receipts."""

import json
from collections import defaultdict

from .monitor import DAY, Monitor, _review_state
from .monitor_schema import RECEIPT_IDENTITY_COMPATIBLE, RECEIPT_RECOMMENDATION
from .monitor_sources import utc_day


# Weekly snapshots require a full UTC completion timestamp for both
# coverage and hits. Undated successes can only establish an attempt.
FINISHED = "CASE WHEN length(r.finished_at)>=19 THEN datetime(r.finished_at) END"

JOURNAL_RECEIPTS = f"""SELECT r.*, {FINISHED} AS completed, count(ri.item_id) AS stored,
            count(CASE WHEN ri.reason!='' AND ri.exclusion_reason='' THEN 1 END) AS stored_hits
        FROM monitor_source source JOIN monitor_run r ON r.source_id=source.id
        LEFT JOIN monitor_run_item ri ON ri.run_id=r.id
        WHERE source.kind='journal' AND r.start>=source.initial_start"""


def counts_match(run):
    return (run["checked"], run["matched"]) == (run["stored"], run["stored_hits"])


def _coverage(db, day, *, since=None, cutoff=None):
    since = since or day
    sources = {row["id"]: dict(row, prior_gaps=[], attempts=[]) for row in db.execute(
        """SELECT id,name,initial_start FROM monitor_source
           WHERE kind='journal' AND initial_start<=? ORDER BY name,id""", (day,))}
    archived = defaultdict(list)
    for row in db.execute(f"""{JOURNAL_RECEIPTS}
          AND (r.start BETWEEN ? AND ? OR (r.start<? AND r.state='succeeded'))
          AND r.end=date(r.start,'+1 day')
          AND (? IS NULL OR coalesce({FINISHED},datetime(r.started_at)) < ?)
        GROUP BY r.id ORDER BY r.start,r.id""", (since, day, since, cutoff, cutoff)):
        attempt = dict(row)
        completed = attempt.pop("completed")
        if cutoff is not None and not completed:
            attempt["unverified"] = True
        if row["start"] >= since:
            sources[row["source_id"]]["attempts"].append(attempt)
        if row["state"] == "succeeded" and not attempt.get("unverified"):
            archived[row["source_id"]].append(row)

    for source_id, source in sources.items():
        by_day = defaultdict(list)
        for run in archived[source_id]:
            by_day[run["start"]].append(run)
        cursor = source["initial_start"]
        for start, runs in by_day.items():
            run = runs[0]
            if len(runs) != 1 or not counts_match(run):
                continue
            if start == day:
                source["complete"] = True
                break
            if cursor < start:
                source["prior_gaps"].append((cursor, start))
            cursor = run["end"]
        if cursor < day:
            source["prior_gaps"].append((cursor, day))
        source.setdefault("complete", False)
    return list(sources.values())


def _hits(db, day, *, cutoff=None):
    # Re-evaluations and recommendation creation order do not establish a
    # collection window. The archived judgment and identifiers must support it.
    return db.execute(f"""SELECT r.id AS run_id,i.id AS item_id,r.start,r.source_id,r.source_name,r.profile_version,
               ri.payload,ri.reason,s.title AS assessed_title,
               doi.value AS doi,pmid.value AS pmid,rec.id AS recommendation_id,
               CASE WHEN r.source_id=i.source_id AND json_extract(ri.payload,'$.kind')='paper'
                     AND (nullif(json_extract(ri.payload,'$.doi'),'')=doi.value
                          OR nullif(json_extract(ri.payload,'$.pmid'),'')=pmid.value)
                     AND {RECEIPT_IDENTITY_COMPATIBLE} THEN rec.work_id END AS work_id
        FROM monitor_source source JOIN monitor_run r ON r.source_id=source.id
        JOIN monitor_run_item ri ON ri.run_id=r.id JOIN monitor_item i ON i.id=ri.item_id
        LEFT JOIN monitor_assessment_snapshot s ON s.id=ri.snapshot_id
        {RECEIPT_RECOMMENDATION}
        WHERE source.kind='journal' AND r.state='succeeded' AND r.start BETWEEN source.initial_start AND ?
          AND r.end=date(r.start,'+1 day') AND ri.reason!='' AND ri.exclusion_reason=''
          AND (? IS NULL OR {FINISHED} < ?)
        ORDER BY r.start,r.source_id,r.id,i.id""", (day, cutoff, cutoff))


def journal_window_receipt(store, day):
    end = str(utc_day(day) + DAY)
    with store.connection() as db:
        sources = _coverage(db, day)
        first_seen = {}
        prior_unresolved = {}
        papers, unresolved = {}, []
        for row in _hits(db, day):
            work_id = row["work_id"]
            if work_id is not None:
                first_seen.setdefault(work_id, row["start"])
            elif row["start"] < day:
                prior_unresolved.setdefault(row["source_id"], row["start"])
            if row["start"] != day:
                continue
            hit = dict(row, payload=json.loads(row["payload"]))
            if work_id is None:
                unresolved.append(hit)
            else:
                papers.setdefault(work_id, []).append(hit)

        history_complete = not prior_unresolved and not any(source["prior_gaps"] for source in sources)
        groups = {"first": [], "repeat": [], "unknown": []}
        for work_id, hits in papers.items():
            first = first_seen[work_id]
            group = "repeat" if first < day else "first" if history_complete else "unknown"
            rec_id = hits[0]["recommendation_id"]
            events = Monitor._events(db, rec_id)
            decisions = [dict(row) for row in db.execute("""SELECT tw.topic_id,tw.decision,tw.reading_conflict,
                    (SELECT name FROM topic WHERE topic_id=tw.topic_id ORDER BY version DESC LIMIT 1) AS name
                FROM topic_work tw WHERE tw.work_id=? ORDER BY tw.topic_id""", (work_id,))]
            groups[group].append(dict(work_id=work_id, doi=hits[0]["doi"], pmid=hits[0]["pmid"],
                                      earliest=first, hits=hits, state=_review_state(events),
                                      events=events, decisions=decisions))
    return dict(day=day, end=end, sources=sources, groups=groups, unresolved=unresolved,
                prior_unresolved=prior_unresolved)
