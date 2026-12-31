"""Read maintenance receipts for one authorized topic and shared operator tasks."""

import argparse
import hashlib
import json
import sqlite3
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from . import snapshot_freshness as snapshots
from .citation_history import DIRECTIONS, FULL, SOURCES
from .maintenance import read_snapshot, table_columns
from .monitor_windows import JOURNAL_RECEIPTS, counts_match
from .standards_review import SOURCES as DIRECTORIES
from .store import topic_ids

SUCCESS = {"complete", "succeeded", "baseline", "unchanged", "changed"}
FAILURE = {"failed", "read_failed", "missing_fields", "superseded"}
STATES = SUCCESS | FAILURE | {"partial", "running", "queued", "incomplete", "truncated"}
UNAVAILABLE = (sqlite3.Error, OSError, ValueError, TypeError, OverflowError, KeyError)


def utc(value):
    stamp = datetime.fromisoformat(value)
    # SQLite CURRENT_TIMESTAMP is UTC without an offset.
    return stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)


def receipt(row, *, citation=False):
    """Allowlist output fields. Never return exception text or arbitrary source names."""
    state = row["state"] if row["state"] in STATES else "unknown"
    result = {"id": int(row["id"]), "state": state}
    for key in ("created_at", "started_at", "finished_at", "scheduled_at"):
        if row.get(key):
            result[key] = utc(row[key]).isoformat()
    for key in ("version", "new_count", "checked", "matched", "candidates", "source_revision", "profile_version"):
        if row.get(key) is not None:
            result[key] = int(row[key])
    if "start" in row:
        start, end = date.fromisoformat(row["start"]), date.fromisoformat(row["end"])
        if citation:  # citation_run stores the inclusive topic date range
            end += timedelta(days=1)
        result.update(start=str(start), end=str(end))
    if row.get("kind") in ("backfill", "incremental"):
        result["kind"] = row["kind"]
    if row.get("mode") in ("live", "replay"):
        result["mode"] = row["mode"]
    if state in FAILURE | {"partial"}:
        error = str(row.get("error") or "").lower()
        if "timeout" in error or "timed out" in error or "超时" in error:
            result["reason"] = "timeout"
        elif "transport" in error or "http" in error:
            result["reason"] = "transport_error"
    return result


def summary(task, source, attempts=None):
    # Attempts arrive newest first. Missing tables and empty histories differ.
    latest = attempts[0] if attempts else None
    success = next((item for item in attempts or () if item["state"] in SUCCESS), None)
    reason = None
    if attempts is None:
        status, reason = "unknown", "missing_evidence"
    elif not latest:
        status = "never_run"
    else:
        state = latest["state"]
        status = "success" if state in SUCCESS else "failed" if state in FAILURE else state
        if status in ("failed", "partial", "unknown", "incomplete", "truncated") or state == "changed":
            reason = latest.get("reason", state)
    return dict(task=task, source=source, status=status, reason=reason,
                latest_attempt=latest, last_success=success, next_due=None, overdue=None)


def round_rows(db, topic, table, scope):
    columns = {"id", "version", "kind", "start", "end", "state", "created_at", "started_at",
               "finished_at", "scheduled_at", "new_count", "candidates", "error"}
    fields = ", ".join("r." + col for col in table_columns(db, table) if col in columns)
    rows = [dict(row) for row in db.execute(f"""
        SELECT {fields} FROM {table} r JOIN topic t USING(version)
        WHERE {scope}""", (topic,))]

    def activity(row):
        # Retry clears finished_at but keeps the original ID and creation time.
        stamp = row.get("finished_at") or row.get("started_at") or row.get("created_at")
        return (row["state"] in ("queued", "running"),
                utc(stamp) if stamp else datetime.min.replace(tzinfo=UTC), row["id"])

    return sorted(rows, key=activity, reverse=True)


def completion_key(task):
    # SQLite timestamps can tie within a second. Older tables lack finished_order.
    stamp = task["finished_at"]
    return (utc(stamp) if stamp else datetime.min.replace(tzinfo=UTC), task["finished_order"] or 0)


