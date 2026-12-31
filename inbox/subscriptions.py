"""Subscription centre. Call with the request's authorized Store, after CSRF validation."""

import json
import re
from collections import defaultdict
from datetime import UTC, datetime

from . import monitor_windows as windows
from . import run_status as runs
from .citation_history import SOURCES
from .monitor import Monitor
from .monitor_sources import ISSN, SOURCE_ID, utc_day
from .store import topic_ids


def update_journal(store, data):
    """Accept a flattened form. save_source rechecks identity and revision under the write lock."""
    if store.read_only:
        raise PermissionError("只有负责人可以管理期刊。")
    action = data.get("action")
    fields = set(data) - {"csrf", "action", "expected_revision"}
    revision = data.get("expected_revision")
    if type(revision) is int:
        revision = str(revision)
    if not isinstance(revision, str) or not re.fullmatch(r"0|[1-9][0-9]{0,18}", revision):
        raise ValueError("期刊版本无效。")
    if action == "register":
        if fields != {"issn", "name", "start"} or revision != "0":
            raise ValueError("期刊登记参数无效。")
        issn = data["issn"]
        if not isinstance(issn, str) or not ISSN.fullmatch(issn.strip().upper()):
            raise ValueError("请填写有效的 ISSN。")
        digits = issn.strip().upper().replace("-", "")
        if sum((10 if c == "X" else int(c)) * (8 - i) for i, c in enumerate(digits)) % 11:
            raise ValueError("ISSN 校验位错误。")
        try:
            return Monitor(store).save_source(id="journal-" + digits.lower(), kind="journal",
                                              name=data["name"], locator=digits, start=data["start"],
                                              expected_revision=0)
        except ValueError as error:
            raise ValueError("登记失败，请核对名称、起始日期以及 ISSN 是否已登记。") from error
    source_id = data.get("source_id")
    if (action not in ("pause", "resume") or fields != {"source_id"}
            or not isinstance(source_id, str) or not SOURCE_ID.fullmatch(source_id)):
        raise ValueError("期刊操作无效。")
    with store.connection() as db:
        source = db.execute("SELECT * FROM monitor_source WHERE id=? AND kind='journal'",
                            (source_id,)).fetchone()
    enabled = action == "resume"
    if not source or source["revision"] != int(revision) or source["enabled"] == enabled:
        raise ValueError("期刊或版本已改变，请刷新后重试。")
    return Monitor(store).save_source(id=source_id, kind="journal", name=source["name"],
                                      locator=source["locator"], start=source["initial_start"],
                                      enabled=enabled, expected_revision=int(revision))


def _schedule(seconds=0, due=None):
    if type(seconds) is not int or seconds <= 0:
        seconds, due = None, None
    return dict(interval_seconds=seconds, next_due=due,
                evidence="本机检查间隔与已保存的课题排期" if due else "本机检查间隔" if seconds else None)


def _row(kind, key, name, *, topic=None, enabled=True, manage_url=None):
    return dict(kind=kind, id=key, name=name, enabled=bool(enabled), manage_url=manage_url,
                topic_id=topic["topic_id"] if topic else None, topic_name=topic["name"] if topic else None,
                version=topic["version"] if topic else None, issn=None, revision=None, schedule=_schedule(),
                status="unknown", latest_attempt=None, last_success=None, items=[], new_count=None)


def _attempt(raw, url):
    # Queuing time is not evidence of the actual start time.
    item = runs.receipt(raw)
    return dict(id=item["id"], state=item["state"], started_at=item.get("started_at"),
                finished_at=item.get("finished_at"), url=url)


def _history(row, attempts):
    result = runs.summary(row["kind"], None, attempts)
    for field in ("status", "latest_attempt", "last_success"):
        row[field] = result[field]
    return result["last_success"]


def _add(items, work, label, url):
    item = items.setdefault(work["work_id"], dict(work_id=work["work_id"], title=work["title"], sources=[]))
    item["sources"].append(dict(label=label, url=url))


def _results(row, items, complete):
    row["items"] = list(items.values())
    if complete:
        row["new_count"] = len(items)
    elif row["status"] == "success":
        row["status"] = "partial"


def _intake(store, work, reader, channel, run_id):
    if store.read_only:
        event = reader.get(work["work_id"])
        if event and event["arrival"] == "recommendation":
            return False
        if not event or not event["run_id"]:
            return None
        return (event["arrival"], event["run_id"]) == (channel, run_id)
    if work["observation_unknown"]:
        return None
    return work[f"first_{channel}_run"] == run_id


