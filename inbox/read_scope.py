"""Reader-visible citation evidence and first topic observations."""

from collections import defaultdict

from .citation_history import FINISHED_TASKS, task_key

EVIDENCE_TABLE = """CREATE TABLE IF NOT EXISTS citation_identifier_evidence (
    kind TEXT NOT NULL CHECK (kind IN ('source','pmid','doi')),
    value TEXT NOT NULL,
    confirmed INTEGER NOT NULL CHECK (confirmed IN (0,1)),
    PRIMARY KEY (kind,value),
    FOREIGN KEY (kind,value) REFERENCES identifier(kind,value)
)"""

# Readers order observations published in the same second by the order in which
# their write transactions committed. Old observations lack a shared order.
NEXT_PUBLICATION_ORDER = """(
    SELECT coalesce(max(latest),0)+1 FROM (
        SELECT max(publication_order) AS latest FROM run
        UNION ALL SELECT max(publication_order) FROM citation_task
        UNION ALL SELECT max(publication_order) FROM topic_selection
    )
)"""

READER_VIEWS = (
    """CREATE VIEW IF NOT EXISTS reader_citation_path AS
       SELECT path.* FROM citation_path path JOIN citation_run run ON run.id=path.run_id
       JOIN topic USING(version) JOIN topic_work tw ON (tw.topic_id,tw.work_id)=(topic.topic_id,path.work_id)
       WHERE path.confirmed""",
    """CREATE VIEW IF NOT EXISTS reader_topic_work AS
       SELECT tw.* FROM topic_work tw
       WHERE EXISTS (
           SELECT 1 FROM discovery JOIN run ON run.id=discovery.run_id JOIN topic USING(version)
           WHERE (topic.topic_id,discovery.work_id)=(tw.topic_id,tw.work_id) AND run.state='complete'
       ) OR EXISTS (
           SELECT 1 FROM reader_citation_path path JOIN citation_run run ON run.id=path.run_id JOIN topic USING(version)
           WHERE (topic.topic_id,path.work_id)=(tw.topic_id,tw.work_id)
       ) OR EXISTS (
           SELECT 1 FROM topic_selection selected WHERE (selected.topic_id,selected.work_id)=(tw.topic_id,tw.work_id)
       )""",
    """CREATE VIEW IF NOT EXISTS reader_intake AS
       WITH events AS (
           SELECT topic.topic_id, discovery.work_id, 'pubmed' AS family, 'topic' AS arrival, run.id AS run_id,
                  CASE WHEN length(run.finished_at)>=19 THEN datetime(run.finished_at) END AS observed,
                  run.publication_order, run.id AS local_order
           FROM discovery JOIN run ON run.id=discovery.run_id JOIN topic USING(version)
           WHERE run.state='complete'
           UNION ALL
           SELECT topic.topic_id, path.work_id, 'citation',
                  CASE WHEN run.scheduled_at IS NULL THEN 'citation' ELSE 'tracking' END, run.id,
                  CASE WHEN length(task.finished_at)>=19 THEN datetime(task.finished_at) END,
                  task.publication_order, task.finished_order
           FROM reader_citation_path path JOIN citation_run run ON run.id=path.run_id JOIN topic USING(version)
           LEFT JOIN citation_task task ON (task.run_id,task.seed_id,task.source,task.direction)
                                        = (path.run_id,path.seed_id,path.source,path.direction)
           UNION ALL
           SELECT topic_id,work_id,'selection','recommendation',NULL,datetime(selected_at),publication_order,NULL
           FROM topic_selection
       ), earliest AS (
           SELECT *, count(observed) OVER membership=count(*) OVER membership AS timed,
                     min(observed) OVER membership AS first_at
           FROM events WINDOW membership AS (PARTITION BY topic_id,work_id)
       ), family_order AS (
           SELECT *, rank() OVER (
               PARTITION BY topic_id,work_id,family
               ORDER BY publication_order,local_order
           ) AS family_rank
           FROM earliest WHERE timed AND observed=first_at
       ), ranked AS (
           SELECT *, rank() OVER (PARTITION BY topic_id,work_id ORDER BY publication_order) AS event_rank
           FROM family_order WHERE family_rank=1
       )
       SELECT topic_id,work_id,min(observed) AS observed,
              CASE WHEN count(DISTINCT arrival)=1 AND count(DISTINCT run_id)<=1 THEN min(arrival) END AS arrival,
              CASE WHEN count(DISTINCT arrival)=1 AND count(DISTINCT run_id)=1 THEN min(run_id) END AS run_id,
              min(CASE WHEN arrival='topic' THEN run_id END) AS possible_topic_run
       FROM ranked JOIN topic_work USING(topic_id,work_id)
       WHERE event_rank=1 GROUP BY topic_id,work_id""",
)


