"""Reader-visible citation evidence and first topic observations."""

from collections import defaultdict
from itertools import groupby

from .citation_history import FINISHED_TASKS, task_key

EVIDENCE_TABLE = """CREATE TABLE IF NOT EXISTS citation_identifier_evidence (
    kind TEXT NOT NULL CHECK (kind IN ('source','pmid','doi')),
    value TEXT NOT NULL,
    confirmed INTEGER NOT NULL CHECK (confirmed IN (0,1)),
    PRIMARY KEY (kind,value),
    FOREIGN KEY (kind,value) REFERENCES identifier(kind,value)
)"""

# Readers use commit order for observations published in the same second.
# The earliest candidates can agree on the channel even when the run is unknown.
NEXT_PUBLICATION_ORDER = """(
    SELECT coalesce(max(latest),0)+1 FROM (
        SELECT max(publication_order) AS latest FROM run
        UNION ALL SELECT max(publication_order) FROM citation_task
        UNION ALL SELECT max(publication_order) FROM topic_selection
    )
)"""

READER_VIEWS = {
    "reader_citation_path":
    """SELECT path.* FROM citation_path path JOIN citation_run run ON run.id=path.run_id
       JOIN topic USING(version) JOIN topic_work tw ON (tw.topic_id,tw.work_id)=(topic.topic_id,path.work_id)
       JOIN work ON work.id=path.work_id
       WHERE path.confirmed AND NOT work.reader_merge_review""",
    "reader_topic_work":
    """SELECT tw.* FROM topic_work tw JOIN work ON work.id=tw.work_id
       WHERE NOT work.reader_merge_review AND (EXISTS (
           SELECT 1 FROM discovery JOIN run ON run.id=discovery.run_id JOIN topic USING(version)
           WHERE (topic.topic_id,discovery.work_id)=(tw.topic_id,tw.work_id) AND run.state='complete'
       ) OR EXISTS (
           SELECT 1 FROM reader_citation_path path JOIN citation_run run ON run.id=path.run_id JOIN topic USING(version)
           WHERE (topic.topic_id,path.work_id)=(tw.topic_id,tw.work_id)
       ) OR EXISTS (
           SELECT 1 FROM topic_selection selected WHERE (selected.topic_id,selected.work_id)=(tw.topic_id,tw.work_id)
       ))""",
    "reader_first_events":
    """WITH events AS (
           SELECT topic.topic_id, discovery.work_id, 'pubmed' AS family, 'topic' AS arrival,
                  run.id AS run_id, run.version,
                  CASE WHEN length(run.finished_at)>=19 THEN datetime(run.finished_at) END AS observed,
                  run.publication_order, NULL AS local_order
           FROM discovery JOIN run ON run.id=discovery.run_id JOIN topic USING(version)
           WHERE run.state='complete'
           UNION ALL
           SELECT topic.topic_id, path.work_id, 'citation',
                  CASE WHEN run.scheduled_at IS NULL THEN 'citation' ELSE 'tracking' END, run.id, run.version,
                  CASE WHEN length(task.finished_at)>=19 THEN datetime(task.finished_at) END,
                  task.publication_order, task.finished_order
           FROM reader_citation_path path JOIN citation_run run ON run.id=path.run_id JOIN topic USING(version)
           LEFT JOIN citation_task task ON (task.run_id,task.seed_id,task.source,task.direction)
                                        = (path.run_id,path.seed_id,path.source,path.direction)
           UNION ALL
           SELECT topic_id,work_id,'selection','recommendation',NULL,NULL,datetime(selected_at),publication_order,NULL
           FROM topic_selection
       ), earliest AS (
           SELECT events.*, count(observed) OVER membership=count(*) OVER membership AS timed,
                     min(observed) OVER membership AS first_at FROM events
           JOIN reader_topic_work USING(topic_id,work_id)
           WINDOW membership AS (PARTITION BY topic_id,work_id)
       ), order_evidence AS (
           SELECT *, min(local_order) OVER channel AS first_local_order,
                     min(publication_order) OVER membership AS first_publication
           FROM earliest WHERE timed AND observed=first_at
           WINDOW channel AS (PARTITION BY topic_id,work_id,family),
                  membership AS (PARTITION BY topic_id,work_id)
       ), possible AS (
           SELECT order_evidence.*, tw.first_topic_run,
                  max(family='pubmed' AND run_id IS tw.first_topic_run AND NOT tw.observation_unknown
                      AND NOT EXISTS (SELECT 1 FROM work_alias WHERE work_id=tw.work_id))
                  OVER (PARTITION BY topic_id,work_id) AS captured_pubmed
           FROM order_evidence JOIN topic_work tw USING(topic_id,work_id)
           WHERE (local_order IS NULL OR local_order=first_local_order)
             AND (publication_order IS NULL OR publication_order=first_publication)
       )
       SELECT topic_id,work_id,arrival,run_id,version,observed FROM possible
       WHERE family!='pubmed' OR NOT captured_pubmed OR run_id=first_topic_run""",
    "reader_intake":
    """
       SELECT topic_id,work_id,min(observed) AS observed,
              CASE WHEN count(DISTINCT arrival)=1 THEN min(arrival) END AS arrival,
              CASE WHEN count(DISTINCT arrival)=1 AND count(DISTINCT run_id)=1 THEN min(run_id) END AS run_id,
              CASE WHEN count(DISTINCT arrival)=1 AND count(DISTINCT version)=1 THEN min(version) END AS version
       FROM reader_first_events GROUP BY topic_id,work_id""",
}


