"""Immutable weekly reports. Only the offline generator writes, in one transaction."""
from collections import defaultdict
from datetime import UTC, datetime, timedelta
import json

from .analysis import canonical, digest
from .citation_history import CitationHistory
from .monitor_windows import _hits
from .run_status import summary as run_summary
from .source_yield import _journals, _topic_windows
from .standards_review import SOURCES, review_status
from .store import Store, TOPIC_EVENT_SQL, topic_ids
from .today import DAY, topic_entries
from .web import effective_tier

STATUS = {"complete": "覆盖完整", "partial": "部分成功或漏窗", "unchecked": "未运行 / 缺窗",
          "failed": "失败", "zero": "已核实零命中"}


def monday(day):
    return day - DAY * day.weekday()


def paths(db, store):
    events = TOPIC_EVENT_SQL.format(paths=store._citation_paths)
    result = defaultdict(list)
    for row in db.execute(f"""SELECT * FROM ({events}) WHERE topic_id=?
            ORDER BY work_id,observed,kind,run_id,seed_id,source,direction""", (store.topic_id,)):
        result[row["work_id"]].append(dict(row))
    return result


def citation_evidence(db, topic, start, end, reader):
    # Even for the owner, provisional paths cannot establish a new citation.
    history = CitationHistory(db, topic, read_only=True)
    scoped = history if reader else CitationHistory(db, topic)
    relations = defaultdict(list)
    for key, original in scoped.relations.items():
        work = key[-1]
        relation = original
        if history.relations.get(key) != original:
            relation = dict(original, kind="unknown", event_run=None)
        stamp = relation["first_seen"]
        if relation["direction"] == "forward" and (not stamp or start <= stamp < end):
            relations[work].append(relation)
    receipts = []
    tasks = defaultdict(list)
    for task in history.tasks.values():
        tasks[task["run_id"]].append(task)
    for run in db.execute("""SELECT r.*,datetime(r.finished_at) AS stamp FROM citation_run r
                             JOIN topic USING(version) WHERE topic_id=? ORDER BY r.id""", (topic,)):
        items = tasks[run["id"]]
        if not any(not stamp or start <= stamp < end
                   for stamp in [run["stamp"], *(t["observed"] for t in items)]):
            continue
        summary = scoped.summarize(run, items)
        if not reader and summary != history.summarize(run, items):
            summary["later"] = None
        state = "已核实零新增" if summary["later"] == 0 else "基线或证据不足"
        if run["state"] == "failed":
            state = "失败"
        elif not summary["complete"]:
            state = "部分失败或未完成"
        elif summary["later"]:
            state = "有新增关系"
        detail = [f'{t["source"]}/{t["direction"]} 种子 #{t["seed_id"]} · {t["state"]} '
                  f'{t["observed"] or "时间未知"}' for t in items]
        receipts.append([f'引文 #{run["id"]} · v{run["version"]} · {run["state"]} · {state}', detail])
    return relations, receipts


def coverage(db, topic, start, end, reader):
    search, _ = _topic_windows(db, topic, start, end)
    finished = dict(db.execute("""SELECT r.id,datetime(r.finished_at) FROM run r JOIN topic USING(version)
                                  WHERE topic_id=?""", (topic["topic_id"],)))
    attempts = [f'#{a["id"]} · v{a["version"]} [{a["start"]}, {a["end"]}) · {a["state"]} '
                f'{finished[a["id"]] or "时间未知"} · ' + ("已核实" if a["verified"] else "未核实")
                for a in search["attempts"]]
    cursor = start
    for attempt in search["attempts"]:
        if attempt["verified"] and attempt["version"] == topic["version"]:
            if cursor < attempt["start"]:
                attempts.append(f'漏窗 [{cursor}, {attempt["start"]})')
            cursor = max(cursor, attempt["end"])
    if cursor < end:
        attempts.append(f"漏窗 [{cursor}, {end})")
    result = [["主题检索 · " + STATUS[search["status"]], attempts]]
    if reader:
        return result
    profile = db.execute("SELECT max(version) FROM research_profile").fetchone()[0]
    if profile:
        sources, _, _, _, _, unresolved = _journals(db, start, end, profile)
        for source in sources.values():
            detail = [f'#{a["id"]} [{a["start"]}, {a["end"]}) · {a["state"]}' for a in source["attempts"]]
            detail += [f"漏窗 [{a}, {b})" for a, b in source["gaps"]]
            result.append([f'{source["name"]} · M9 v{profile} · {STATUS[source["status"]]}', detail])
        if unresolved:
            result.append(["期刊身份待核（未计入文献）",
                           [f'{a["source_id"]} #{a["run_id"]} 条目 #{a["item_id"]}' for a in unresolved]])
    if len(result) == 1:
        result.append(["期刊 · 未运行或未配置", []])
    return result


def standards(db, start, end):
    result = []
    for key, source in SOURCES.items():
        status = review_status(db, key)
        changes = {c["first_check_id"]: c for c in status["changes"]}
        checks = []
        for row in db.execute("""SELECT id,mode,state,raw_sha256,
                                        CASE WHEN length(finished_at)>=19 THEN datetime(finished_at) END AS stamp
                                 FROM standard_check WHERE source_id=? ORDER BY id""", (key,)):
            stamp = row["stamp"]
            if stamp and not start <= stamp < end:
                continue
            change = changes.get(row["id"])
            checks.append(dict(row, change=bool(change and stamp),
                               before=change["previous"] if change else None,
                               after=change["observed"] if change else None))
        current = run_summary("standard", key, checks[::-1])
        result.append(dict(source=key, path=source.detail_path, checks=checks, status=current["status"]))
    return result


