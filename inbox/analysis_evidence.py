"""Freeze a topic's included bibliography and the evidence for its analysis."""

import json

from .store import CLASSIFICATION_FIELDS, CLASSIFICATION_JOIN, zotero_binding


def freeze_input(db, store, library=None):
    """Read one topic in the caller's transaction, including previous topic revisions."""
    topic = store.topic(db)
    if topic is None:
        raise LookupError("课题尚未配置。")
    scope = {"topic": store.topic_id, "library": library}
    # Use the same membership boundary as the inbox. A membership without a
    # verified discovery can still be part of the owner's historical input.
    members = f"""SELECT work_id, decision, reading_conflict FROM {store._memberships}
                  WHERE topic_id=:topic AND decision='included'"""
    works = {}
    for row in db.execute(f"""
        SELECT work.id AS work_id, work.title, work.journal, work.date, work.date_basis,
               work.identity, work.reader_merge_review, work.publication_types,
               tw.decision, tw.reading_conflict, {CLASSIFICATION_FIELDS}
        FROM ({members}) tw JOIN work ON work.id=tw.work_id
        {CLASSIFICATION_JOIN}
        ORDER BY work.id
    """, scope):
        paper = dict(row)
        paper.update(tags=json.loads(row["tags"]), publication_types=json.loads(row["publication_types"]),
                     reading_conflict=bool(row["reading_conflict"]), reader_merge_review=bool(row["reader_merge_review"]),
                     pmid=None, doi=None,
                     discoveries=[], zotero=None)
        works[row["work_id"]] = paper

    provisional = set()
    for row in db.execute(f"""
        SELECT id.work_id, id.kind, id.value, evidence.confirmed
        FROM ({members}) tw JOIN identifier id USING(work_id)
        LEFT JOIN citation_identifier_evidence evidence USING(kind,value)
        WHERE id.kind IN ('pmid','doi')
    """, scope):
        if row["confirmed"] == 0:
            provisional.add(row["work_id"])
        else:
            works[row["work_id"]][row["kind"]] = row["value"]

    # Each table supplies its own provenance. In particular, the topic of a
    # shared work does not establish the topic of a PubMed or citation run.
    for query in (
        f"""SELECT d.work_id, 'pubmed' AS source, d.run_id, run.version, run.kind, run.start, run.end
            FROM discovery d JOIN run ON run.id=d.run_id JOIN topic USING(version)
            JOIN ({members}) tw ON tw.work_id=d.work_id
            WHERE topic.topic_id=:topic AND run.state='complete'
            ORDER BY d.work_id,d.run_id""",
        f"""SELECT path.work_id, path.source, path.run_id, run.version, path.seed_id, path.direction,
                   seed.pmid AS seed_pmid, seed.doi AS seed_doi, seed.title AS seed_title
            FROM citation_path path JOIN citation_run run ON run.id=path.run_id JOIN topic USING(version)
            JOIN seed ON seed.id=path.seed_id AND seed.version=run.version
            JOIN ({members}) tw ON tw.work_id=path.work_id
            WHERE topic.topic_id=:topic AND path.confirmed
            ORDER BY path.work_id,path.source,path.run_id,path.seed_id,path.direction""",
        f"""SELECT s.work_id, 'recommendation' AS source, s.selected_at
            FROM topic_selection s JOIN ({members}) tw ON tw.work_id=s.work_id
            WHERE s.topic_id=:topic ORDER BY s.work_id""",
    ):
        for row in db.execute(query, scope):
            discovery = dict(row)
            works[discovery.pop("work_id")]["discoveries"].append(discovery)

    if library:
        for row in db.execute(f"""
            SELECT z.work_id, z.state, z.pmid, z.doi, z.item_key, z.attachment_key, z.conflicting_key
            FROM zotero_sync z JOIN ({members}) tw ON tw.work_id=z.work_id
            WHERE z.library=:library AND NOT tw.reading_conflict
        """, scope):
            paper = works[row["work_id"]]
            if paper["reader_merge_review"] or row["work_id"] in provisional:
                continue
            binding = dict(paper, zotero=row, shared_included=True)
            if zotero_binding(binding):
                attachment = row["attachment_key"] if zotero_binding(binding, pdf=True) else None
                paper["zotero"] = {"library": library, "item_key": row["item_key"], "attachment_key": attachment}

    return {"schema": 1, "topic_id": store.topic_id, "topic_name": topic["name"], "topic_version": topic["version"],
            "works": list(works.values())}


def group_keys(work, mode):
    """Count a canonical work at most once in each (dimension, value) group."""
    if mode == "type":
        tags = sorted(set(work["tags"])) or ["unknown"]
        return [("type", work["literature_type"] or "unclassified")] + [("tag", tag) for tag in tags]
    if mode == "source":
        sources = sorted({path["source"] for path in work["discoveries"]})
        return [("source", source) for source in sources or ["unknown"]]
    raise ValueError("分析方式须为 type 或 source。")
