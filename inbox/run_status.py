"""Read maintenance receipts for one authorized topic and shared operator tasks."""

import argparse
import hashlib
import json
import sqlite3
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from . import snapshot_freshness as snapshots
from .citation_history import FULL, SOURCES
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
    return [dict(row) for row in db.execute(f"""
        SELECT {fields} FROM {table} r JOIN topic t USING(version)
        WHERE {scope} ORDER BY r.id DESC""", (topic,))]


def citation_sources(db, topic, rounds, scope):
    grouped = defaultdict(list)
    for row in db.execute(f"""
            SELECT c.run_id,c.source,c.state FROM citation_task c JOIN citation_run r ON r.id=c.run_id
            JOIN topic t ON t.version=r.version WHERE {scope}""", (topic,)):
        grouped[row["run_id"], row["source"]].append(row["state"])
    for source in SOURCES:
        attempts = []
        for run in rounds:
            states = grouped[run["id"], source]
            complete = sum(state in FULL for state in states)
            if not states:
                state = "unknown"
            elif complete == len(states):
                state = "complete"
            elif all(s == "failed" for s in states):
                state = "failed"
            elif run["state"] in ("queued", "running"):
                state = run["state"]
            else:
                state = "partial"
            item = receipt(dict(run, state=state, error=None), citation=True)
            # Round-wide totals cannot be attributed to one provider.
            item.pop("new_count", None)
            item.pop("candidates", None)
            item.update(tasks=len(states), completed=complete)
            attempts.append(item)
        yield summary("citation", source, attempts)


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
        rounds = round_rows(db, topic, "citation_run", scope)
        citation = summary("citation", "all", [receipt(row, citation=True) for row in rounds])
    except UNAVAILABLE:
        yield summary("citation", "all")
        yield summary("tracking", "all")
        for source in SOURCES:
            yield summary("citation", source)
        return
    yield citation
    scheduled = None
    if "scheduled_at" in table_columns(db, "citation_run"):
        scheduled = [receipt(row, citation=True) for row in rounds if row["scheduled_at"]]
    tracking = summary("tracking", "all", scheduled)
    try:
        schedule = db.execute("SELECT next_due FROM citation_schedule WHERE id=? AND interval_seconds>0", (topic,)).fetchone()
        if schedule:
            due = datetime.fromtimestamp(schedule[0], UTC)
            tracking["persisted_due"] = due.isoformat()
            if tracking_enabled and scheduled is not None:
                tracking.update(next_due=due.isoformat(), overdue=now > due)
    except UNAVAILABLE:
        pass
    yield tracking
    try:
        yield from list(citation_sources(db, topic, rounds, scope))
    except UNAVAILABLE:
        for source in SOURCES:
            yield summary("citation", source)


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
        tasks = [summary("topic", "pubmed"), summary("citation", "all"), summary("tracking", "all"),
                 summary("journal", None)]
        tasks.extend(summary("citation", source) for source in SOURCES)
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
