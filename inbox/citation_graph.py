"""One hop of confirmed, topic-visible evidence in a single read transaction."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from .citation_history import CitationHistory, DIRECTIONS, FINISHED_TASKS, FULL, SOURCES, seed_direction, task_key


def publication_year(value):
    match = re.fullmatch(r"([1-9][0-9]{3})(?:-[0-9]{2}(?:-[0-9]{2})?)?", value)
    if match:
        try:
            datetime.fromisoformat(value + {4: "-01-01", 7: "-01", 10: ""}[len(value)])
            return match[1]
        except ValueError:
            pass
    return "unknown"


def title_terms(title):
    return {w for w in re.findall(r"[^\W\d_]+", title.casefold())
            if len(w) >= 2 and w not in {"of", "the", "in", "for", "and", "to", "on", "with"}}


@dataclass
class Observation:
    stamp: str
    run: int
    tasks: list
    baseline: int
    growth: int | None
    terms: Counter


def timeline(history, tasks, edges, gaps, directions, scheduled, withheld):
    """Count an edge once, even when both sources publish it in one run."""
    runs = defaultdict(list)
    for task in tasks:
        runs[task["run_id"]].append(task)
    events = defaultdict(Counter)
    terms = defaultdict(Counter)
    first = {}
    uncertain = set()
    for edge in edges:
        relation = edge["relation"]
        if relation["kind"] == "unknown":
            gaps.add("首见或基线证据不足")
            uncertain.update(t["run_id"] for t in edge["paths"])
        else:
            events[relation["event_run"]][relation["kind"]] += 1
        if relation["first_seen"]:
            point = relation["first_seen"], relation["first_run"]
            work = edge["paper"]["id"]
            first[work] = min(point, first.get(work, point))
        else:
            first[edge["paper"]["id"]] = ("", None)
    for edge in edges:
        paper = edge["paper"]
        point = first.pop(paper["id"], None)
        if point and point[0]:
            terms[point[1]].update(title_terms(paper["title"]))

    rows = []
    for run, group in runs.items():
        stamp = max(t["observed"] for t in group) if all(t["observed"] for t in group) else ""
        checked = ("forward",) if run in scheduled else directions
        expected = {(d, source) for d in checked for source in SOURCES}
        full = (expected == {(t["direction"], t["source"]) for t in group}
                and all(t["state"] in FULL for t in group))
        if not full:
            gaps.add("部分覆盖")
        comparable = (full and run not in uncertain and run not in withheld
                      and all(history.has_previous_baseline(t) for t in group))
        later = events[run]["later"]
        rows.append(Observation(stamp, run, group, events[run]["baseline"],
                                later if later or comparable else None, terms[run]))
    return sorted(rows, key=lambda row: (row.stamp, row.run))


def snapshot(db, topic, seed, direction, year, at):
    key = seed["pmid"], seed["doi"]
    directions = DIRECTIONS if direction == "all" else (direction,)
    if not set(directions) <= set(DIRECTIONS):
        raise ValueError
    cutoff = None
    if at != "latest":
        cutoff = str(datetime.strptime(at, "%Y-%m-%d %H:%M:%S") + timedelta(seconds=1))
    # Even owners see only published paths here. Raw conflict audits stay in the inbox.
    history = CitationHistory(db, topic, read_only=True, cutoff=cutoff)
    gaps = set()
    tasks = {}
    for task in history.tasks.values():
        if seed_direction(task)[:2] != key or task["direction"] not in directions:
            continue
        if not task["observed"]:
            gaps.add("时间未知，无法回放")
            if cutoff:
                continue
        tasks[task_key(task)] = task
    if any((*key, d, source) not in history.first_complete for d in directions for source in SOURCES):
        gaps.add("双源基线不足")
    if any((*key, d) in history.uncertain for d in directions):
        gaps.add("时间或覆盖待核")

    scheduled = {r[0] for r in db.execute(
        """SELECT r.id FROM citation_run r JOIN topic USING(version)
           WHERE topic_id=? AND scheduled_at IS NOT NULL""", (topic,))}
    grouped = {}
    visible = Counter()
    for path in db.execute(
        """SELECT p.*,w.title,w.date,w.date_basis,w.journal,i.observed
           FROM reader_citation_path p JOIN seed s ON s.id=p.seed_id
           JOIN topic t ON t.version=s.version JOIN citation_run r ON r.id=p.run_id AND r.version=s.version
           JOIN work w ON w.id=p.work_id
           LEFT JOIN reader_intake i ON i.topic_id=t.topic_id AND i.work_id=w.id
           WHERE t.topic_id=? AND s.pmid IS ? AND s.doi IS ? AND w.identity='resolved'
           AND NOT EXISTS (SELECT 1 FROM identifier x WHERE x.work_id=w.id
                           AND ((x.kind='pmid' AND x.value=s.pmid) OR (x.kind='doi' AND x.value=s.doi)))
           ORDER BY p.run_id,p.source""", (topic, *key)):
        work, d = path["work_id"], path["direction"]
        index = task_key(path)
        task = tasks.get(index)
        if not task or task["state"] not in FINISHED_TASKS:
            continue
        visible[index] += 1
        if (d, work) not in grouped:
            paper = {k: path[k] for k in ("title", "date", "date_basis", "journal", "observed")}
            paper.update(id=work, year=publication_year(path["date"]))
            grouped[d, work] = dict(paper=paper, relation=history.relations[*key, d, work], paths=[])
        grouped[d, work]["paths"].append(task)
    withheld = {t["run_id"] for k, t in tasks.items()
                if (t["has_observations"] and not visible[k]) or visible[k] < (t["unique_count"] or 0)}
    if withheld:
        gaps.add("部分路径不可核实")
    years = sorted({e["paper"]["year"] for e in grouped.values()})
    if "unknown" in years:
        gaps.add("部分发表年未知")
    if year not in ("all", "unknown") and not re.fullmatch("[1-9][0-9]{3}", year):
        raise ValueError
    edges = [e for _, e in sorted(grouped.items()) if year == "all" or e["paper"]["year"] == year]
    if year not in ("all", "unknown"):
        withheld.update(t["run_id"] for e in grouped.values() if e["paper"]["year"] == "unknown"
                        for t in e["paths"])
    rows = timeline(history, tasks.values(), edges, gaps, directions, scheduled, withheld)
    return edges, years, gaps, rows
