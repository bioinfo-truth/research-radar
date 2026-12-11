"""Subscription storage shared by monitoring and the inbox's work merges."""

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
    """CREATE TABLE IF NOT EXISTS monitor_run_item (
        run_id INTEGER NOT NULL REFERENCES monitor_run,
        item_id INTEGER NOT NULL REFERENCES monitor_item,
        reason TEXT NOT NULL,
        payload TEXT NOT NULL,
        PRIMARY KEY(run_id,item_id)
    )""",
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
    "monitor_assessment": {"exclusion_reason": "TEXT NOT NULL DEFAULT ''"},
    "monitor_run_item": {"exclusion_reason": "TEXT NOT NULL DEFAULT ''"},
}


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