def freeze(db, store, topic, week, now):
    start, end = str(week), str(week + 7 * DAY)
    through = min(end, str(now.date() + DAY))
    limit = min(end, (now + timedelta(seconds=1)).strftime("%Y-%m-%d %H:%M:%S"))
    relations, receipts = citation_evidence(db, store.topic_id, start, limit, store.read_only)
    sources = coverage(db, topic, start, through, store.read_only)
    sources.extend(receipts or [["引文 · 未运行", []]])
    entries = []
    for row in topic_entries(db, store, store.topic_id):
        work = row["work_id"]
        stamp = row["observed"]
        new = bool(stamp and start <= stamp < limit)
        if not new and stamp and not any(r["kind"] != "baseline" for r in relations[work]):
            continue
        row.update(id=work, new=new, relations=sorted(relations[work], key=canonical))
        entries.append(row)
    screening = store._triage_for_view(db, topic, None, uncached=entries)
    evidence = paths(db, store)
    papers = {}
    for item in entries:
        work = item["id"]
        triage = screening[work]
        auto = triage["auto"]
        item.update(tier=effective_tier({"triage": triage}), paths=evidence[work],
                    automatic={k: auto[k] for k in ("engine", "tier", "reason")},
                    revisions=[{k: r[k] for k in ("id", "version", "tier", "reason")} for r in triage["revisions"]])
        papers[str(work)] = item
    if not store.read_only:
        finished = dict(db.execute("SELECT id,datetime(finished_at) FROM monitor_run"))
        for hit in _hits(db, str(now.date())):
            if str(hit["work_id"]) in papers:
                evidence[hit["work_id"]].append(dict(kind="journal", source=hit["source_name"],
                    run_id=hit["run_id"], observed=finished[hit["run_id"]], start=hit["start"],
                    profile=hit["profile_version"], item=hit["item_id"]))
    return dict(format=1, topic=store.topic_id, reader=store.read_only, name=topic["name"],
                version=topic["version"], start=start, end=end, through=through,
                closed=str(now.date()) >= end, papers=papers, coverage=sources, standards=standards(db, start, limit))


def generate(store, week):
    if store.read_only:
        raise PermissionError
    reader = Store(store.path, read_only=True).for_topic(store.topic_id)
    versions = []
    with store.connection(write=True) as db:
        now = datetime.now(UTC)
        topic = store.topic(db)
        if not topic or monday(week) != week or week > now.date() or week.year < 2:
            raise ValueError("请选择已配置课题及不晚于今天的 UTC 周一")
        for scope in (store, reader):
            data = freeze(db, scope, topic, week, now)
            key = (store.topic_id, str(week), scope.read_only)
            previous = db.execute("""SELECT revision,input_id FROM weekly_report
                    WHERE topic_id=? AND monday=? AND reader=? ORDER BY revision DESC LIMIT 1""", key).fetchone()
            identifier = digest(data)
            version = previous["revision"] if previous else 0
            if not previous or previous["input_id"] != identifier:
                version += 1
                db.execute("INSERT INTO weekly_report VALUES (?,?,?,?,?,?,?)",
                           (*key, version, now.isoformat(timespec="seconds"), identifier, canonical(data)))
            versions.append((version, identifier))
    return versions


def path_key(path):
    # A corrected timestamp changes the next report without revoking access
    # to the original receipt. Losing the path itself revokes the report.
    return tuple(path.get(k) for k in ("kind", "run_id", "seed_id", "source", "direction", "item"))


def history(store, week):
    """Withhold a whole version, including totals and diff inputs, on lost access."""
    with store.connection() as db:
        db.execute("PRAGMA query_only=ON")
        names = {}
        for key in ((store.topic_id,) if store.read_only else topic_ids(db)):
            topic = store.for_topic(key, db=db).topic(db)
            if topic:
                names[key] = topic["name"]
        if store.topic_id not in names:
            raise ValueError
        members = {str(r[0]) for r in db.execute(
            f"SELECT work_id FROM {store._memberships} WHERE topic_id=?", (store.topic_id,))}
        current = {str(work): {path_key(p) for p in items} for work, items in paths(db, store).items()}
        if not store.read_only:
            for hit in _hits(db, str(datetime.now(UTC).date())):
                if str(hit["work_id"]) in members:
                    current.setdefault(str(hit["work_id"]), set()).add(
                        ("journal", hit["run_id"], None, hit["source_name"], None, hit["item_id"]))
        visible = []
        for row in db.execute("""SELECT * FROM weekly_report WHERE topic_id=? AND monday=? AND reader=?
                                 ORDER BY revision""", (store.topic_id, str(week), store.read_only)):
            data = json.loads(row["payload"])
            if (data["topic"] != store.topic_id or data["reader"] != store.read_only
                    or data["start"] != str(week) or digest(data) != row["input_id"]):
                continue
            if not data["papers"].keys() <= members:
                continue
            if any(path_key(path) not in current.get(work, ()) for work, paper in data["papers"].items()
                   for path in paper["paths"]):
                continue
            visible.append(dict(data, revision=row["revision"], cutoff=row["cutoff"], input_id=row["input_id"]))
        return names, visible
