"""Subscription storage shared by monitoring and the inbox's work merges."""

import json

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
    "discovery_recommendation": {"first_match_id": "INTEGER REFERENCES monitor_assessment_snapshot"},
}


def migrate_observation_history(db):
    # Old source names are recoverable only while the recorded revision is still current.
    db.execute("""UPDATE monitor_run SET source_name=(SELECT name FROM monitor_source
                   WHERE id=monitor_run.source_id AND revision=monitor_run.source_revision)""")
    db.execute("""UPDATE monitor_item SET first_run_id=(SELECT r.id FROM monitor_run_item ri
                   JOIN monitor_run r ON r.id=ri.run_id WHERE ri.item_id=monitor_item.id
                     AND r.state='succeeded' AND r.finished_at IS NOT NULL
                   ORDER BY r.finished_at,r.id LIMIT 1)""")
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
    sql = """SELECT ri.*,r.profile_version,r.source_name,r.source_revision FROM monitor_run_item ri
             JOIN monitor_run r ON r.id=ri.run_id WHERE r.state='succeeded'
             ORDER BY r.finished_at,r.id,ri.item_id"""
    inputs = {}
    for row in db.execute(sql):
        payload = json.loads(row["payload"])
        known = inputs.setdefault(row["item_id"], {})
        # Older checks assessed the merged input, keeping the last nonempty field.
        for field in ("title", "summary"):
            if field in payload and (payload[field] or field not in known):
                known[field] = payload[field]
        yield row, (row["reason"], row["exclusion_reason"], known.get("title"), known.get("summary"),
                    row["source_name"], row["source_revision"])


FIRST_MATCH_RUNS = """SELECT dr.id AS recommendation_id,ri.snapshot_id FROM discovery_recommendation dr
    JOIN monitor_item i ON i.id=dr.first_item_id
    JOIN monitor_run_item ri ON ri.item_id=i.id
    JOIN monitor_run r ON r.id=ri.run_id AND r.profile_version=dr.first_profile
    WHERE r.state='succeeded' AND ri.reason=dr.first_reason AND ri.exclusion_reason=''
      AND r.started_at<=dr.first_found_at AND dr.first_found_at<datetime(r.finished_at,'+1 second')
      AND (i.first_run_id=r.id OR EXISTS (
          SELECT 1 FROM monitor_run_item earlier JOIN monitor_run prior ON prior.id=earlier.run_id
          WHERE earlier.item_id=i.id AND prior.profile_version=dr.first_profile AND prior.state='succeeded'
            AND (prior.finished_at,prior.id)<(r.finished_at,r.id)))"""


def restore_run_assessments(db):
    """Recover legacy window judgments without using mutable item or source metadata."""
    previous = {}
    latest = {}
    for row, evidence in run_assessment_evidence(db):
        key = (row["item_id"], row["profile_version"])
        snapshot = row["snapshot_id"]
        if snapshot is None:
            saved = previous.get(key)
            if saved is not None and saved[0] == evidence:
                snapshot = saved[1]
            else:
                snapshot = db.execute("""INSERT INTO monitor_assessment_snapshot
                    (item_id,profile_version,reason,exclusion_reason,title,summary,source_name,source_revision,evaluated_at)
                    VALUES (?,?,?,?,?,?,?,?,NULL)""", (*key, *evidence)).lastrowid
            db.execute("UPDATE monitor_run_item SET snapshot_id=? WHERE run_id=? AND item_id=?",
                       (snapshot, row["run_id"], row["item_id"]))
            previous[key] = (evidence, snapshot)
        else:
            previous.pop(key, None)
        latest[key] = (evidence, snapshot)

    partials = db.execute("""SELECT a.* FROM monitor_assessment a
        JOIN monitor_assessment_snapshot s ON s.id=a.snapshot_id
        WHERE s.source_revision IS NULL AND s.title IS NULL AND s.summary IS NULL
          AND s.source_name IS NULL AND s.evaluated_at IS NULL""").fetchall()
    for row in partials:
        key = (row["item_id"], row["profile_version"])
        outcome = latest.get(key)
        if outcome is None or outcome[0][:2] != (row["reason"], row["exclusion_reason"]):
            continue
        db.execute("UPDATE monitor_assessment SET snapshot_id=? WHERE item_id=? AND profile_version=?",
                   (outcome[1], *key))
        db.execute("""DELETE FROM monitor_assessment_snapshot WHERE id=?
            AND NOT EXISTS (SELECT 1 FROM discovery_recommendation WHERE first_match_id=?)
            AND NOT EXISTS (SELECT 1 FROM monitor_run_item WHERE snapshot_id=?)""", (row["snapshot_id"],) * 3)

    # A first assessment may instead come from a profile change with no legacy
    # run receipt. Only point to an evidenced run when it uniquely fits.
    db.execute(f"""WITH candidates AS ({FIRST_MATCH_RUNS})
        UPDATE discovery_recommendation AS dr SET first_match_id=(
            SELECT min(snapshot_id) FROM candidates WHERE recommendation_id=dr.id
            HAVING count(DISTINCT snapshot_id)=1)
        WHERE first_match_id IS NULL""")


# An inferred attachment needs a shared identifier on the first observation and
# compatible identifiers throughout the archived history of this source record.
COMPATIBLE_OBSERVATION = """json_extract(i.payload,'$.kind')='paper'
    AND ((:doi!='' AND json_extract(i.payload,'$.doi')=:doi)
      OR (:pmid!='' AND json_extract(i.payload,'$.pmid')=:pmid))
    AND coalesce(nullif(json_extract(i.payload,'$.doi'),''),:doi)=:doi
    AND coalesce(nullif(json_extract(i.payload,'$.pmid'),''),:pmid)=:pmid
    AND EXISTS (SELECT 1 FROM monitor_run_item first WHERE first.run_id=i.first_run_id AND first.item_id=i.id
        AND ((:doi!='' AND json_extract(first.payload,'$.doi')=:doi)
          OR (:pmid!='' AND json_extract(first.payload,'$.pmid')=:pmid)))
    AND NOT EXISTS (SELECT 1 FROM monitor_run_item prior WHERE prior.item_id=i.id
        AND (coalesce(nullif(json_extract(prior.payload,'$.doi'),''),:doi)!=:doi
          OR coalesce(nullif(json_extract(prior.payload,'$.pmid'),''),:pmid)!=:pmid))"""

DIRECT_OBSERVATION = """i.id=:first_item OR EXISTS (SELECT 1 FROM identifier
    WHERE kind='source' AND value='subscription:' || i.source_id || ':' || i.external_id)"""


def observation_identity(db, work_id):
    rec = db.execute("SELECT id,first_item_id FROM discovery_recommendation WHERE work_id=?", (work_id,)).fetchone()
    if rec is None:
        return None
    ids = dict(db.execute("SELECT kind,value FROM identifier WHERE work_id=? AND kind IN ('doi','pmid')", (work_id,)))
    return dict(rec=rec["id"], first_item=rec["first_item_id"], doi=ids.get("doi", ""), pmid=ids.get("pmid", ""))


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
            WHERE i.recommendation_id=:rec AND NOT ({DIRECT_OBSERVATION})
              AND NOT coalesce(({COMPATIBLE_OBSERVATION}),0)""", identity)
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
