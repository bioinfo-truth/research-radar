"""Subscription storage shared by monitoring and the inbox's work merges."""

import json
import re

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS research_profile (
        version INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        rules TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS monitor_source (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL CHECK (kind IN ('journal','wechat')),
        name TEXT NOT NULL,
        locator TEXT NOT NULL,
        enabled INTEGER NOT NULL CHECK (enabled IN (0,1)),
        revision INTEGER NOT NULL,
        initial_start TEXT NOT NULL,
        watermark TEXT,
        UNIQUE(kind,locator)
    )""",
    """CREATE TABLE IF NOT EXISTS monitor_run (
        id INTEGER PRIMARY KEY,
        source_id TEXT NOT NULL REFERENCES monitor_source,
        source_revision INTEGER NOT NULL,
        profile_version INTEGER NOT NULL REFERENCES research_profile,
        start TEXT NOT NULL,
        end TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('running','succeeded','failed','superseded')),
        checked INTEGER,
        matched INTEGER,
        error TEXT,
        started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        finished_at TEXT
    )""",
    """CREATE INDEX IF NOT EXISTS monitor_run_source ON monitor_run(source_id,id DESC)""",
    """CREATE TABLE IF NOT EXISTS discovery_recommendation (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        work_id INTEGER UNIQUE REFERENCES work,
        first_item_id INTEGER NOT NULL REFERENCES monitor_item,
        first_profile INTEGER NOT NULL REFERENCES research_profile,
        first_reason TEXT NOT NULL,
        first_found_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS monitor_item (
        id INTEGER PRIMARY KEY,
        source_id TEXT NOT NULL REFERENCES monitor_source,
        external_id TEXT NOT NULL,
        payload TEXT NOT NULL,
        recommendation_id INTEGER REFERENCES discovery_recommendation,
        UNIQUE(source_id,external_id)
    )""",
    """CREATE INDEX IF NOT EXISTS monitor_item_recommendation ON monitor_item(recommendation_id)""",
    """CREATE TABLE IF NOT EXISTS monitor_assessment (
        item_id INTEGER NOT NULL REFERENCES monitor_item,
        profile_version INTEGER NOT NULL REFERENCES research_profile,
        reason TEXT NOT NULL,
        PRIMARY KEY(item_id,profile_version)
    )""",
    """CREATE INDEX IF NOT EXISTS monitor_assessment_version ON monitor_assessment(profile_version,item_id)""",
    """CREATE TABLE IF NOT EXISTS monitor_assessment_snapshot (
        id INTEGER PRIMARY KEY,
        item_id INTEGER NOT NULL REFERENCES monitor_item,
        profile_version INTEGER NOT NULL REFERENCES research_profile,
        reason TEXT NOT NULL,
        exclusion_reason TEXT NOT NULL,
        title TEXT,
        summary TEXT,
        source_name TEXT,
        source_revision INTEGER,
        evaluated_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE INDEX IF NOT EXISTS monitor_assessment_snapshots
        ON monitor_assessment_snapshot(item_id,profile_version,id)""",
    """CREATE INDEX IF NOT EXISTS monitor_assessment_snapshot_profile
        ON monitor_assessment_snapshot(profile_version,id)""",
    """CREATE TABLE IF NOT EXISTS monitor_run_item (
        run_id INTEGER NOT NULL REFERENCES monitor_run,
        item_id INTEGER NOT NULL REFERENCES monitor_item,
        reason TEXT NOT NULL,
        payload TEXT NOT NULL,
        PRIMARY KEY(run_id,item_id)
    )""",
    """CREATE INDEX IF NOT EXISTS monitor_run_item_observation ON monitor_run_item(item_id,run_id)""",
    """CREATE INDEX IF NOT EXISTS monitor_item_doi ON monitor_item(json_extract(payload,'$.doi'))""",
    """CREATE INDEX IF NOT EXISTS monitor_item_pmid ON monitor_item(json_extract(payload,'$.pmid'))""",
    """CREATE INDEX IF NOT EXISTS monitor_succeeded_window ON monitor_run(source_id,start,end)
        WHERE state='succeeded'""",
    """CREATE TABLE IF NOT EXISTS discovery_action (
        id INTEGER PRIMARY KEY,
        recommendation_id INTEGER NOT NULL REFERENCES discovery_recommendation,
        action TEXT NOT NULL CHECK (action IN ('retain','remove','restore','select')),
        topic_id INTEGER,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE INDEX IF NOT EXISTS discovery_action_rec ON discovery_action(recommendation_id,id)""",
    """CREATE TABLE IF NOT EXISTS topic_selection (
        topic_id INTEGER NOT NULL,
        work_id INTEGER NOT NULL REFERENCES work,
        selected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(topic_id,work_id)
    )""",
)

ADDITIONS = {
    "research_profile": {"exclusions": "TEXT NOT NULL DEFAULT '[]'"},
    "monitor_run": {"source_name": "TEXT"},
    "monitor_item": {"first_run_id": "INTEGER REFERENCES monitor_run", "received_at": "TEXT"},
    "monitor_assessment": {"exclusion_reason": "TEXT NOT NULL DEFAULT ''",
                           "snapshot_id": "INTEGER REFERENCES monitor_assessment_snapshot"},
    "monitor_run_item": {"exclusion_reason": "TEXT NOT NULL DEFAULT ''",
                         "snapshot_id": "INTEGER REFERENCES monitor_assessment_snapshot"},
    "discovery_recommendation": {
        "first_match_id": "INTEGER REFERENCES monitor_assessment_snapshot",
        "first_match_origin": "TEXT CHECK (first_match_origin IN ('profile','window'))",
        "first_match_run_id": "INTEGER REFERENCES monitor_run",
    },
}


def migrate_observation_history(db):
    # Old source names are recoverable only while the recorded revision is still current.
    db.execute("""UPDATE monitor_run SET source_name=(SELECT name FROM monitor_source
                   WHERE id=monitor_run.source_id AND revision=monitor_run.source_revision)""")
    db.execute("""UPDATE monitor_item SET first_run_id=(SELECT r.id FROM monitor_run_item ri
                   JOIN monitor_run r ON r.id=ri.run_id WHERE ri.item_id=monitor_item.id
                     AND r.source_id=monitor_item.source_id AND r.state='succeeded' AND r.finished_at IS NOT NULL
                   ORDER BY r.start,r.end,r.id LIMIT 1)""")
    db.execute("""UPDATE monitor_item SET received_at=(SELECT finished_at FROM monitor_run
                   WHERE id=monitor_item.first_run_id)""")
    # The old projection could be overwritten within the same version. Keep its
    # reasons, but leave the effective inputs and evaluation time unknown.
    db.execute("""INSERT INTO monitor_assessment_snapshot(item_id,profile_version,reason,exclusion_reason,evaluated_at)
                   SELECT item_id,profile_version,reason,exclusion_reason,NULL FROM monitor_assessment
                   ORDER BY item_id,profile_version""")
    db.execute("""UPDATE monitor_assessment SET snapshot_id=(SELECT id FROM monitor_assessment_snapshot s
                   WHERE s.item_id=monitor_assessment.item_id AND s.profile_version=monitor_assessment.profile_version)""")


def run_assessment_evidence(db):
    """Read the assessment inputs recoverable from successful, immutable receipts."""
    sql = """SELECT ri.*,r.profile_version,r.source_name,r.source_revision,i.first_run_id,
                    s.title AS saved_title,s.summary AS saved_summary,s.evaluated_at
             FROM monitor_run_item ri
             JOIN monitor_run r ON r.id=ri.run_id
             JOIN monitor_item i ON i.id=ri.item_id
             LEFT JOIN monitor_assessment_snapshot s ON s.id=ri.snapshot_id
             WHERE r.state='succeeded'
             ORDER BY r.source_id,r.start,r.end,r.id,ri.item_id"""
    inputs = {}
    for row in db.execute(sql):
        payload = json.loads(row["payload"])
        known = inputs.setdefault(row["item_id"], {})
        # An omitted field breaks the chain of evidence. An explicit empty
        # string preserves the preceding value under the legacy merge rule.
        for field in ("title", "summary"):
            value = payload.get(field)
            if row["evaluated_at"] is not None:
                known[field] = row[f"saved_{field}"]
            elif value != "" or row["run_id"] == row["first_run_id"]:
                known[field] = value
        yield row, (row["reason"], row["exclusion_reason"], known.get("title"), known.get("summary"),
                    row["source_name"], row["source_revision"])


def profile_reason(sample, rules):
    reasons = []
    for rule in rules:
        if all(re.search(
                (r"(?<![a-z0-9])" if term[0].isascii() and term[0].isalnum() else "")
                + re.escape(term)
                + (r"(?![a-z0-9])" if term[-1].isascii() and term[-1].isalnum() else ""),
                sample) for term in rule["all"]):
            reasons.append(f"{rule['reason']}（{' + '.join(rule['all'])}）")
    return "；".join(reasons)


def first_match_evidence(db, rec):
    """Recover causality from serialized publications and the inputs at profile save."""
    runs = db.execute("""SELECT r.id,r.start,r.profile_version,r.source_revision,r.source_name,r.started_at,r.finished_at,
                ri.snapshot_id,ri.reason,ri.exclusion_reason,ri.payload,s.title,s.summary,
                ? BETWEEN substr(r.started_at,1,19) AND substr(r.finished_at,1,19) AS fits
            FROM monitor_run_item ri JOIN monitor_run r ON r.id=ri.run_id
            LEFT JOIN monitor_assessment_snapshot s ON s.id=ri.snapshot_id
            WHERE ri.item_id=? AND r.state='succeeded' AND r.source_id=?
            ORDER BY r.start,r.end,r.id""",
        (rec["first_found_at"][:19], rec["first_item_id"], rec["source_id"])).fetchall()
    if not runs or runs[0]["id"] != rec["first_run_id"] or len({r["start"] for r in runs}) != len(runs):
        return None
    version = rec["first_profile"]
    prior = [run for run in runs if run["profile_version"] < version]
    identifiers = dict(db.execute(
        "SELECT kind,value FROM identifier WHERE work_id=? AND kind IN ('doi','pmid')", (rec["work_id"],)))

    def has_work_support(history):
        if rec["work_id"] is None:
            return all(json.loads(row["payload"]).get("kind") == "post" for row in history)
        observed = [json.loads(row["payload"]) for row in history]
        values = {(key, row[key]) for row in observed for key in ("doi", "pmid") if row.get(key)}
        return bool(values) and all(identifiers.get(key) == value for key, value in values)

    if prior:
        last = prior[-1]
        if last["title"] is None or last["summary"] is None:
            return None
        sample = " ".join(f"{last['title']} {last['summary']}".casefold().split())
        reason = profile_reason(sample, json.loads(rec["rules"]))
        exclusion = profile_reason(sample, json.loads(rec["exclusions"]))
        if reason and not exclusion:
            # The profile write evaluates the prior input before a check can
            # publish under this version. It can span several clock ticks.
            following = next((run for run in runs if run["profile_version"] >= version), None)
            found = rec["first_found_at"][:19]
            if (reason != rec["first_reason"] or not has_work_support(prior)
                    or not rec["created_at"] or found < rec["created_at"][:19]
                    or not last["finished_at"] or found < last["finished_at"][:19]
                    or (following and (not following["started_at"] or found > following["started_at"][:19]))):
                return None
            upper_revision = following["source_revision"] if following else rec["current_revision"]
            revision = last["source_revision"] if last["source_revision"] == upper_revision else None
            name = ((last["source_name"] or (following["source_name"] if following else rec["current_name"]))
                    if revision is not None else None)
            evidence = (rec["first_item_id"], version, reason, exclusion,
                        last["title"], last["summary"], name, revision)
            return "profile", None, None, evidence
    elif rec["assessed_before_profile"]:
        return None

    # The watermark serializes successful windows even when their timestamps
    # tie. A later matching receipt cannot displace the first matching window.
    for index, run in enumerate(runs):
        if run["profile_version"] == version and run["reason"] and not run["exclusion_reason"]:
            if (run["fits"] and run["reason"] == rec["first_reason"] and run["snapshot_id"] is not None
                    and has_work_support(runs[:index + 1])):
                return "window", run["id"], run["snapshot_id"], None
            return None
    return None


def recommendation_match_evidence(db):
    return db.execute("""SELECT dr.*,i.first_run_id,i.source_id,p.rules,p.exclusions,p.created_at,s.evaluated_at,
                src.revision AS current_revision,src.name AS current_name,
                EXISTS (SELECT 1 FROM monitor_assessment WHERE item_id=i.id AND profile_version<dr.first_profile)
                    AS assessed_before_profile
            FROM discovery_recommendation dr JOIN monitor_item i ON i.id=dr.first_item_id
            JOIN research_profile p ON p.version=dr.first_profile
            JOIN monitor_source src ON src.id=i.source_id
            LEFT JOIN monitor_assessment_snapshot s ON s.id=dr.first_match_id""")


def match_origin(db, rec, *, keep_captured_origin=False):
    """Keep directly captured snapshots and derive legacy provenance when possible."""
    if keep_captured_origin and rec["evaluated_at"] is not None and rec["first_match_origin"] is not None:
        return rec["first_match_origin"], rec["first_match_run_id"], rec["first_match_id"], None
    evidence = first_match_evidence(db, rec)
    if rec["evaluated_at"] is None:
        return evidence
    if evidence is not None:
        origin, run_id, snapshot, profile_inputs = evidence
        if origin == "window" and snapshot == rec["first_match_id"]:
            return evidence
        if origin == "profile":
            captured = db.execute("SELECT title,summary FROM monitor_assessment_snapshot WHERE id=?",
                                  (rec["first_match_id"],)).fetchone()
            if tuple(captured) == profile_inputs[4:6]:
                return evidence
    return None


def restore_first_matches(db, *, keep_captured_origin):
    for rec in recommendation_match_evidence(db).fetchall():
        snapshot = rec["first_match_id"] if rec["evaluated_at"] is not None else None
        evidence = match_origin(db, rec, keep_captured_origin=keep_captured_origin)
        origin, run_id = None, None
        if evidence is not None:
            origin, run_id, window_snapshot, profile_inputs = evidence
            if snapshot is None and origin == "profile":
                snapshot = db.execute("""INSERT INTO monitor_assessment_snapshot
                     (item_id,profile_version,reason,exclusion_reason,title,summary,source_name,source_revision,evaluated_at)
                     VALUES (?,?,?,?,?,?,?,?,NULL)""", profile_inputs).lastrowid
            elif snapshot is None:
                snapshot = window_snapshot
        db.execute("""UPDATE discovery_recommendation
                      SET first_match_id=?,first_match_origin=?,first_match_run_id=? WHERE id=?""",
                   (snapshot, origin, run_id, rec["id"]))
    # Superseded inferences must not surface again in the assessment history.
    db.execute("""DELETE FROM monitor_assessment_snapshot WHERE evaluated_at IS NULL AND id NOT IN (
                   SELECT snapshot_id FROM monitor_run_item WHERE snapshot_id IS NOT NULL
                   UNION ALL SELECT snapshot_id FROM monitor_assessment WHERE snapshot_id IS NOT NULL
                   UNION ALL SELECT first_match_id FROM discovery_recommendation WHERE first_match_id IS NOT NULL
               )""")


def restore_run_assessments(db):
    """Recover legacy window judgments without using mutable item or source metadata."""
    previous = {}
    latest = {}
    for row, evidence in run_assessment_evidence(db):
        key = (row["item_id"], row["profile_version"])
        old_id = snapshot = row["snapshot_id"]
        if row["evaluated_at"] is not None:
            previous.pop(key, None)
        elif snapshot is None or evidence[2:4] != (row["saved_title"], row["saved_summary"]):
            saved = previous.get(key)
            if saved is not None and saved[0] == evidence:
                snapshot = saved[1]
            else:
                snapshot = db.execute("""INSERT INTO monitor_assessment_snapshot
                    (item_id,profile_version,reason,exclusion_reason,title,summary,source_name,source_revision,evaluated_at)
                    VALUES (?,?,?,?,?,?,?,?,NULL)""", (*key, *evidence)).lastrowid
            db.execute("UPDATE monitor_run_item SET snapshot_id=? WHERE run_id=? AND item_id=?",
                       (snapshot, row["run_id"], row["item_id"]))
        if row["evaluated_at"] is None:
            previous[key] = (evidence, snapshot)
        latest[key] = (evidence, snapshot, old_id)

    inferred = db.execute("""SELECT a.*,s.source_revision IS NULL AND s.title IS NULL AND s.summary IS NULL
                                      AND s.source_name IS NULL AS partial
        FROM monitor_assessment a
        JOIN monitor_assessment_snapshot s ON s.id=a.snapshot_id
        WHERE s.evaluated_at IS NULL""").fetchall()
    for row in inferred:
        key = (row["item_id"], row["profile_version"])
        outcome = latest.get(key)
        if outcome is None or outcome[0][:2] != (row["reason"], row["exclusion_reason"]):
            continue
        _, snapshot, old_id = outcome
        if row["snapshot_id"] != snapshot and (row["partial"] or row["snapshot_id"] == old_id):
            db.execute("UPDATE monitor_assessment SET snapshot_id=? WHERE item_id=? AND profile_version=?",
                       (snapshot, *key))


def identifier_disagreement(payload, doi, pmid):
    """SQL predicate for an assertion that the proposed work cannot support."""
    return f"""(coalesce(nullif(json_extract({payload},'$.doi'),''),{doi})!={doi}
             OR coalesce(nullif(json_extract({payload},'$.pmid'),''),{pmid})!={pmid})"""


# An older receipt may belong to a recommendation even if a later conflict
# detached the item. Use its source alias, then check the history up to that day.
RECEIPT_RECOMMENDATION = """
    LEFT JOIN identifier src ON src.kind='source' AND src.value='subscription:' || i.source_id || ':' || i.external_id
    LEFT JOIN discovery_recommendation rec ON (rec.id=i.recommendation_id OR rec.work_id=src.work_id)
        AND (i.recommendation_id IS NULL OR rec.id=i.recommendation_id)
        AND (src.work_id IS NULL OR rec.work_id=src.work_id)
    LEFT JOIN identifier doi ON doi.kind='doi' AND doi.work_id=rec.work_id
    LEFT JOIN identifier pmid ON pmid.kind='pmid' AND pmid.work_id=rec.work_id"""
RECEIPT_IDENTITY_COMPATIBLE = f"""NOT EXISTS (
    SELECT 1 FROM monitor_run_item prior JOIN monitor_run publication ON publication.id=prior.run_id
    WHERE prior.item_id=i.id AND publication.start<=r.start
      AND publication.source_id=i.source_id AND publication.state='succeeded'
      AND {identifier_disagreement('prior.payload', "coalesce(doi.value,'')", "coalesce(pmid.value,'')")})"""


ID_DISAGREEMENT = identifier_disagreement("i.payload", ":doi", ":pmid")
HISTORICAL_DISAGREEMENT = f"""EXISTS (SELECT 1 FROM monitor_run_item prior
    JOIN monitor_run r ON r.id=prior.run_id
    WHERE prior.item_id=i.id AND r.source_id=i.source_id AND r.state='succeeded'
      AND {identifier_disagreement("prior.payload", ":doi", ":pmid")})"""

# An inferred attachment needs a shared identifier on the first observation and
# compatible identifiers throughout the archived history of this source record.
COMPATIBLE_OBSERVATION = f"""json_extract(i.payload,'$.kind')='paper'
    AND ((:doi!='' AND json_extract(i.payload,'$.doi')=:doi)
      OR (:pmid!='' AND json_extract(i.payload,'$.pmid')=:pmid))
    AND NOT {ID_DISAGREEMENT}
    AND EXISTS (SELECT 1 FROM monitor_run_item first WHERE first.run_id=i.first_run_id AND first.item_id=i.id
        AND ((:doi!='' AND json_extract(first.payload,'$.doi')=:doi)
          OR (:pmid!='' AND json_extract(first.payload,'$.pmid')=:pmid)))
    AND NOT {HISTORICAL_DISAGREEMENT}"""


SUPPORTED_OBSERVATION = f"""(i.id=:first_item OR ({COMPATIBLE_OBSERVATION}) OR (
    EXISTS (SELECT 1 FROM identifier WHERE kind='source' AND work_id=:work
        AND value='subscription:' || i.source_id || ':' || i.external_id)
    AND NOT ({ID_DISAGREEMENT} OR {HISTORICAL_DISAGREEMENT})))"""


def observation_identity(db, work_id):
    rec = db.execute("SELECT id,first_item_id FROM discovery_recommendation WHERE work_id=?", (work_id,)).fetchone()
    if rec is None:
        return None
    ids = dict(db.execute("SELECT kind,value FROM identifier WHERE work_id=? AND kind IN ('doi','pmid')", (work_id,)))
    return dict(rec=rec["id"], first_item=rec["first_item_id"], work=work_id,
                doi=ids.get("doi", ""), pmid=ids.get("pmid", ""))


def link_work_observations(db, work_id):
    """Attach prior unmatched observations supported by resolved identifiers."""
    identity = observation_identity(db, work_id)
    if identity is not None:
        db.execute(f"""UPDATE monitor_item AS i SET recommendation_id=:rec
            WHERE i.recommendation_id IS NULL AND ({COMPATIBLE_OBSERVATION})""", identity)


def restore_observation_links(db):
    works = [row["work_id"] for row in db.execute(
        "SELECT work_id FROM discovery_recommendation WHERE work_id IS NOT NULL ORDER BY id")]
    for work_id in works:
        identity = observation_identity(db, work_id)
        db.execute(f"""UPDATE monitor_item AS i SET recommendation_id=NULL
            WHERE i.recommendation_id=:rec AND NOT coalesce({SUPPORTED_OBSERVATION},0)""", identity)
    for work_id in works:
        link_work_observations(db, work_id)


def merge_work_recommendations(db, target_id, other_id):
    """Retain source observations, original match, and every manual action."""
    main = db.execute("SELECT * FROM discovery_recommendation WHERE work_id=?", (target_id,)).fetchone()
    other = db.execute("SELECT * FROM discovery_recommendation WHERE work_id=?", (other_id,)).fetchone()
    if other is None:
        return
    if main is None:
        db.execute("UPDATE discovery_recommendation SET work_id=? WHERE id=?", (target_id, other["id"]))
        return
    lo, hi = sorted((main, other), key=lambda rec: (rec["first_found_at"], rec["id"]))
    db.execute("UPDATE monitor_item SET recommendation_id=? WHERE recommendation_id=?", (lo["id"], hi["id"]))
    db.execute("UPDATE discovery_action SET recommendation_id=? WHERE recommendation_id=?", (lo["id"], hi["id"]))
    db.execute("DELETE FROM discovery_recommendation WHERE id=?", (hi["id"],))
    db.execute("UPDATE discovery_recommendation SET work_id=? WHERE id=?", (target_id, lo["id"]))

# Publisher directories are point-in-time snapshots, not subscription windows.
# Do not manufacture profile revisions, watermarks or literature recommendations.
SCHEMA += (
    """CREATE TABLE IF NOT EXISTS standard_check (
        id INTEGER PRIMARY KEY,
        source_id TEXT NOT NULL,
        source_url TEXT NOT NULL,
        mode TEXT NOT NULL CHECK (mode IN ('live','replay')),
        state TEXT NOT NULL CHECK (state IN ('running','baseline','unchanged','changed','read_failed','missing_fields','superseded')),
        started_at TEXT NOT NULL,
        finished_at TEXT,
        raw_sha256 TEXT,
        observed TEXT,
        error TEXT,
        change_id INTEGER REFERENCES standard_change
    )""",
    """CREATE INDEX IF NOT EXISTS standard_check_source ON standard_check(source_id,id DESC)""",
    """CREATE TABLE IF NOT EXISTS standard_change (
        id INTEGER PRIMARY KEY,
        source_id TEXT NOT NULL,
        previous TEXT NOT NULL,
        observed TEXT NOT NULL,
        first_check_id INTEGER NOT NULL REFERENCES standard_check,
        UNIQUE(source_id,previous,observed)
    )""",
)