def recover_citation_evidence(db, *, retain_pending=False):
    """Rebuild reader evidence while retaining the original owner records."""
    # v27 persisted negative evidence is itself a surviving observation.
    # Missing staging cannot turn it into a positive or an absent (implicitly
    # trusted for PMID/DOI) flag. A pending source's current state cannot be
    # inferred from older compatible hits if the later dispute was lost.
    pending = set(map(tuple, db.execute(
        "SELECT kind,value FROM citation_identifier_evidence WHERE NOT confirmed"
    ))) if retain_pending else set()
    pending_sources = {value for kind, value in pending if kind == "source"}
    prior_confirmed = {tuple(row) for row in db.execute(
        "SELECT run_id,seed_id,source,direction,work_id FROM citation_path WHERE confirmed"
    )} if retain_pending else set()
    db.execute("DELETE FROM citation_identifier_evidence")
    paths = defaultdict(set)
    for path in db.execute("SELECT run_id,seed_id,source,direction,work_id FROM citation_path"):
        paths[task_key(path)].add(path["work_id"])

    identifiers = {(row["kind"], row["value"]): row["work_id"] for row in db.execute("SELECT * FROM identifier")}
    aliases = {row[0] for row in db.execute("SELECT DISTINCT work_id FROM work_alias")}
    pubmed = defaultdict(list)
    for work_id, observed, order in db.execute(
        """SELECT discovery.work_id,CASE WHEN length(run.finished_at)>=19 THEN datetime(run.finished_at) END,
                  run.publication_order
           FROM discovery JOIN run ON run.id=discovery.run_id WHERE run.state='complete'"""
    ):
        pubmed[work_id].append((observed, order))

    tasks = list(db.execute(
        """SELECT run_id,seed_id,source,direction,state,finished_order,publication_order,
                  CASE WHEN length(finished_at)>=19 THEN datetime(finished_at) END AS observed
           FROM citation_task
           ORDER BY finished_order IS NOT NULL,
                    CASE WHEN finished_order IS NULL THEN datetime(finished_at) ELSE finished_order END"""
    ))
    finished = {task_key(task) for task in tasks if task["state"] in FINISHED_TASKS}
    conflicts = defaultdict(set)
    for run_id, work_a, work_b in db.execute("SELECT run_id,work_a,work_b FROM identity_conflict"):
        conflicts[run_id].add((work_a, work_b))

    staged = defaultdict(list)
    for row in db.execute("""SELECT run_id,seed_id,source,direction,source_key,pmid,doi FROM citation_staging
                             ORDER BY run_id,seed_id,source,direction,source_key"""):
        key = task_key(row)
        source = f'{row["source"]}:{row["source_key"]}'
        work_id = identifiers.get(("source", source))
        if key not in finished or work_id not in paths.get(key, ()):
            continue
        reported = {(kind, row[kind]) for kind in ("pmid", "doi") if row[kind]}
        matching = {pair for pair in reported if identifiers.get(pair) == work_id}
        compatible = reported == matching
        if not compatible:
            involved = ({identifiers.get(pair) for pair in reported} | {work_id}) & paths[key]
            conflicts[row["run_id"]] = {(a, b) for a, b in conflicts[row["run_id"]]
                                       if a not in involved or b not in involved}
        staged[key].append((source, work_id, matching, compatible))

    # A run-level conflict without its original staged keys cannot certify a
    # specific association. An alias no longer has its original memberships,
    # metadata or bindings to split when the surviving merge evidence is unsafe.
    unknown_conflicts = {run_id: {work_id for pair in pairs for work_id in pair}
                         for run_id, pairs in conflicts.items()}
    merge_review = aliases & {work_id for group in unknown_conflicts.values() for work_id in group}
    sources = {}
    source_anchors = defaultdict(set)
    paired_stable = set()
    trusted_stable = set()
    disputed_stable = {pair for pair in pending if pair[0] != "source"}
    verified_paths = set()

    def order_key(task):
        return task["finished_order"], task["observed"] if task["finished_order"] is None else None

    batches = [[task for task in batch if task_key(task) in staged]
               for _, batch in groupby(tasks, order_key)]
    # A current negative flag is not evidence that a source was always
    # disputed. Reconstruct earlier confirmed sightings when the surviving
    # staging proves a strictly later disagreement. Without that time bound,
    # retain the conservative treatment of missing history.
    last_dispute = {
        source: (index, task) for index, group in enumerate(batches) for task in group
        for source, _, _, compatible in staged[task_key(task)]
        if source in pending_sources and not compatible
    }

    def historical_confirmation(index, source, task, work_id):
        later = last_dispute.get(source)
        if not later or index >= later[0] or (*task_key(task), work_id) not in prior_confirmed:
            return False
        dispute = later[1]
        if task["finished_order"] is not None and dispute["finished_order"] is not None:
            return task["finished_order"] < dispute["finished_order"]
        # The legacy group ordering puts missing task orders first, but
        # that sorting convention alone cannot prove historical precedence.
        return bool(task["observed"] and dispute["observed"] and task["observed"] < dispute["observed"])

    for index, group in enumerate(batches):
        unordered = len(group) > 1
        concurrent_disputes = set()
        group_confirmed = set()
        if unordered:
            # Independent evidence must predate an unordered group. Do not
            # let table order propagate an unverified key or its identifiers.
            observations = [entry for task in group for entry in staged[task_key(task)]]
            concurrent_disputes = {
                source for task in group for source, work_id, _, compatible in staged[task_key(task)]
                if not compatible or work_id in unknown_conflicts.get(task["run_id"], ())
            }
            prior_sources = {source: sources.get(source) for source, *_ in observations}
            prior_stable = {pair for _, _, matching, _ in observations
                            for pair in matching if pair in trusted_stable}
            prior_provisional = {
                pair for task in group for source, work_id, matching, _ in staged[task_key(task)]
                for pair in matching
                if pair in disputed_stable or (pair not in prior_stable and (
                    source in concurrent_disputes or prior_sources[source] is False
                    or (source in pending_sources and not historical_confirmation(index, source, task, work_id))))
            }
            prior_anchors = {source: source_anchors[source].copy() for source, work_id, _, _ in observations
                             if work_id in aliases}
            prior_pairs = {work_id for _, work_id, _, _ in observations if work_id in paired_stable}

        for task in group:
            key = task_key(task)
            stamp, publication = task["observed"], task["publication_order"]
            for source, work_id, matching, compatible in staged[key]:
                if not compatible:
                    sources[source] = False
                    continue
                if not stamp and task["finished_order"] is None:
                    sources[source] = False
                    disputed_stable.update(matching - trusted_stable)
                    continue
                known_source = sources.get(source)
                stable_before = trusted_stable
                if unordered:
                    stable_before = prior_stable
                    known_source = False if source in concurrent_disputes else prior_sources[source]
                historically_confirmed = historical_confirmation(index, source, task, work_id)
                if ((source in pending_sources and not historically_confirmed)
                        or work_id in unknown_conflicts.get(task["run_id"], ())):
                    known_source = False
                pmid = {pair for pair in matching if pair[0] == "pmid"}
                pmid_seen = pmid and stamp and any(
                    when and (when < stamp or (when == stamp and order is not None
                                               and publication is not None and order < publication))
                    for when, order in pubmed.get(work_id, ())
                )
                independently_seen = matching & stable_before
                if pmid_seen:
                    independently_seen |= pmid
                provisional = matching & (prior_provisional if unordered else disputed_stable)

                if work_id in aliases and matching:
                    anchored = prior_anchors[source] if unordered else source_anchors[source]
                    known_pair = bool(anchored) and work_id in (prior_pairs if unordered else paired_stable)
                    disputed_bridge = known_source is False
                    provisional_bridge = bool(provisional and independently_seen)
                    if (disputed_bridge or provisional_bridge) and not (matching <= anchored or known_pair):
                        merge_review.add(work_id)

                if not independently_seen and (known_source is False or (not known_source and provisional)):
                    # Preserve a previously confirmed sighting that did not
                    # report pending identifiers, but never use it to clear
                    # the current pending flag or to certify new identifiers.
                    if (source in pending_sources and not (matching & pending)
                            and (*key, work_id) in prior_confirmed
                            and work_id not in unknown_conflicts.get(task["run_id"], ())):
                        verified_paths.add((*key, work_id))
                        continue
                    # Older writers could copy identifiers through a disputed key.
                    sources[source] = False
                    disputed_stable.update(matching - trusted_stable)
                    continue
                if source not in pending_sources or historically_confirmed:
                    sources[source] = True
                    group_confirmed.add(source)
                if matching:
                    trusted_stable.update(matching)
                    disputed_stable.difference_update(matching)
                    if work_id in aliases:
                        source_anchors[source].update(matching)
                        if len(matching) == 2:
                            paired_stable.add(work_id)
                verified_paths.add((*key, work_id))
        if unordered:
            for source in group_confirmed | concurrent_disputes:
                sources[source] = source not in concurrent_disputes

    # A PubMed hit independently corroborates its exact PMID. Its old DOI
    # payload was discarded and cannot establish when a DOI was first known.
    disputed_stable = {(kind, value) for kind, value in disputed_stable
                       if kind != "pmid" or identifiers[kind, value] not in pubmed}
    merge_review.update(aliases.intersection(identifiers[pair] for pair in disputed_stable))
    db.executemany("UPDATE work SET reader_merge_review=1 WHERE id=?", ((work_id,) for work_id in merge_review))
    db.execute("UPDATE citation_path SET confirmed=0")
    db.executemany(
        """UPDATE citation_path SET confirmed=1
           WHERE (run_id,seed_id,source,direction,work_id)=(?,?,?,?,?)""",
        verified_paths,
    )
    # Historical confirmation cannot clear a negative flag that survived v27.
    # Only a new independent publication may restore current source trust.
    sources.update(dict.fromkeys(pending_sources, False))
    db.executemany("INSERT INTO citation_identifier_evidence VALUES (?,?,?)",
                   [("source", source, confirmed) for source, confirmed in sources.items()]
                   + [(kind, value, 0) for kind, value in disputed_stable])
