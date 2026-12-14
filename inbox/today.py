"""Read one snapshot. The unit is a work, with topic-specific intake and decisions."""
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from .monitor_windows import _hits
from .run_status import journals, topic_tasks
from .source_yield import _report
from .store import TOPIC_EVENT_SQL, topic_ids

DAY = timedelta(days=1)


def topic_entries(db, store, topic_id):
    for row in db.execute(f"""
            WITH intake AS ({store._observations})
            SELECT tw.work_id, w.title, w.date, w.date_basis, w.identity, tw.decision, tw.reading_conflict,
                   tw.observation_unknown, intake.observed
            FROM {store._memberships} tw JOIN work w ON w.id=tw.work_id
            LEFT JOIN intake USING(topic_id,work_id) WHERE tw.topic_id=?
            ORDER BY tw.work_id""", (topic_id,)):
        item = dict(row)
        if not store.read_only and row["observation_unknown"]:
            item["observed"] = None
        yield item


def snapshot(store, day, *, combined=False, tracking=False):
    if combined and store.read_only:
        raise PermissionError
    with store.connection() as db:
        db.execute("PRAGMA query_only=ON")
        names = {}
        authorized = (store.topic_id,) if store.read_only else topic_ids(db)
        for key in authorized:
            topic = store.for_topic(key, db=db).topic(db)
            if topic:
                names[key] = topic["name"]
        scope = list(names) if combined else [store.topic_id]
        now = datetime.now(UTC)
        if day > now.date() or day.year < 2 or not set(scope) <= names.keys():
            raise ValueError
        tasks = [(names[t], task) for t in scope for task in topic_tasks(db, t, now, tracking)]
        rows = defaultdict(dict)
        paths = defaultdict(list)
        for t in scope:
            for item in topic_entries(db, store, t):
                rows[item["work_id"]][t] = item
            events = TOPIC_EVENT_SQL.format(paths=store._citation_paths)
            for e in db.execute(f"SELECT * FROM ({events}) WHERE topic_id=? ORDER BY observed,run_id", (t,)):
                if t not in rows.get(e["work_id"], {}):
                    continue
                detail = f'{names[t]} · #{e["run_id"]}' if e["run_id"] else names[t]
                if e["kind"] == "citation":
                    detail += f' · {e["source"]} / {e["direction"]} · 种子 #{e["seed_id"]}'
                paths[e["work_id"]].append((e["kind"], detail, e["observed"]))
        exclusive = set()
        unattributed = set()
        unresolved = False
        coverage = []
        journal_times = defaultdict(list)
        if not store.read_only:
            tasks.extend(("全库", task) for task in journals(db))
            finished = dict(db.execute("SELECT id,datetime(finished_at) FROM monitor_run"))
            for hit in _hits(db, str(now.date())):
                if hit["work_id"] in rows:
                    detail = f'{hit["source_name"]} · #{hit["run_id"]} · v{hit["profile_version"]}'
                    timestamp = finished[hit["run_id"]]
                    journal_times[hit["work_id"]].append(timestamp)
                    paths[hit["work_id"]].append(("journal", detail + " · 窗口 " + hit["start"], timestamp))
            profile = db.execute("SELECT max(version) FROM research_profile").fetchone()[0]
            if profile:
                for t in scope:
                    report = _report(store.for_topic(t, db=db), str(day), str(day + DAY), profile, connection=db)
                    coverage.append((names[t], profile, report["search"]["complete"],
                                     all(s["status"] in ("complete", "zero") for s in report["sources"].values())
                                     and bool(report["sources"])))
                    unresolved |= bool(report["total"]["unresolved_count"])
                    unattributed.update((t, w) for w in report["total"]["sets"]["unattributed"])
                    exclusive.update((t, w) for w in report["total"]["sets"]["exclusive"])

    trend = {str(day - DAY * n): set() for n in reversed(range(7))}
    groups = {k: set() for k in ("new", "reviewed", "included", "search", "citation", "selection",
                                  "journal", "exclusive", "unknown")}
    first = {}
    for work, memberships in rows.items():
        stamps = [item["observed"] for item in memberships.values()]
        stamps.extend(journal_times[work])
        first[work] = min(stamps) if all(stamps) else None
        for t, item in memberships.items():
            stamp = item["observed"]
            if not stamp:
                groups["unknown"].add(work)
                continue
            if stamp[:10] in trend:
                trend[stamp[:10]].add(work)
            if stamp[:10] != str(day):
                continue
            groups["new"].add(work)
            if not item["reading_conflict"] and item["decision"] != "pending":
                groups["reviewed"].add(work)
                if item["decision"] == "included":
                    groups["included"].add(work)
            if (t, work) in unattributed:
                unresolved = True
            if (t, work) in exclusive:
                groups["exclusive"].add(work)
        if work in groups["new"]:
            for kind, _, _ in paths[work]:
                groups[kind].add(work)
    return dict(names=names, scope=scope, rows=rows, paths=paths, tasks=tasks, first=first,
                groups={**groups, **trend}, trend=trend, cutoff=now, coverage=coverage,
                unresolved=unresolved)