def source_receipt(run, tasks, expected):
    states = [task["state"] for task in tasks.values()]
    active = run["state"] in ("queued", "running") and any(s in ("queued", "running") for s in states)
    complete = sum(state in FULL for state in states)
    reason = None
    if not expected or tasks.keys() != expected:
        state, reason = "unknown", "missing_evidence"
    elif complete == len(states):
        state = "complete"
    elif active:
        state = run["state"]
    else:
        state = "failed" if all(s == "failed" for s in states) else "partial"
        reason = next((s for s in ("failed", "truncated", "incomplete") if s in states), "unknown")
    # A retry only requeues failed tasks. Other sources keep their own completion
    # time, even while the containing round is active again.
    finished = [task for task in tasks.values() if task["state"] not in ("queued", "running")]
    last = max(finished, key=completion_key, default=None) if not active else None
    item = receipt(dict(run, state=state, error=None, finished_at=last["finished_at"] if last else None),
                   citation=True)
    # Keep the database-wide sequence internal. Without task timing use the
    # original creation time, which a retry cannot change.
    stamp, order = completion_key(last) if last else (datetime.min.replace(tzinfo=UTC), 0)
    if not item.get("finished_at") and item.get("created_at"):
        stamp = utc(item["created_at"])
    key = (active, stamp, order, item["id"])
    # Round-wide totals cannot be attributed to one provider.
    item.pop("new_count", None)
    item.pop("candidates", None)
    item.update(tasks=len(states), completed=complete, expected=len(expected))
    if reason:
        item["reason"] = reason
    return key, item


def source_attempts(entries):
    # A missing source has no completion sequence. Compare its original slot
    # with the latest observed attempt by time and ID, without inventing an order.
    def slot(entry):
        (active, stamp, _, run_id), _item = entry
        return active, stamp, run_id

    observed = [entry for entry in entries if entry[1]["tasks"]]
    observed.sort(key=lambda entry: entry[0], reverse=True)
    missing = max((entry for entry in entries if not entry[1]["tasks"]), key=slot, default=None)
    if missing and (not observed or slot(missing) > slot(observed[0])):
        observed.insert(0, missing)
    return [item for _, item in observed]


def citation_summaries(db, topic, scope):
    rounds = round_rows(db, topic, "citation_run", scope)
    grouped = defaultdict(lambda: defaultdict(dict))
    try:
        columns = table_columns(db, "citation_task")
        timing = ", ".join(f"c.{col}" if col in columns else f"NULL AS {col}"
                           for col in ("finished_at", "finished_order"))
        for row in db.execute(f"""
                SELECT c.run_id,c.source,c.seed_id,c.direction,c.state,{timing}
                FROM citation_task c JOIN citation_run r ON r.id=c.run_id
                JOIN topic t ON t.version=r.version WHERE {scope}""", (topic,)):
            grouped[row["run_id"]][row["source"]][row["seed_id"], row["direction"]] = row
    except UNAVAILABLE:
        grouped.clear()

    histories = defaultdict(list)
    for run in rounds:
        # Match CitationHistory using the seeds recorded at run time, not today's roster.
        sources = grouped[run["id"]]
        directions = ("forward",) if run.get("scheduled_at") else DIRECTIONS
        seeds = {seed for tasks in sources.values() for seed, _ in tasks}
        expected = {(seed, direction) for seed in seeds for direction in directions}
        items = {source: source_receipt(run, sources[source], expected) for source in SOURCES}
        total = receipt(run, citation=True)
        if total["state"] == "complete" and any(item["state"] != "complete" for _, item in items.values()):
            total.update(state="unknown", reason="missing_evidence")
        kind = "tracking" if run.get("scheduled_at") else "manual"
        for name in ("citation", kind):
            histories[name, "all"].append(total)
            for source, entry in items.items():
                histories[name, source].append(entry)

    for (name, source), entries in histories.items():
        if source != "all":
            histories[name, source] = source_attempts(entries)

    has_schedule = "scheduled_at" in table_columns(db, "citation_run")
    return {(kind, source): summary(kind, source, histories[kind, source]
                                    if kind != "tracking" or has_schedule else None)
            for kind in ("citation", "tracking", "manual") for source in ("all", *SOURCES)}


def missing_citations():
    for kind in ("citation", "tracking", "manual"):
        for source in ("all", *SOURCES):
            yield summary(kind, source)


