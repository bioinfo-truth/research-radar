"""Interpret citation coverage and sightings from the saved task and path history."""

from collections import Counter, defaultdict

SOURCES = ("europepmc", "openalex")
DIRECTIONS = ("backward", "forward")
FULL = ("complete", "empty")
FINISHED_TASKS = (*FULL, "incomplete", "truncated")


def task_key(row):
    return row["run_id"], row["seed_id"], row["source"], row["direction"]


def seed_direction(row):
    # Topic revisions copy the seed identifiers with a new row ID.
    return row["seed_pmid"], row["seed_doi"], row["direction"]


def relation_status(relation, run_id):
    """An uncertain first observation can still be a known repeat later."""
    if run_id == relation["event_run"]:
        return relation["kind"]
    if relation["first_run"] is not None and run_id != relation["first_run"]:
        return "seen"
    return "unknown"


class CitationHistory:
    def __init__(self, db, topic_id, *, read_only=False, cutoff=None):
        self.tasks = {}
        self.first_complete = {}
        self.uncertain = set()
        self.uncertain_sources = set()
        self.path_counts = Counter()
        self.relations = {}
        self.by_run = defaultdict(lambda: defaultdict(list))
        tasks = db.execute(
            """SELECT task.*, seed.pmid AS seed_pmid, seed.doi AS seed_doi, seed.title AS seed_title,
                      CASE WHEN length(task.finished_at)>=19 THEN datetime(task.finished_at) END AS observed,
                      EXISTS (SELECT 1 FROM citation_path path
                              WHERE (path.run_id,path.seed_id,path.source,path.direction)
                                  = (task.run_id,task.seed_id,task.source,task.direction)) AS has_observations
               FROM citation_task task JOIN citation_run run ON run.id=task.run_id
               JOIN topic USING(version) JOIN seed ON seed.id=task.seed_id
               WHERE topic.topic_id=? ORDER BY task.run_id,task.seed_id,task.source,task.direction""",
            (topic_id,),
        )
        excluded = set()
        legacy_runs = {}
        for row in tasks:
            task = dict(row)
            if cutoff and task["observed"] and task["observed"] >= cutoff:
                excluded.add(task_key(task))
                continue
            order = None
            if task["observed"]:
                order = ((0, task["observed"]) if task["finished_order"] is None
                         else (1, task["finished_order"]))
            task["order"] = order
            self.tasks[task_key(task)] = task
            if task["state"] not in FINISHED_TASKS:
                continue
            scope = seed_direction(task)
            if order is None:
                self._mark_uncertain(scope, task["source"])
            elif order[0] == 0:
                run = legacy_runs.setdefault((scope, order), task["run_id"])
                if run != task["run_id"]:
                    self.uncertain.add(scope)
                source_run = legacy_runs.setdefault((scope, task["source"], order), task["run_id"])
                if source_run != task["run_id"]:
                    self.uncertain_sources.add((*scope, task["source"]))

        paths = defaultdict(list)
        path_table = "reader_citation_path" if read_only else "citation_path"
        # Each reader path carries its own publication evidence. A later
        # disagreement on this work still belongs in the owner's audit.
        identity = "'resolved'" if read_only else "work.identity"
        for row in db.execute(
            f"""SELECT path.*, seed.pmid AS seed_pmid, seed.doi AS seed_doi, {identity} AS identity
               FROM {path_table} path JOIN citation_run run ON run.id=path.run_id
               JOIN topic USING(version) JOIN seed ON seed.id=path.seed_id
               JOIN work ON work.id=path.work_id WHERE topic.topic_id=?""",
            (topic_id,),
        ):
            key = task_key(row)
            if key in excluded:
                continue
            self.path_counts[key] += 1
            scope = seed_direction(row)
            if key not in self.tasks or self.tasks[key]["state"] not in FINISHED_TASKS:
                self._mark_uncertain(scope, row["source"])
            paths[(scope, row["work_id"], row["identity"])].append(row)

        # Coverage describes the source query. Reader-visible path counts are
        # only used for the relation details and the displayed candidate count.
        for key, task in self.tasks.items():
            if task["state"] not in FULL:
                continue
            scope = seed_direction(task)
            source = (*scope, task["source"])
            has_paths = task["has_observations"]
            if (task["order"] is None or task["total"] is None
                    or (task["state"] == "empty" and (task["total"] != 0 or has_paths))
                    or (task["state"] == "complete" and (task["total"] <= 0 or not has_paths))):
                self._mark_uncertain(scope, task["source"])
                continue
            previous = self.first_complete.get(source)
            if previous is None or task["order"] < previous["order"]:
                self.first_complete[source] = task

        for (scope, work_id, identity), sightings in paths.items():
            self._record_relation(scope, work_id, identity, sightings)

    def _mark_uncertain(self, scope, source):
        self.uncertain.add(scope)
        self.uncertain_sources.add((*scope, source))

    def _record_relation(self, scope, work_id, identity, sightings):
        tasks = [self.tasks[task_key(path)] for path in sightings if task_key(path) in self.tasks]
        timed = sorted((task for task in tasks if task["order"] is not None),
                       key=lambda task: (task["order"], task["source"]))
        first = timed[0] if len(timed) == len(sightings) else None
        event, kind = None, "unknown"
        if first and scope not in self.uncertain and identity == "resolved":
            baseline = next((task for task in timed
                             if task is self.first_complete.get((*scope, task["source"]))), None)
            if baseline:
                event, kind = baseline, "baseline"
            elif self.has_previous_baseline(first):
                event, kind = first, "later"
        relation = {
            "seed": scope[0] or scope[1], "direction": scope[2], "kind": kind,
            "first_run": first["run_id"] if first and scope not in self.uncertain else None,
            "first_seen": first["observed"] if first and scope not in self.uncertain else None,
            "event_run": event["run_id"] if event else None,
        }
        self.relations[(*scope, work_id)] = relation
        by_run = defaultdict(list)
        for path in sightings:
            by_run[path["run_id"]].append(path)
        for run_id, run_paths in by_run.items():
            status = relation_status(relation, run_id)
            self.by_run[run_id][work_id].append(dict(
                relation, status=status, sources=sorted({path["source"] for path in run_paths}),
                recorded=all(self.tasks.get(task_key(path), {}).get("finished_order") is not None
                             for path in run_paths),
            ))

    def has_previous_baseline(self, task):
        scope = seed_direction(task)
        if task["order"] is None or scope in self.uncertain:
            return False
        for source in SOURCES:
            baseline = self.first_complete.get((*scope, source))
            if (baseline is None or baseline["run_id"] == task["run_id"]
                    or baseline["order"] >= task["order"]):
                return False
        return True

    def task_receipt(self, task):
        key = task_key(task)
        check = self.tasks[key]
        scope = seed_direction(check)
        baseline = self.first_complete.get((*scope, task["source"]))
        if baseline and check["order"] and baseline["order"] > check["order"]:
            baseline = None
        return dict(task, unique_count=self.path_counts[key],
                    coverage_unknown=(*scope, task["source"]) in self.uncertain_sources,
                    baseline_run=baseline["run_id"] if baseline else None,
                    baseline_at=baseline["observed"] if baseline else None,
                    is_baseline=baseline is check)

    def summarize(self, run, tasks):
        statuses = Counter(
            relation["status"] for relations in self.by_run.get(run["id"], {}).values() for relation in relations
        )
        directions = ("forward",) if run["scheduled_at"] else DIRECTIONS
        expected = {(seed, source, direction) for seed in {task["seed_id"] for task in tasks}
                    for source in SOURCES for direction in directions}
        complete = (run["state"] == "complete" and bool(tasks)
                    and expected == {task_key(task)[1:] for task in tasks}
                    and all(task["state"] in FULL for task in tasks))
        comparable = (complete and not statuses["unknown"]
                      and all(self.has_previous_baseline(self.tasks[task_key(task)]) for task in tasks))
        return {"complete": complete, "baseline": statuses["baseline"],
                "later": statuses["later"] if comparable else None,
                "confirmed_later": statuses["later"], "unknown": statuses["unknown"]}