def recover_citation_evidence(db):
    """Replay surviving citation observations in their recorded publication order."""
    paths = defaultdict(set)
    for path in db.execute("SELECT run_id,seed_id,source,direction,work_id FROM citation_path"):
        paths[task_key(path)].add(path["work_id"])
    if not paths:
        return

    identifiers = {(row["kind"], row["value"]): row["work_id"] for row in db.execute("SELECT * FROM identifier")}
    work_ids = {(work_id, kind): value for (kind, value), work_id in identifiers.items() if kind != "source"}
    pubmed = dict(db.execute(
        """SELECT discovery.work_id,min(datetime(run.finished_at))
           FROM discovery JOIN run ON run.id=discovery.run_id
           WHERE run.state='complete' AND length(run.finished_at)>=19 GROUP BY discovery.work_id"""
    ))
    conflicts = defaultdict(set)
    for run_id, work_a, work_b in db.execute("SELECT run_id,work_a,work_b FROM identity_conflict"):
        conflicts[run_id].update((work_a, work_b))

    staged = defaultdict(list)
    for row in db.execute("""SELECT run_id,seed_id,source,direction,source_key,pmid,doi FROM citation_staging
                             ORDER BY run_id,seed_id,source,direction,source_key"""):
        key = task_key(row)
        if key in paths:
            staged[key].append(row)
    tasks = db.execute(
        """SELECT run_id,seed_id,source,direction,state,finished_order,
                  CASE WHEN length(finished_at)>=19 THEN datetime(finished_at) END AS observed
           FROM citation_task
           ORDER BY finished_order IS NOT NULL,
                    CASE WHEN finished_order IS NULL THEN datetime(finished_at) ELSE finished_order END,
                    run_id,seed_id,source,direction"""
    )
    sources = {}
    trusted_stable, disputed_stable = set(), set()
    verified_paths = set()
    for task in tasks:
        key = task_key(task)
        if task["state"] not in FINISHED_TASKS:
            continue
        observed = task["observed"]
        for row in staged.get(key, ()):
            source = f'{row["source"]}:{row["source_key"]}'
            work_id = identifiers.get(("source", source))
            if work_id not in paths[key]:
                continue
            reported = {(kind, row[kind]) for kind in ("pmid", "doi") if row[kind]}
            matching = {(kind, value) for kind, value in reported if work_ids.get((work_id, kind)) == value}
            if reported != matching:
                sources[source] = False
                continue
            if not observed and task["finished_order"] is None:
                sources.setdefault(source, False)
                continue
            pubmed_at = pubmed.get(work_id)
            pmid_seen = row["pmid"] and observed and pubmed_at and pubmed_at < observed
            independent = pmid_seen or bool(matching & trusted_stable)
            known_source = sources.get(source)
            if not matching and work_id in conflicts[task["run_id"]] and known_source is None:
                sources[source] = known_source = False
            if not independent and (known_source is False or (not known_source and matching & disputed_stable)):
                # v25 could add fresh stable IDs solely through a disputed key.
                sources[source] = False
                disputed_stable.update(matching - trusted_stable)
                continue
            sources[source] = True
            trusted_stable.update(matching)
            disputed_stable.difference_update(matching)
            verified_paths.add((*key, work_id))

    # A PubMed hit independently corroborates its exact PMID. Its old DOI
    # payload was discarded and cannot establish when a DOI was first known.
    disputed_stable = {(kind, value) for kind, value in disputed_stable
                       if kind != "pmid" or not pubmed.get(identifiers[kind, value])}
    db.execute("UPDATE citation_path SET confirmed=0")
    db.executemany(
        """UPDATE citation_path SET confirmed=1
           WHERE (run_id,seed_id,source,direction,work_id)=(?,?,?,?,?)""",
        verified_paths,
    )
    db.executemany("INSERT INTO citation_identifier_evidence VALUES (?,?,?)",
                   [("source", source, confirmed) for source, confirmed in sources.items()]
                   + [(kind, value, 0) for kind, value in disputed_stable])