def topic_tasks(db, topic, now, tracking_enabled):
    scope = "t.topic_id=?" if "topic_id" in table_columns(db, "topic") else "?=1"
    try:
        registered = topic in topic_ids(db)
    except UNAVAILABLE:
        registered = False
    try:
        if not registered:
            raise ValueError
        runs = round_rows(db, topic, "run", scope)
        yield summary("topic", "pubmed", [receipt(row) for row in runs])
    except UNAVAILABLE:
        yield summary("topic", "pubmed")
    try:
        if not registered:
            raise ValueError
        citations = citation_summaries(db, topic, scope)
    except UNAVAILABLE:
        yield from missing_citations()
        return
    tracking = citations["tracking", "all"]
    try:
        schedule = db.execute("SELECT next_due FROM citation_schedule WHERE id=? AND interval_seconds>0", (topic,)).fetchone()
        if schedule:
            due = datetime.fromtimestamp(schedule[0], UTC)
            tracking["persisted_due"] = due.isoformat()
            if tracking_enabled and "scheduled_at" in table_columns(db, "citation_run"):
                tracking.update(next_due=due.isoformat(), overdue=now > due)
    except UNAVAILABLE:
        pass
    yield from citations.values()


def journals(db):
    sources = db.execute("SELECT id FROM monitor_source WHERE kind='journal' ORDER BY id").fetchall()
    if not sources:
        yield summary("journal", None, [])
    for source, in sources:
        alias = hashlib.sha256(source.encode()).hexdigest()[:16]
        try:
            runs = db.execute(f"""{JOURNAL_RECEIPTS}
                AND r.source_id=? GROUP BY r.id ORDER BY r.id DESC""", (source,))
            attempts = []
            for row in runs:
                item = receipt(dict(row))
                if item["state"] == "succeeded" and (
                        not counts_match(row)
                        or date.fromisoformat(row["end"]) - date.fromisoformat(row["start"]) != timedelta(days=1)):
                    item.update(state="unknown", reason="window_mismatch")
                attempts.append(item)
            yield summary("journal", alias, attempts)
        except UNAVAILABLE:
            yield summary("journal", alias)


def database_tasks(path, topic, now, tracking_enabled):
    with read_snapshot(path) as db:
        yield from topic_tasks(db, topic, now, tracking_enabled)
        try:
            yield from journals(db)
        except UNAVAILABLE:
            yield summary("journal", None)
        for source in DIRECTORIES:
            try:
                rows = db.execute("""SELECT id,state,mode,started_at,finished_at,error FROM standard_check
                                     WHERE source_id=? ORDER BY id DESC""", (source,))
                yield summary("standard", source, [receipt(dict(row)) for row in rows])
            except UNAVAILABLE:
                yield summary("standard", source)


def captures(path, archive, now):
    attempts, issues = [], []
    for directory in sorted(archive.iterdir()):
        if not snapshots.ATTEMPT.fullmatch(directory.name):
            continue
        try:
            started, data = snapshots.read_attempt(directory, path)
            if started > now or data.get("state") not in ("complete", "started", "failed"):
                raise ValueError
            state = "incomplete" if data["state"] == "started" else data["state"]
            attempts.append(dict(id=directory.name, state=state, started_at=started.isoformat()))
        except UNAVAILABLE:
            issues.append(dict(id=directory.name, state="invalid"))
    attempts.sort(key=lambda item: utc(item["started_at"]), reverse=True)
    result = summary("backup", "sqlite", attempts if attempts or not issues else None)
    result["issues"] = issues
    return result