def _verified_search(db, rid):
    # A missing repeat leaves new_count unchanged. Verify the original
    # search snapshot as well as the count of first arrivals.
    raw, offset = db.execute("SELECT pmids,next_offset FROM run WHERE id=?", (rid,)).fetchone()
    ids = json.loads(raw or "null")
    observed = [r[0] for r in db.execute("""
        SELECT i.value FROM discovery d LEFT JOIN identifier i ON i.work_id=d.work_id AND i.kind='pmid'
        WHERE d.run_id=?""", (rid,))]
    return (isinstance(ids, list) and len(ids) == offset == len(observed)
            and all(isinstance(i, str) and i.isdigit() for i in ids) and set(ids) == set(observed))


def _topic(db, store, row, interval, reader):
    tid, version = row["topic_id"], row["version"]
    checkpoint = db.execute("SELECT end FROM checkpoint WHERE version=?", (version,)).fetchone()
    history = runs.round_rows(db, version, "run", "r.version=?")
    attempts = [_attempt(r, f'/?topic={tid}&scope=history#run-{r["id"]}') for r in history]
    success = _history(row, attempts)
    if not success:
        if checkpoint and not attempts:
            row["status"] = "unknown"
        return
    run = next(r for r in history if r["id"] == success["id"])
    items = {}
    end = max(r["end"] for r in history if r["state"] == "complete")
    complete = bool(success["finished_at"] and checkpoint and checkpoint["end"] == end
                    and _verified_search(db, success["id"]))
    if complete:
        row["schedule"] = _schedule(interval)
    for work in db.execute(f"""
            SELECT d.work_id,w.title,tw.first_topic_run,tw.observation_unknown
            FROM discovery d JOIN work w ON w.id=d.work_id
            JOIN {store._memberships} tw ON tw.work_id=w.id AND tw.topic_id=?
            WHERE d.run_id=? ORDER BY w.id""", (tid, success["id"])):
        added = _intake(store, work, reader, "topic", success["id"])
        if added is None:
            complete = False
        elif added:
            _add(items, work, f'{row["name"]} #{tid} · PubMed', success["url"])
    _results(row, items, complete and (store.read_only or len(items) == run["new_count"]))


def _tracking_history(db, version):
    rounds = runs.round_rows(db, version, "citation_run", "r.version=? AND r.scheduled_at IS NOT NULL")
    history = {r["id"]: r for r in rounds}
    roster = defaultdict(dict)
    for task in db.execute("""SELECT c.* FROM citation_task c JOIN citation_run r ON r.id=c.run_id
                              WHERE r.version=? AND r.scheduled_at IS NOT NULL""", (version,)):
        seed = task["seed_id"]
        tasks = roster[seed].setdefault(task["run_id"], {})
        tasks[seed, task["direction"], task["source"]] = task
    # Surviving evidence establishes participation, never success or access to a work.
    for table in ("citation_path", "citation_staging"):
        for seed, rid in db.execute(f"""SELECT DISTINCT c.seed_id,c.run_id FROM {table} c
                JOIN citation_run r ON r.id=c.run_id
                WHERE r.version=? AND r.scheduled_at IS NOT NULL AND c.direction='forward'""", (version,)):
            roster[seed].setdefault(rid, {})
    return history, roster


def _tracking(db, store, row, interval, reader, history, roster):
    tid, seed = row["topic_id"], row["id"]
    if interval and row["enabled"]:
        saved = db.execute("SELECT next_due FROM citation_schedule WHERE id=? AND interval_seconds=?",
                           (tid, interval)).fetchone()
        row["schedule"] = _schedule(interval, datetime.fromtimestamp(saved[0], UTC).isoformat() if saved else None)
    grouped = roster.get(seed, {})
    expected = {(seed, "forward", source) for source in SOURCES}
    entries = []
    for rid, tasks in grouped.items():
        run = history[rid]
        key, item = runs.source_receipt(run, tasks, expected)
        # Task completion is recorded in seconds, while the round starts in milliseconds.
        # Order missing receipts by their own round start, without inventing a finish.
        if item.get("started_at"):
            start = runs.utc(item["started_at"])
            if not tasks:
                key = (key[0], start, 0, rid)
            item["started_at"] = start.isoformat(timespec="seconds")
        url = f'/?topic={tid}&scope=history&citation_run={run["id"]}#citation-run-{run["id"]}'
        entries.append((key, _attempt(item, url)))
    success = _history(row, [item for _, item in sorted(entries, reverse=True)])
    if not success:
        return
    items = {}
    # Verify storage before applying reader visibility. Never publish raw counts.
    counts = dict(db.execute("""SELECT source,count(*) FROM citation_path
        WHERE run_id=? AND seed_id=? AND direction='forward' GROUP BY source""", (success["id"], seed)))
    complete = bool(success["finished_at"])
    for work in db.execute(f"""
            SELECT p.work_id,p.source,w.title,tw.first_tracking_run,tw.observation_unknown
            FROM {store._citation_paths} p JOIN work w ON w.id=p.work_id
            JOIN {store._memberships} tw ON tw.work_id=w.id AND tw.topic_id=?
            WHERE p.run_id=? AND p.seed_id=? AND p.direction='forward' ORDER BY w.id,p.source""",
                           (tid, success["id"], seed)):
        added = _intake(store, work, reader, "tracking", success["id"])
        if added is None:
            complete = False
        elif added:
            _add(items, work, f'{row["topic_name"]} · {row["name"]} · {work["source"]}', success["url"])
    for task in grouped[success["id"]].values():
        if not task["finished_at"] or task["unique_count"] != counts.get(task["source"], 0):
            complete = False
    _results(row, items, complete)