def recovery(check_file, backup, now, path, archive):
    """Consume an existing #110 report. Do not run a restore or refresh its cutoff."""
    result = dict(status="unknown", reason="missing_check", issues=[], remaining_seconds=None,
                  window_seconds=int(snapshots.WINDOW.total_seconds()), latest_recoverable=None)
    if not check_file:
        return result
    try:
        if not check_file.is_file():
            return result
        report = json.loads(check_file.read_text(encoding="utf-8"))
        checked = datetime.fromisoformat(report["checked_at"])
        if checked.utcoffset() != timedelta():
            raise ValueError
        if checked > now or report["window_seconds"] != result["window_seconds"]:
            raise ValueError
        for issue in report["issues"]:
            state = issue["state"]
            if state not in ("archive_unavailable", "failed", "incomplete", "invalid"):
                raise ValueError
            item = {"state": state}
            if snapshots.ATTEMPT.fullmatch(issue.get("attempt", "")):
                item["id"] = issue["attempt"]
            result["issues"].append(item)
        result["checked_at"] = checked.isoformat()
        latest = report["latest_recoverable"]
        if latest is None and report["status"] == "indeterminate":
            return dict(result, reason="no_verified_snapshot")
        cutoff = datetime.fromisoformat(latest["cutoff_at"])
        age = checked - cutoff
        if (not snapshots.ATTEMPT.fullmatch(latest["attempt"]) or age.total_seconds() != latest["age_seconds"]
                or age < timedelta(0) or report["status"] != ("pass" if age <= snapshots.WINDOW else "exceeded")):
            raise ValueError
        if cutoff.utcoffset() != timedelta():
            raise ValueError
        # The saved report alone has no source identity. Bind it to this inbox.
        if not archive:
            return dict(result, reason="unbound_check")
        started, data = snapshots.read_attempt(archive / latest["attempt"], path.resolve())
        if started != cutoff or data["state"] != "complete":
            raise ValueError
        remaining = snapshots.WINDOW - (now - cutoff)
        result.update(status="pass" if remaining >= timedelta() else "exceeded",
                      reason=None if remaining >= timedelta() else "expired",
                      latest_recoverable=dict(id=latest["attempt"], cutoff_at=cutoff.isoformat()),
                      remaining_seconds=remaining.total_seconds())
        captured = backup["last_success"]
        result["newer_capture"] = utc(captured["started_at"]) > cutoff if captured else None
    except (*UNAVAILABLE, AttributeError):
        result.update(reason="invalid_check")
    return result


def isolated_drill():
    evidence = Path(__file__).with_name("evidence") / "issue102-rehearsal-2026-12-12.json"
    try:
        data = json.loads(evidence.read_text(encoding="utf-8"))
        return dict(issue=102, alert_seconds=float(data["alert_latency_seconds"]),
                    verified_recovery_seconds=float(data["verified_recovery_seconds"]))
    except UNAVAILABLE:
        return None


def run_status(path, *, topic, now=None, tracking_enabled=False, archive=None, snapshot_check=None):
    if type(topic) is not int or topic < 1:
        raise ValueError("A positive topic ID is required.")
    now = now or datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("An offset-aware clock is required.")
    now = now.astimezone(UTC)
    try:
        tasks = list(database_tasks(path, topic, now, tracking_enabled))
    except UNAVAILABLE:
        tasks = [summary("topic", "pubmed"), *missing_citations(), summary("journal", None)]
        tasks.extend(summary("standard", source) for source in DIRECTORIES)
    backup = summary("backup", "sqlite")
    if archive:
        try:
            backup = captures(path.resolve(), archive, now)
        except UNAVAILABLE:
            backup["reason"] = "archive_unavailable"
    tasks.append(backup)
    return dict(as_of=now.isoformat(), topic_id=topic, tasks=tasks,
                recovery=recovery(snapshot_check, backup, now, path, archive),
                isolated_drill=isolated_drill(),
                production={"full_text_assets": "unverified", "alert_delivery": "unverified",
                            "business_recovery": "unverified"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--topic", required=True, type=int)
    parser.add_argument("--archive", type=Path, help="existing #110 attempt directory")
    parser.add_argument("--snapshot-check", type=Path, help="saved snapshot-check JSON for this inbox")
    parser.add_argument("--tracking-enabled", action="store_true", help="confirm tracking is currently enabled")
    parser.add_argument("--at", type=utc, help="evaluation instant (UTC)")
    args = parser.parse_args()
    if args.topic < 1:
        parser.error("A positive topic ID is required.")
    print(json.dumps(run_status(args.database, topic=args.topic, now=args.at, tracking_enabled=args.tracking_enabled,
                                archive=args.archive, snapshot_check=args.snapshot_check), indent=2))


if __name__ == "__main__":
    main()