def _journals(db, rows):
    journals = {}
    for source in db.execute("SELECT * FROM monitor_source WHERE kind='journal' ORDER BY id"):
        row = _row("journal", source["id"], source["name"], enabled=source["enabled"])
        row.update(issn=source["locator"], revision=source["revision"])
        rows.append(row)
        journals[source["id"]] = (source, row)
    if not journals:
        return
    attempts = defaultdict(list)
    contiguous = {key: source["initial_start"] for key, (source, _) in journals.items()}
    days = {}
    for run in db.execute(windows.JOURNAL_RECEIPTS + " GROUP BY r.id ORDER BY r.id"):
        key, day = run["source_id"], run["start"]
        days[run["id"]] = day
        valid = str(utc_day(day) + windows.DAY) == run["end"]
        attempt = _attempt(dict(run), "/monitoring/journal-window?day=" + day)
        if run["state"] == "succeeded":
            if not (valid and run["completed"] and windows.counts_match(run)):
                attempt["state"] = "unknown"
            elif contiguous[key] == day:
                contiguous[key] = run["end"]
        attempts[key].append(attempt)
    latest = {}
    for key, (source, row) in journals.items():
        success = _history(row, attempts[key][::-1])
        if success:
            latest[success["id"]] = row
        if source["watermark"] and not success and row["status"] == "never_run":
            row["status"] = "unknown"
    if not latest:
        return

    # As in journal_window_receipt, first hits require coverage across all
    # journals since their respective starts. Scan the archived hits only once.
    first = {}
    unresolved = set()
    items = defaultdict(dict)
    for hit in windows._hits(db, max(days[rid] for rid in latest)):
        work_id, day, rid = hit["work_id"], hit["start"], hit["run_id"]
        if work_id is None:
            unresolved.add(day)
            continue
        if first.setdefault(work_id, day) != day or rid not in latest:
            continue
        row = latest[rid]
        title = hit["assessed_title"] or json.loads(hit["payload"])["title"]
        _add(items[rid], dict(work_id=work_id, title=title),
             row["name"] + " · " + day, row["last_success"]["url"])
    covered_until = min(contiguous.values())
    for rid, row in latest.items():
        day = days[rid]
        source, _ = journals[row["id"]]
        complete = (contiguous[row["id"]] == source["watermark"]
                    and contiguous[row["id"]] > day and covered_until >= day
                    and not any(d <= day for d in unresolved))
        _results(row, items[rid] if complete else {}, complete)


def snapshot(store, *, interval=0, tracking_interval=0, offline=True):
    """Build a single read snapshot. Readers must receive their server-scoped Store."""
    rows = []
    if offline or store.read_only:
        interval = tracking_interval = 0
    with store.connection() as db:
        db.execute("PRAGMA query_only=ON")
        for tid in ((store.topic_id,) if store.read_only else topic_ids(db)):
            topic = store.for_topic(tid, db=db).topic(db)
            if not topic:
                continue
            url = None if store.read_only else f"/?topic={tid}#settings"
            row = _row("topic", tid, topic["name"], topic=topic, manage_url=url)
            rows.append(row)
            reader = {}
            try:
                if store.read_only:
                    reader = {r["work_id"]: r for r in db.execute(
                        "SELECT * FROM reader_intake WHERE topic_id=?", (tid,))}
                _topic(db, store, row, interval, reader)
            except runs.UNAVAILABLE:
                row["status"] = "unknown"
            history = None
            for seed in db.execute("SELECT * FROM seed WHERE version=? ORDER BY id", (topic["version"],)):
                row = _row("seed", seed["id"], seed["title"], topic=topic, enabled=seed["tracking"], manage_url=url)
                rows.append(row)
                try:
                    if history is None:
                        history, roster = _tracking_history(db, topic["version"])
                    _tracking(db, store, row, tracking_interval, reader, history, roster)
                except runs.UNAVAILABLE:
                    row["status"] = "unknown"
        if not store.read_only:
            try:
                _journals(db, rows)
            except runs.UNAVAILABLE:
                for row in rows:
                    if row["kind"] == "journal":
                        row.update(status="unknown", items=[], new_count=None)
    items = {}
    for row in rows:
        for item in row["items"]:
            for source in item["sources"]:
                _add(items, item, **source)
    count = len(items) if rows and all(r["new_count"] is not None for r in rows) else None
    return dict(rows=rows, new_count=count, items=list(items.values()), read_only=store.read_only)
