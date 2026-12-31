"""Topic revisions, seeds, runs, and the SQLite inbox."""

import json
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import contextmanager
from copy import copy
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from .citation_history import CitationHistory, DIRECTIONS, FINISHED_TASKS, SOURCES, seed_direction
from .classification import TYPES, classification_snapshot, infer, validate_tags
from .monitor_schema import ADDITIONS as MONITOR_ADDITIONS, SCHEMA as MONITOR_SCHEMA
from .monitor_schema import (
    link_work_observations, merge_work_recommendations, migrate_observation_history,
    restore_first_matches, restore_observation_links, restore_run_assessments,
)
from .pubmed import BATCH_SIZE, ONE_DAY
from .read_scope import EVIDENCE_TABLE, NEXT_PUBLICATION_ORDER, READER_VIEWS, recover_citation_evidence
from .triage import TIERS, VERSION, rule_triage, screen, triage_payload
from .triage_model import InvalidJudgment, ModelUnavailable
from .zotero_api import ITEM_KEY

FIELDS = ("name", "scope", "criteria", "query", "start", "end")
PUBMED_URL = "https://pubmed.ncbi.nlm.nih.gov/{}/"
TASK_STATES = ("queued", "running", "complete", "empty", "incomplete", "truncated", "failed")
TRACKING_INTERVAL = 24 * 60 * 60
CLASSIFICATION_RULE_SCHEMA = 17
SCHEMA_VERSION = 35

# Compare the exact topic membership, including intervening changes back to
# the same decision and identity merges that keep the original work id.
READING_REVISION = """printf('%d.%d.%d.%d.%d.%s',tw.topic_id,tw.work_id,
    (SELECT max(id) FROM reading_event WHERE topic_id=tw.topic_id AND work_id=tw.work_id),
    (SELECT count(*) FROM work_alias WHERE work_id=tw.work_id),tw.reading_conflict,tw.decision)"""

LEGACY_TOPIC_IDS = (1, 2)
DOI_PATTERN = re.compile(r"10\.\d{4,9}/\S+")
TRIAGE_RECENCY = "r.created_at, r.rowid"
CLASSIFICATION_FIELDS = """cr.id AS classification_revision,
    coalesce(cr.literature_type,work.automatic_type) AS literature_type,
    coalesce(cr.tags,work.automatic_tags) AS tags"""
CLASSIFICATION_JOIN = """LEFT JOIN classification_revision AS cr ON cr.id=(
    SELECT id FROM classification_revision WHERE work_id=work.id ORDER BY id DESC LIMIT 1)"""


def zotero_binding(paper, *, pdf=False):
    """Return an openable saved binding for a work with a resolved inclusion."""
    sync = paper.get("zotero")
    if (not sync or not paper["shared_included"] or paper["identity"] == "review"
            or sync["state"] in ("queued", "paused", "review", "not_found")
            or sync["conflicting_key"] or not ITEM_KEY.fullmatch(sync["item_key"] or "")):
        return None
    if (not (paper["pmid"] or paper["doi"])
            or any(sync[kind] != paper[kind] for kind in ("pmid", "doi"))):
        return None
    if pdf and (sync["state"] != "ready" or not ITEM_KEY.fullmatch(sync["attachment_key"] or "")):
        return None
    return sync


class CitationRunUnavailable(LookupError):
    """The requested run is outside the readable topic or does not exist."""


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS topic_identity (
        id INTEGER PRIMARY KEY CHECK (id > 0)
    )""",
    """CREATE TABLE IF NOT EXISTS topic_registration (
        request_key TEXT PRIMARY KEY NOT NULL,
        topic_id INTEGER NOT NULL UNIQUE REFERENCES topic_identity(id),
        initial_version INTEGER NOT NULL UNIQUE REFERENCES topic(version)
    )""",
    """CREATE TABLE IF NOT EXISTS topic (
        version INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        scope TEXT NOT NULL,
        criteria TEXT NOT NULL,
        query TEXT NOT NULL,
        start TEXT NOT NULL,
        end TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS run (
        id INTEGER PRIMARY KEY,
        version INTEGER NOT NULL REFERENCES topic,
        kind TEXT NOT NULL CHECK (kind IN ('backfill', 'incremental')),
        start TEXT NOT NULL,
        end TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'complete', 'failed')),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        finished_at TEXT,
        pmids TEXT,
        search_sha TEXT,
        next_offset INTEGER NOT NULL DEFAULT 0,
        new_count INTEGER,
        changed_count INTEGER,
        error TEXT
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS one_active_run ON run (version)
        WHERE state IN ('queued', 'running')""",
    """CREATE TABLE IF NOT EXISTS checkpoint (
        version INTEGER PRIMARY KEY REFERENCES topic,
        end TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS work (
        id INTEGER PRIMARY KEY,
        title TEXT NOT NULL DEFAULT '',
        date TEXT NOT NULL DEFAULT '',
        date_basis TEXT NOT NULL DEFAULT '',
        sort_date TEXT NOT NULL DEFAULT '',
        journal TEXT NOT NULL DEFAULT '',
        url TEXT NOT NULL DEFAULT '',
        decision TEXT NOT NULL DEFAULT 'pending' CHECK (decision IN ('pending', 'included', 'skipped')),
        identity TEXT NOT NULL DEFAULT 'resolved' CHECK (identity IN ('resolved', 'review')),
        identity_note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS identifier (
        kind TEXT NOT NULL CHECK (kind IN ('pmid', 'doi', 'source')),
        value TEXT NOT NULL,
        work_id INTEGER NOT NULL REFERENCES work,
        PRIMARY KEY (kind, value)
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS one_pmid_per_work ON identifier (work_id)
        WHERE kind = 'pmid'""",
    """CREATE UNIQUE INDEX IF NOT EXISTS one_doi_per_work ON identifier (work_id)
        WHERE kind = 'doi'""",
    """CREATE TABLE IF NOT EXISTS discovery (
        run_id INTEGER NOT NULL REFERENCES run,
        work_id INTEGER NOT NULL REFERENCES work,
        PRIMARY KEY (run_id, work_id)
    )""",
    """CREATE INDEX IF NOT EXISTS discovery_by_work ON discovery (work_id)""",
    """CREATE TABLE IF NOT EXISTS batch (
        run_id INTEGER NOT NULL REFERENCES run,
        offset INTEGER NOT NULL,
        sha TEXT NOT NULL,
        PRIMARY KEY (run_id, offset)
    )""",
    """CREATE TABLE IF NOT EXISTS staging (
        run_id INTEGER NOT NULL REFERENCES run,
        pmid TEXT NOT NULL,
        title TEXT NOT NULL,
        date TEXT NOT NULL,
        sort_date TEXT NOT NULL,
        journal TEXT NOT NULL,
        PRIMARY KEY (run_id, pmid)
    )""",
    """CREATE TABLE IF NOT EXISTS seed (
        id INTEGER PRIMARY KEY,
        version INTEGER NOT NULL REFERENCES topic,
        pmid TEXT,
        doi TEXT,
        title TEXT NOT NULL DEFAULT '',
        direction TEXT NOT NULL,
        reason TEXT NOT NULL,
        url TEXT NOT NULL DEFAULT '',
        tracking INTEGER NOT NULL DEFAULT 0 CHECK (tracking IN (0, 1)),
        tracking_reason TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS seed_pmid ON seed (version, pmid)
        WHERE pmid IS NOT NULL""",
    """CREATE UNIQUE INDEX IF NOT EXISTS seed_doi ON seed (version, doi)
        WHERE doi IS NOT NULL""",
    """CREATE TABLE IF NOT EXISTS seed_request (
        topic_id INTEGER NOT NULL REFERENCES topic_identity(id),
        request_key TEXT NOT NULL,
        payload TEXT NOT NULL,
        seed_id INTEGER NOT NULL REFERENCES seed(id),
        PRIMARY KEY (topic_id, request_key)
    )""",
    """CREATE TABLE IF NOT EXISTS citation_run (
        id INTEGER PRIMARY KEY,
        version INTEGER NOT NULL REFERENCES topic,
        start TEXT NOT NULL,
        end TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'complete', 'partial', 'failed')),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        finished_at TEXT,
        candidates INTEGER,
        new_count INTEGER,
        conflict_count INTEGER,
        error TEXT
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS one_active_citation_run ON citation_run (version)
        WHERE state IN ('queued', 'running')""",
    """CREATE TABLE IF NOT EXISTS citation_schedule (
        id INTEGER PRIMARY KEY CHECK (id IN (1, 2)),
        interval_seconds INTEGER NOT NULL,
        next_due REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS citation_task (
        run_id INTEGER NOT NULL REFERENCES citation_run,
        seed_id INTEGER NOT NULL REFERENCES seed,
        source TEXT NOT NULL CHECK (source IN ('europepmc', 'openalex')),
        direction TEXT NOT NULL CHECK (direction IN ('backward', 'forward')),
        state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'complete', 'empty',
                                             'incomplete', 'truncated', 'failed')),
        cursor TEXT,
        total INTEGER,
        fetched INTEGER NOT NULL DEFAULT 0,
        unique_count INTEGER NOT NULL DEFAULT 0,
        new_count INTEGER NOT NULL DEFAULT 0,
        error TEXT,
        finished_at TEXT,
        PRIMARY KEY (run_id, seed_id, source, direction)
    )""",
    """CREATE TABLE IF NOT EXISTS citation_staging (
        run_id INTEGER NOT NULL REFERENCES citation_run,
        seed_id INTEGER NOT NULL REFERENCES seed,
        source TEXT NOT NULL,
        direction TEXT NOT NULL,
        source_key TEXT NOT NULL,
        pmid TEXT,
        doi TEXT,
        title TEXT NOT NULL DEFAULT '',
        date TEXT NOT NULL DEFAULT '',
        date_basis TEXT NOT NULL DEFAULT '',
        journal TEXT NOT NULL DEFAULT '',
        url TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (run_id, seed_id, source, direction, source_key)
    )""",
    """CREATE TABLE IF NOT EXISTS citation_path (
        run_id INTEGER NOT NULL REFERENCES citation_run,
        work_id INTEGER NOT NULL REFERENCES work,
        seed_id INTEGER NOT NULL REFERENCES seed,
        source TEXT NOT NULL,
        direction TEXT NOT NULL,
        PRIMARY KEY (run_id, work_id, seed_id, source, direction)
    )""",
    """CREATE INDEX IF NOT EXISTS citation_path_by_work ON citation_path (work_id)""",
    """CREATE TABLE IF NOT EXISTS identity_conflict (
        id INTEGER PRIMARY KEY,
        run_id INTEGER NOT NULL REFERENCES citation_run,
        work_a INTEGER NOT NULL REFERENCES work,
        work_b INTEGER NOT NULL REFERENCES work,
        detail TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (run_id, work_a, work_b, detail)
    )""",
    """CREATE TABLE IF NOT EXISTS work_alias (
        old_id INTEGER PRIMARY KEY,
        work_id INTEGER NOT NULL REFERENCES work
    )""",
    """CREATE TABLE IF NOT EXISTS reading_event (
        id INTEGER PRIMARY KEY,
        work_id INTEGER NOT NULL REFERENCES work,
        origin_id INTEGER NOT NULL,
        decision TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS reading_action (
        id INTEGER PRIMARY KEY,
        topic_id INTEGER NOT NULL,
        changes TEXT NOT NULL,
        undo_of INTEGER UNIQUE REFERENCES reading_action,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS reading_note (
        id INTEGER PRIMARY KEY,
        topic_id INTEGER NOT NULL,
        work_id INTEGER NOT NULL REFERENCES work,
        body TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS triage_revision (
        id INTEGER PRIMARY KEY,
        work_id INTEGER NOT NULL REFERENCES work,
        origin_id INTEGER NOT NULL,
        version INTEGER NOT NULL REFERENCES topic,
        tier TEXT NOT NULL,
        reason TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    """CREATE INDEX IF NOT EXISTS triage_revision_by_work ON triage_revision(work_id, active)""",
    f"""CREATE TABLE IF NOT EXISTS classification_revision (
        id INTEGER PRIMARY KEY,
        work_id INTEGER NOT NULL REFERENCES work,
        origin_id INTEGER NOT NULL,
        literature_type TEXT NOT NULL CHECK (literature_type IN {tuple(TYPES)}),
        tags TEXT NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS classification_revision_by_work ON classification_revision(work_id,id)""",
    """CREATE TABLE IF NOT EXISTS triage_result (
        work_id INTEGER NOT NULL REFERENCES work,
        version INTEGER NOT NULL REFERENCES topic,
        engine TEXT NOT NULL,
        title TEXT NOT NULL,
        identity TEXT NOT NULL,
        tier TEXT NOT NULL,
        relevance TEXT NOT NULL,
        category TEXT NOT NULL,
        reason TEXT NOT NULL,
        basis TEXT NOT NULL,
        error TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(work_id, version, engine, title, identity)
    )""",
    """CREATE TABLE IF NOT EXISTS zotero_sync (
        work_id INTEGER NOT NULL REFERENCES work,
        library TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'queued' CHECK (state IN (
            'queued','paused','ready','missing','unreadable','not_found','review','failed')),
        revision INTEGER NOT NULL DEFAULT 1,
        fetch_pdf INTEGER NOT NULL DEFAULT 0 CHECK (fetch_pdf IN (0,1)),
        item_key TEXT,
        item_url TEXT,
        attachment_key TEXT,
        conflicting_key TEXT,
        pmid TEXT,
        doi TEXT,
        detail TEXT NOT NULL DEFAULT '',
        checked_at TEXT,
        PRIMARY KEY (work_id, library)
    )""",
    """CREATE INDEX IF NOT EXISTS zotero_queue ON zotero_sync(library, work_id) WHERE state='queued'""",
    """CREATE TABLE IF NOT EXISTS topic_work (
        topic_id INTEGER NOT NULL CHECK (topic_id IN (1, 2)),
        work_id INTEGER NOT NULL REFERENCES work,
        decision TEXT NOT NULL DEFAULT 'pending' CHECK (decision IN ('pending', 'included', 'skipped')),
        reading_conflict INTEGER NOT NULL DEFAULT 0,
        first_topic_run INTEGER REFERENCES run,
        first_tracking_run INTEGER REFERENCES citation_run,
        observation_unknown INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (topic_id, work_id)
    )""",
    """CREATE INDEX IF NOT EXISTS topic_work_by_work ON topic_work (work_id, decision)""",
    """CREATE TABLE IF NOT EXISTS weekly_report (
        topic_id INTEGER NOT NULL REFERENCES topic_identity,
        monday TEXT NOT NULL,
        reader INTEGER NOT NULL CHECK(reader IN (0,1)),
        revision INTEGER NOT NULL,
        cutoff TEXT NOT NULL,
        input_id TEXT NOT NULL,
        payload TEXT NOT NULL,
        PRIMARY KEY(topic_id,monday,reader,revision)
    )""",
    """CREATE TABLE IF NOT EXISTS analysis_input (
        id TEXT PRIMARY KEY, topic_id INTEGER NOT NULL, document TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS analysis_delivery (
        id TEXT PRIMARY KEY, input_id TEXT NOT NULL REFERENCES analysis_input,
        mode TEXT NOT NULL CHECK (mode IN ('type','source')), next_index INTEGER NOT NULL DEFAULT 0,
        receipt TEXT, UNIQUE(input_id,mode)
    )""",
    """CREATE TABLE IF NOT EXISTS analysis_group_member (
        delivery_id TEXT NOT NULL REFERENCES analysis_delivery, dimension TEXT NOT NULL,
        label TEXT NOT NULL, work_id INTEGER NOT NULL,
        PRIMARY KEY(delivery_id,dimension,label,work_id)
    )""",
    """CREATE TABLE IF NOT EXISTS analysis_notification (
        delivery_id TEXT PRIMARY KEY REFERENCES analysis_delivery, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
) + MONITOR_SCHEMA

WORKS_IN_VERSION = """SELECT work_id FROM discovery JOIN run ON run.id=discovery.run_id
                   WHERE run.version=?
                   UNION
                   SELECT path.work_id FROM {paths} path JOIN citation_run ON citation_run.id=path.run_id
                   WHERE citation_run.version=?
                   UNION
                   SELECT work_id FROM topic_selection WHERE topic_id=tw.topic_id"""
CURRENT_WORKS = WORKS_IN_VERSION.format(paths="citation_path")

OBSERVATION_FROM_PATHS = """(
    SELECT CASE WHEN count(*)=count(observed) THEN min(observed) END FROM (
        SELECT CASE WHEN run.state='complete' AND length(run.finished_at)>=19
                    THEN datetime(run.finished_at) END AS observed
        FROM discovery JOIN run ON run.id=discovery.run_id
        WHERE discovery.work_id=work.id
        UNION ALL
        SELECT CASE WHEN length(task.finished_at)>=19 THEN datetime(task.finished_at) END
        FROM citation_path path LEFT JOIN citation_task task
          ON (task.run_id, task.seed_id, task.source, task.direction)
           = (path.run_id, path.seed_id, path.source, path.direction)
        WHERE path.work_id=work.id
    )
)"""

TOPIC_EVENT_SQL = """
        SELECT topic.topic_id, discovery.work_id,
               CASE WHEN run.state='complete' AND length(run.finished_at)>=19
                    THEN datetime(run.finished_at) END AS observed,
               'search' AS kind, run.id AS run_id, NULL AS seed_id, NULL AS source, NULL AS direction
        FROM discovery JOIN run ON run.id=discovery.run_id JOIN topic USING(version)
        UNION ALL
        SELECT topic.topic_id, path.work_id,
               CASE WHEN length(task.finished_at)>=19 THEN datetime(task.finished_at) END,
               'citation', path.run_id, path.seed_id, path.source, path.direction
        FROM {paths} path JOIN citation_run ON citation_run.id=path.run_id JOIN topic USING(version)
        LEFT JOIN citation_task task ON (task.run_id, task.seed_id, task.source, task.direction)
                                     = (path.run_id, path.seed_id, path.source, path.direction)
        UNION ALL
        SELECT topic_id,work_id,selected_at,'selection',NULL,NULL,NULL,NULL FROM topic_selection
"""
TOPIC_OBSERVATION_ROWS = TOPIC_EVENT_SQL.format(paths="citation_path")
TOPIC_OBSERVATIONS = f"""
    SELECT topic_id,work_id,CASE WHEN count(*)=count(observed) THEN min(observed) END AS observed
    FROM ({TOPIC_OBSERVATION_ROWS}) GROUP BY topic_id,work_id
"""

LEGACY_MEMBERSHIP_COLUMNS = (
    "topic_id", "work_id", "decision", "reading_conflict", "first_topic_run", "first_tracking_run",
    "observation_unknown", "first_manual_citation_run", "intake_order",
)
LEGACY_MEMBERSHIPS = """SELECT 1,id,decision,reading_conflict,first_topic_run,first_tracking_run,
                              first_observation_unknown,NULL,NULL FROM work"""


def topic_ids(db):
    # Offline inspection also supports pre-registration databases.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='topic_identity' AND type='table'").fetchone():
        return LEGACY_TOPIC_IDS
    return tuple(row[0] for row in db.execute("SELECT id FROM topic_identity ORDER BY id"))


def topic_label(topic_id):
    return {1: "主题 A", 2: "主题 B"}.get(topic_id, f"课题 {topic_id}")


def active_topic(db, topic_id=1):
    # Offline inspection can also open databases from before multi-topic support.
    if "topic_id" not in {row[1] for row in db.execute("PRAGMA table_info(topic)")}:
        return db.execute("SELECT * FROM topic ORDER BY version DESC LIMIT 1").fetchone() if topic_id == 1 else None
    return db.execute("SELECT * FROM topic WHERE topic_id=? ORDER BY version DESC LIMIT 1", (topic_id,)).fetchone()


def validate_topic(fields):
    if any(not isinstance(fields.get(field, ""), str) for field in FIELDS):
        raise ValueError("主题配置字段必须为文本。")
    values = tuple(fields.get(field, "").strip() for field in FIELDS)
    name, scope, criteria, query, start, end = values
    if not name or not query:
        raise ValueError("请填写主题名称和 PubMed 检索式。")
    if any(len(value.encode()) > limit for value, limit in zip(values, (240, 4000, 4000, 2000, 10, 10))):
        raise ValueError("主题字段超出长度限制。")
    try:
        first = date.fromisoformat(start)
        last = date.fromisoformat(end)
        if start != str(first) or end != str(last) or not first <= last < date.max:
            raise ValueError
    except ValueError:
        raise ValueError("请填写有效的回溯起止日期。") from None
    return name, scope, criteria, " ".join(query.splitlines()), start, end


def normalize_doi(value):
    """Return the lower-case DOI without resolver prefixes, or None."""
    text = (value or "").strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/",
                   "http://dx.doi.org/", "doi:"):
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    text = text.strip()
    return text if DOI_PATTERN.fullmatch(text) else None


def classified_work(row):
    paper = dict(row)
    paper["tags"] = tuple(json.loads(paper["tags"]))
    return paper


def bucket_for(text, start, end):
    """Classify a verifiable publication date against an inclusive window."""
    try:
        if len(text) != 10:
            return "unknown"
        day = date.fromisoformat(text)
    except (TypeError, ValueError):
        return "unknown"
    if day < start:
        return "historical"
    return "after" if day > end else "window"


class Store:
    def __init__(self, path, *, read_only=False):
        self.path = path
        self.topic_id = 1
        self.read_only = read_only
        self._memberships = "reader_topic_work" if read_only else "topic_work"
        self._citation_paths = "reader_citation_path" if read_only else "citation_path"
        self._observations = "SELECT * FROM reader_intake" if read_only else TOPIC_OBSERVATIONS
        if read_only:
            self._read_uri = Path(path).resolve().as_uri() + "?mode=ro"
            with self.connection() as db:
                if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                    raise ValueError("只读收件箱需要已升级到当前版本的数据库。")
            return
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA foreign_keys=ON")
            self.migrate_schema(db)
        finally:
            db.close()

    def topic_ids(self):
        with self.connection() as db:
            return topic_ids(db)

    def for_topic(self, topic_id, *, db=None):
        if type(topic_id) is not int or topic_id not in (topic_ids(db) if db is not None else self.topic_ids()):
            raise ValueError("找不到此主题。")
        if self.topic_id == topic_id:
            return self
        scoped = copy(self)
        scoped.topic_id = topic_id
        return scoped

    @classmethod
    def migrate_schema(cls, db):
        """Initialize or migrate an idle SQLite connection using sqlite3.Row."""
        # Rebuilding constrained parent tables requires foreign keys disabled
        # outside the transaction. Validate before committing, then restore.
        foreign_keys = db.execute("PRAGMA foreign_keys").fetchone()[0]
        db.execute("PRAGMA foreign_keys=OFF")
        try:
            cls._migrate_schema(db)
        finally:
            db.execute(f"PRAGMA foreign_keys={foreign_keys}")

    @classmethod
    def _migrate_schema(cls, db):
        with db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise ValueError("此收件箱需要较新版本。")
            legacy = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper'").fetchone()
            if legacy:
                db.execute("ALTER TABLE paper RENAME TO paper_legacy")
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='discovery'").fetchone():
                    db.execute("ALTER TABLE discovery RENAME TO discovery_legacy")
            had_memberships = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='topic_work'").fetchone()
            topic_columns = {row["name"] for row in db.execute("PRAGMA table_info(topic)")}
            # Replace the legacy singleton admission index. Admission is also
            # checked across all revisions of a topic under BEGIN IMMEDIATE.
            if version < 7:
                db.execute("DROP INDEX IF EXISTS one_active_run")
                if db.execute("""SELECT 1 FROM sqlite_master WHERE type='table'
                                 AND name='citation_schedule'""").fetchone():
                    db.execute("ALTER TABLE citation_schedule RENAME TO citation_schedule_legacy")
            if version < 8:
                # Admission still checks every revision of the selected topic.
                db.execute("DROP INDEX IF EXISTS one_active_citation_run")
            for statement in SCHEMA:
                db.execute(statement)
            if legacy:
                cls._migrate_legacy(db)
            work_columns = {row["name"] for row in db.execute("PRAGMA table_info(work)")}
            if "reading_conflict" not in work_columns:
                db.execute("ALTER TABLE work ADD COLUMN reading_conflict INTEGER NOT NULL DEFAULT 0")
            if "first_observation_unknown" not in work_columns:
                db.execute("ALTER TABLE work ADD COLUMN first_observation_unknown INTEGER NOT NULL DEFAULT 0")
                # Empty created_at also identifies unrecoverable PMID imports from v4.
                db.execute(f"""UPDATE work SET first_observation_unknown=1
                               WHERE created_at='' OR {OBSERVATION_FROM_PATHS} IS NULL""")
            additions = {
                "seed": {"tracking_revision": "INTEGER NOT NULL DEFAULT 0"},
                "staging": {"doi": "TEXT", "publication_types": "TEXT NOT NULL DEFAULT '[]'"},
                "topic": {"topic_id": "INTEGER NOT NULL DEFAULT 1 CHECK (topic_id IN (1, 2))"},
                "work": {"first_topic_run": "INTEGER REFERENCES run",
                         "first_tracking_run": "INTEGER REFERENCES citation_run",
                         "automatic_type": "TEXT NOT NULL DEFAULT 'unclassified' "
                                           f"CHECK (automatic_type IN {tuple(TYPES)})",
                         "automatic_tags": "TEXT NOT NULL DEFAULT '[]'",
                         "publication_types": "TEXT NOT NULL DEFAULT '[]'",
                         "reader_merge_review": "INTEGER NOT NULL DEFAULT 0 CHECK (reader_merge_review IN (0,1))"},
                "reading_event": {"topic_id": "INTEGER NOT NULL DEFAULT 1 CHECK (topic_id IN (1, 2))"},
                "citation_run": {"scheduled_at": "TEXT", "started_at": "TEXT"},
                "run": {"publication_order": "INTEGER"},
                "topic_selection": {"publication_order": "INTEGER"},
                "citation_task": {"tracking_reason": "TEXT NOT NULL DEFAULT ''", "finished_order": "INTEGER",
                                  "publication_order": "INTEGER"},
                "citation_path": {"confirmed": "INTEGER NOT NULL DEFAULT 1 CHECK (confirmed IN (0,1))"},
                "topic_work": {"first_manual_citation_run": "INTEGER REFERENCES citation_run", "intake_order": "INTEGER"},
            } | MONITOR_ADDITIONS
            for table, columns in additions.items():
                existing = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
                for column, definition in columns.items():
                    if column not in existing:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            db.execute("CREATE INDEX IF NOT EXISTS topic_work_intake_order ON topic_work(intake_order)")
            db.execute("CREATE INDEX IF NOT EXISTS citation_task_finished_order ON citation_task(finished_order)")
            db.execute("CREATE INDEX IF NOT EXISTS work_alias_by_target ON work_alias(work_id)")
            if version < 7 and db.execute("""SELECT 1 FROM sqlite_master WHERE type='table'
                                              AND name='citation_schedule_legacy'""").fetchone():
                db.execute("INSERT INTO citation_schedule SELECT * FROM citation_schedule_legacy")
                db.execute("DROP TABLE citation_schedule_legacy")
            if not had_memberships or "topic_id" not in topic_columns:
                db.execute(f"""INSERT OR IGNORE INTO topic_work({','.join(LEGACY_MEMBERSHIP_COLUMNS)})
                               {LEGACY_MEMBERSHIPS}""")
            if version < CLASSIFICATION_RULE_SCHEMA:
                db.executemany("UPDATE work SET automatic_type=?,automatic_tags=? WHERE id=?", (
                    (*cls._classification_values(title, identity, types), work_id)
                    for work_id, title, identity, types in db.execute(
                        "SELECT id,title,identity,publication_types FROM work")
                ))
            if version < 20:
                migrate_observation_history(db)
            if version < 24:
                restore_run_assessments(db)
                restore_first_matches(db, keep_captured_origin=version >= 23)
            if version < 23:
                restore_observation_links(db)
            db.execute(EVIDENCE_TABLE)
            for table in ("run", "citation_task", "topic_selection"):
                db.execute(f"CREATE INDEX IF NOT EXISTS {table}_publication_order ON {table}(publication_order)")
            if version < 28:
                for view in reversed(READER_VIEWS):
                    db.execute(f"DROP VIEW IF EXISTS {view}")
                recover_citation_evidence(db, retain_pending=version == 27)
            if version < 30:
                cls._migrate_topic_identities(db)
            for view, query in READER_VIEWS.items():
                db.execute(f"CREATE VIEW IF NOT EXISTS {view} AS {query}")
            db.execute("CREATE INDEX IF NOT EXISTS reading_revision ON reading_event(topic_id,work_id,id)")
            db.execute("CREATE INDEX IF NOT EXISTS reading_notes ON reading_note(topic_id,work_id,id)")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("收件箱升级后的外键校验失败。")
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    @staticmethod
    def _migrate_topic_identities(db):
        db.executemany("INSERT OR IGNORE INTO topic_identity(id) VALUES (?)",
                       ((topic_id,) for topic_id in LEGACY_TOPIC_IDS))
        for view in reversed(READER_VIEWS):
            db.execute(f"DROP VIEW IF EXISTS {view}")
        # Preserve original column order, rows and explicit indexes. The
        # rebuilt tables retain their original names for all referencing FKs.
        for table, column in (("topic", "topic_id"), ("reading_event", "topic_id"),
                              ("topic_work", "topic_id"), ("citation_schedule", "id")):
            ddl = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
            constraint = f"CHECK ({column} IN (1, 2))"
            if constraint not in ddl:
                continue
            indexes = [row[0] for row in db.execute(
                "SELECT sql FROM sqlite_master WHERE tbl_name=? AND type='index' AND sql IS NOT NULL", (table,))]
            replacement = ddl.replace(constraint, "REFERENCES topic_identity(id)")
            # Create under a temporary name, then restore the original name.
            temporary = f"{table}_v30"
            db.execute(f"CREATE TABLE {temporary} " + replacement[replacement.index("("):])
            db.execute(f"INSERT INTO {temporary} SELECT * FROM {table}")
            db.execute(f"DROP TABLE {table}")
            db.execute(f"ALTER TABLE {temporary} RENAME TO {table}")
            for index in indexes:
                db.execute(index)

    @staticmethod
    def _migrate_legacy(db):
        """Copy the PR #12 PMID library into works, keeping decisions and paths."""
        mapping = {}
        for row in db.execute("SELECT * FROM paper_legacy").fetchall():
            work_id = db.execute(
                """INSERT INTO work(title,date,date_basis,sort_date,journal,url,decision)
                   VALUES (?,?,'pubmed:pubdate',?,?,?,?)""",
                (row["title"], row["date"], row["sort_date"], row["journal"],
                 PUBMED_URL.format(row["pmid"]), row["decision"]),
            ).lastrowid
            db.execute("INSERT INTO identifier(kind,value,work_id) VALUES ('pmid',?,?)",
                       (row["pmid"], work_id))
            mapping[row["pmid"]] = work_id
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='discovery_legacy'").fetchone():
            for row in db.execute("SELECT * FROM discovery_legacy").fetchall():
                db.execute("INSERT INTO discovery(run_id,work_id) VALUES (?,?)",
                           (row["run_id"], mapping[row["pmid"]]))
            db.execute("DROP TABLE discovery_legacy")
        db.execute(
            """UPDATE work SET created_at=coalesce(
                   (SELECT min(run.finished_at) FROM discovery JOIN run ON run.id=discovery.run_id
                    WHERE discovery.work_id=work.id), '')""",
        )
        db.execute("DROP TABLE paper_legacy")

    @contextmanager
    def connection(self, *, write=False):
        if self.read_only:
            db = sqlite3.connect(self._read_uri, uri=True)
        else:
            db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    def topic(self, db):
        return db.execute("SELECT * FROM topic WHERE topic_id=? ORDER BY version DESC LIMIT 1",
                          (self.topic_id,)).fetchone()

    def save(self, fields, expected_version=None):
        values = validate_topic(fields)
        with self.connection(write=True) as db:
            return self._save_topic(db, values, expected_version)

    def _save_topic(self, db, values, expected_version):
        current = self.topic(db)
        version = current["version"] if current else 0
        if expected_version is not None and expected_version != version:
            raise ValueError("主题已在另一个页面更新，请重新打开后保存。")
        if current and values == tuple(current[field] for field in FIELDS):
            return version
        new_version = db.execute(
            "INSERT INTO topic (name,scope,criteria,query,start,end,topic_id) VALUES (?,?,?,?,?,?,?)",
            (*values, self.topic_id),
        ).lastrowid
        if current:
            db.execute(
                """INSERT INTO seed(version,pmid,doi,title,direction,reason,url,tracking,tracking_reason)
                   SELECT ?,pmid,doi,title,direction,reason,url,tracking,tracking_reason
                   FROM seed WHERE version=?""", (new_version, current["version"]),
            )
        return new_version

    def register_topic(self, request_key, fields):
        """Atomically allocate an identity and its immutable registration receipt."""
        if not isinstance(request_key, str) or not request_key.strip() or len(request_key.encode()) > 240:
            raise ValueError("登记请求键必须为 1 至 240 字节的非空文本。")
        values = validate_topic(fields)
        with self.connection(write=True) as db:
            receipt = db.execute("""SELECT r.topic_id,r.initial_version,t.*
                FROM topic_registration r JOIN topic t ON t.version=r.initial_version
                WHERE request_key=?""", (request_key,)).fetchone()
            if receipt:
                if values != tuple(receipt[field] for field in FIELDS):
                    raise ValueError("登记请求键已用于不同配置。")
                return {"topic_id": receipt["topic_id"], "version": receipt["initial_version"]}
            identity = db.execute("INSERT INTO topic_identity DEFAULT VALUES").lastrowid
            scoped = self.for_topic(identity, db=db)
            version = scoped._save_topic(db, values, 0)
            db.execute("INSERT INTO topic_registration VALUES (?,?,?)", (request_key, identity, version))
            return {"topic_id": identity, "version": version}

    def topic_configurations(self, topic_id=None):
        if self.read_only:
            raise ValueError("课题配置 MCP 仅供负责人使用。")
        with self.connection() as db:
            identities = topic_ids(db) if topic_id is None else (self.for_topic(topic_id, db=db).topic_id,)
            result = []
            for identity in identities:
                history = [dict(row) for row in db.execute(
                    "SELECT * FROM topic WHERE topic_id=? ORDER BY version DESC", (identity,))]
                result.append({"topic_id": identity, "current": history[0] if history else None, "history": history})
            return result

    @staticmethod
    def _seed_values(fields):
        pmid = (fields.get("pmid") or "").strip()
        raw_doi = (fields.get("doi") or "").strip()
        doi = normalize_doi(raw_doi)
        title = (fields.get("title") or "").strip()
        direction = (fields.get("direction") or "").strip()
        reason = (fields.get("reason") or "").strip()
        url = (fields.get("url") or "").strip()
        tracking = str(fields.get("tracking", "")).lower() in ("1", "on", "true", "yes")
        tracking_reason = (fields.get("tracking_reason") or "").strip()
        if not pmid and not doi:
            raise ValueError("请填写种子的 PMID 或 DOI。")
        if pmid and not pmid.isdigit():
            raise ValueError("PMID 必须是数字。")
        if raw_doi and not doi:
            raise ValueError("DOI 格式无效。")
        if not title or not direction or not reason:
            raise ValueError("请填写种子题名、研究方向和入选理由。")
        if len(title.encode()) > 600 or len(direction.encode()) > 600 or len(reason.encode()) > 2000:
            raise ValueError("种子字段超出长度限制。")
        if tracking and not tracking_reason:
            raise ValueError("标记长期跟踪时请填写跟踪理由。")
        if len(tracking_reason.encode()) > 2000:
            raise ValueError("跟踪理由超出长度限制。")
        if url and not url.lower().startswith(("http://", "https://")):
            raise ValueError("来源链接必须是 http 或 https 地址。")
        if not url:
            url = PUBMED_URL.format(pmid) if pmid else f"https://doi.org/{doi}"
        return pmid or None, doi, title, direction, reason, url, int(tracking), tracking_reason

    @staticmethod
    def _insert_seed(db, version, values):
        try:
            return db.execute(
                """INSERT INTO seed(version,pmid,doi,title,direction,reason,url,tracking,tracking_reason)
                   VALUES (?,?,?,?,?,?,?,?,?)""", (version, *values),
            ).lastrowid
        except sqlite3.IntegrityError:
            raise ValueError("该种子已在当前主题版本中。") from None

    def add_seed(self, fields, *, expected_version=None):
        """Save a seed under the active topic revision (web form)."""
        values = self._seed_values(fields)
        with self.connection(write=True) as db:
            topic = self.topic(db)
            if not topic:
                raise ValueError("请先保存主题。")
            if expected_version is not None and topic["version"] != expected_version:
                raise ValueError("主题版本已更新，请重新打开后添加种子。")
            return self._insert_seed(db, topic["version"], values)

    def _require_seed_owner(self):
        if self.read_only:
            raise ValueError("课题种子 MCP 仅供负责人使用。")

    def read_topic_seeds(self):
        """Read the selected topic's active revision and seeds in one snapshot."""
        self._require_seed_owner()
        with self.connection() as db:
            topic = self.topic(db)
            version = topic["version"] if topic else None
            seeds = [dict(row, tracking=bool(row["tracking"])) for row in
                     db.execute("""SELECT id,version,pmid,doi,title,direction,reason,url,tracking,tracking_reason,created_at
                                   FROM seed WHERE version=? ORDER BY id""", (version,))]
            return {"topic_id": self.topic_id, "version": version, "seeds": seeds}

    def _apply_seed_request(self, request_key, expected_version, operation, values, apply):
        """Serialize version validation, replay/conflict detection, and the mutation."""
        self._require_seed_owner()
        if not isinstance(request_key, str) or not request_key.strip() or len(request_key.encode()) > 240:
            raise ValueError("请求键必须为 1 至 240 字节的非空文本。")
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("请提供当前配置版本。")
        payload = json.dumps([operation, expected_version, values], separators=(",", ":"))
        with self.connection(write=True) as db:
            topic = self.topic(db)
            if not topic or topic["version"] != expected_version:
                raise ValueError("主题版本已更新或尚未保存，请先回读当前版本。")
            request = db.execute(
                "SELECT payload,seed_id FROM seed_request WHERE topic_id=? AND request_key=?",
                (self.topic_id, request_key),
            ).fetchone()
            if request:
                if request["payload"] != payload:
                    raise ValueError("请求键已用于不同的种子操作。")
                seed_id = request["seed_id"]
            else:
                seed_id = apply(db)
                db.execute("INSERT INTO seed_request(topic_id,request_key,payload,seed_id) VALUES (?,?,?,?)",
                           (self.topic_id, request_key, payload, seed_id))
            return {"topic_id": self.topic_id, "version": expected_version, "seed_id": seed_id}

    def register_seed(self, request_key, expected_version, *, title, direction, reason, pmid="", doi="", url=""):
        """Register an initially untracked seed, without updating any existing seed."""
        if any(not isinstance(field, str) for field in (title, direction, reason, pmid, doi, url)):
            raise ValueError("种子字段必须为文本。")
        if pmid.strip() and not re.fullmatch(r"[1-9][0-9]*", pmid.strip()):
            raise ValueError("PMID 必须为正整数的十进制文本。")
        values = self._seed_values(dict(title=title, direction=direction, reason=reason, pmid=pmid, doi=doi, url=url))
        return self._apply_seed_request(
            request_key, expected_version, "register", values,
            lambda db: self._insert_seed(db, expected_version, values),
        )

    def change_seed_tracking(self, request_key, expected_version, *, seed_id, tracking, tracking_reason=""):
        """Set the marker once per request; late retries must not overwrite newer decisions."""
        if type(seed_id) is not int or not 1 <= seed_id <= 2**63 - 1:
            raise ValueError("请提供有效的种子 ID。")
        if type(tracking) is not bool or not isinstance(tracking_reason, str):
            raise ValueError("跟踪状态必须为布尔值，跟踪理由必须为文本。")
        reason = tracking_reason.strip()
        if tracking and not 1 <= len(reason.encode()) <= 2000:
            raise ValueError("长期跟踪需要显式填写 1 至 2000 字节的跟踪理由。")
        if not tracking and reason:
            raise ValueError("取消长期跟踪请省略跟踪理由；保留上次理由。")
        return self._apply_seed_request(
            request_key, expected_version, "tracking", (seed_id, tracking, reason),
            lambda db: self._update_seed_tracking(db, seed_id, expected_version, tracking, reason),
        )

    def work_id(self, pmid):
        with self.connection() as db:
            row = db.execute("SELECT work_id FROM identifier WHERE kind='pmid' AND value=?",
                             (str(pmid),)).fetchone()
            return row["work_id"] if row else None

    def seeds(self, version=None):
        with self.connection() as db:
            topic = self.topic(db)
            if version is None:
                version = topic["version"] if topic else None
            if version is None:
                return []
            return db.execute("SELECT * FROM seed WHERE version=? ORDER BY id", (version,)).fetchall()

    def set_tracking(self, seed_id, version, enabled, reason="", *, expected_revision=None):
        reason = reason.strip()
        with self.connection(write=True) as db:
            topic = self.topic(db)
            if not topic or topic["version"] != version:
                raise ValueError("主题版本已更新，请重新打开后设置跟踪。")
            self._update_seed_tracking(db, seed_id, version, enabled, reason, expected_revision)

    @staticmethod
    def _update_seed_tracking(db, seed_id, version, enabled, reason, expected_revision=None):
        seed = db.execute("SELECT * FROM seed WHERE id=? AND version=?", (seed_id, version)).fetchone()
        if seed is None:
            raise ValueError("找不到当前版本中的课题种子。")
        if expected_revision is not None and seed["tracking_revision"] != expected_revision:
            raise ValueError("跟踪设置已改变，请刷新后重试。")
        if enabled:
            reason = reason or seed["tracking_reason"]
            if not reason or len(reason.encode()) > 2000:
                raise ValueError("长期跟踪需要 1 至 2000 字节的跟踪理由。")
        else:
            reason = seed["tracking_reason"]
        db.execute("UPDATE seed SET tracking=?,tracking_reason=?,tracking_revision=tracking_revision+1 WHERE id=?",
                   (int(enabled), reason, seed_id))
        return seed_id

    def _active_run(self, db):
        return db.execute("""SELECT 1 FROM run JOIN topic USING(version)
                             WHERE topic_id=? AND state IN ('queued','running')""", (self.topic_id,)).fetchone()

    def enqueue(self, kind, *, today=None, expected_version=None, manual=False):
        with self.connection(write=True) as db:
            topic = self.topic(db)
            if expected_version is not None and (not topic or expected_version != topic["version"]):
                raise ValueError("主题配置已更新，请重新打开后开始回溯。")
            if self._active_run(db):
                if kind == "incremental" and not manual:
                    return None
                raise ValueError("已有采集任务正在运行。")
            if not topic:
                if kind == "incremental" and not manual:
                    return None
                raise ValueError("请先保存主题。")
            version = topic["version"]
            start = date.fromisoformat(topic["start"])
            end = date.fromisoformat(topic["end"]) + ONE_DAY
            if kind == "incremental":
                point = db.execute("SELECT end FROM checkpoint WHERE version=?", (version,)).fetchone()
                if not point:
                    if manual:
                        raise ValueError("请先完成当前版本的回溯，建立增量水位。")
                    return None
                watermark = date.fromisoformat(point["end"])
                end = today or datetime.now(UTC).date()
                if end <= watermark:
                    if manual:
                        raise ValueError("当前水位已覆盖最近一个结束的 UTC 日。")
                    return None
                start = max(start, watermark - timedelta(days=min(7, (watermark - start).days)))
                if db.execute("""SELECT 1 FROM run WHERE version=? AND kind=? AND start=? AND end=?
                                 AND state='failed'""", (version, kind, str(start), str(end))).fetchone():
                    if manual:
                        raise ValueError("请从采集记录继续该失败窗口。")
                    return None
            return db.execute(
                "INSERT INTO run(version,kind,start,end,state) VALUES (?,?,?,?,'queued')",
                (version, kind, str(start), str(end)),
            ).lastrowid

    def retry(self, run_id):
        with self.connection(write=True) as db:
            if self._active_run(db):
                raise ValueError("已有采集任务正在运行。")
            if not db.execute(
                """UPDATE run SET state='queued', error=NULL, finished_at=NULL
                   WHERE id=? AND state='failed' AND version IN (SELECT version FROM topic WHERE topic_id=?)""",
                (run_id, self.topic_id),
            ).rowcount:
                raise ValueError("找不到可继续的采集任务。")

    def claim(self, *, topic_id=None):
        with self.connection(write=True) as db:
            row = db.execute(
                """SELECT run.*, topic.query, topic.topic_id FROM run JOIN topic USING(version)
                   WHERE state IN ('queued','running') AND (? IS NULL OR topic_id=?)
                   ORDER BY state='running' DESC,id LIMIT 1""", (topic_id, topic_id),
            ).fetchone()
            if row:
                db.execute("UPDATE run SET state='running' WHERE id=?", (row["id"],))
            return row

    def snapshot(self, run_id, pmids, sha):
        with self.connection(write=True) as db:
            db.execute("UPDATE run SET pmids=?,search_sha=? WHERE id=?", (json.dumps(pmids), sha, run_id))

    def stage(self, run_id, offset, papers, sha):
        with self.connection(write=True) as db:
            db.executemany(
                """INSERT INTO staging(run_id,pmid,title,date,sort_date,journal,doi,publication_types)
                   VALUES (?,?,?,?,?,?,?,?)""",
                ((run_id, p.pmid, p.title, p.date, p.sort_date, p.journal,
                  normalize_doi(p.doi), json.dumps(p.publication_types)) for p in papers),
            )
            db.execute("INSERT INTO batch VALUES (?,?,?)", (run_id, offset, sha))
            db.execute("UPDATE run SET next_offset=? WHERE id=?", (offset + len(papers), run_id))

    @staticmethod
    def _identifiers(db, work_id):
        return {row["kind"]: row["value"] for row in db.execute(
            "SELECT kind,value FROM identifier WHERE work_id=?", (work_id,))}

    @staticmethod
    def _find_work(db, kind, value):
        return db.execute(
            """SELECT work.* FROM identifier JOIN work ON work.id=identifier.work_id
               WHERE identifier.kind=? AND identifier.value=?""", (kind, value),
        ).fetchone()

    def _new_work(self, db, record, *, publication_types="[]"):
        classification = self._classification_values(record.title, "resolved", publication_types)
        work_id = db.execute(
            """INSERT INTO work(id,title,date,date_basis,sort_date,journal,url,
                                publication_types,automatic_type,automatic_tags)
               VALUES ((SELECT coalesce(max(id),0)+1 FROM
                   (SELECT id FROM work UNION ALL SELECT old_id AS id FROM work_alias)),?,?,?,?,?,?,?,?,?)""",
            (record.title, record.date, record.date_basis, record.sort_date,
             record.journal, record.url, publication_types, *classification),
        ).lastrowid
        for kind, value in (("pmid", record.pmid), ("doi", record.doi),
                            ("source", self._source_value(record))):
            if value:
                db.execute("INSERT INTO identifier(kind,value,work_id) VALUES (?,?,?)",
                           (kind, value, work_id))
        return work_id

    @staticmethod
    def _source_value(record):
        return f"{record.source}:{record.source_key}" if record.source_key else None

    @staticmethod
    def _merge_metadata(db, work, record):
        date_value, basis = work["date"], work["date_basis"]
        sort_date = work["sort_date"]
        if Store._prefer_date(date_value, basis, record.date, record.date_basis):
            date_value, basis = record.date, record.date_basis
            if basis == "subscription:print":
                sort_date = record.sort_date or date_value
        if len(date_value) == 10:
            sort_date = date_value
        title = work["title"] or record.title
        classification = Store._classification_values(title, work["identity"], work["publication_types"])
        db.execute(
            """UPDATE work SET title=?,date=?,date_basis=?,sort_date=?,journal=?,url=?,
                               automatic_type=?,automatic_tags=? WHERE id=?""",
            (title, date_value, basis, sort_date, work["journal"] or record.journal,
             work["url"] or record.url, *classification, work["id"]),
        )

    @staticmethod
    def _prefer_date(current, basis, proposed, proposed_basis):
        if not proposed or not current:
            return bool(proposed)
        if basis.startswith("subscription:") and proposed_basis.startswith("subscription:"):
            if basis == "subscription:print" or proposed_basis == "subscription:print":
                return proposed_basis == "subscription:print" and (
                    basis != proposed_basis or len(proposed) > len(current))
        return len(proposed) == 10 and len(current) != 10

    @staticmethod
    def _classification_values(title, identity, publication_types="[]"):
        kind, tags = infer(title, identity, json.loads(publication_types))
        return kind, json.dumps(tags)

    @classmethod
    def apply_publication_types(cls, db, records):
        """Apply publication types by exact PMID in the caller's write transaction."""
        updated = 0
        for pmid, types in records.items():
            work = cls._find_work(db, "pmid", pmid)
            if work is None:
                raise ValueError(f"Publication-type import cannot find PMID {pmid}.")
            encoded = json.dumps(types)
            kind, tags = cls._classification_values(work["title"], work["identity"], encoded)
            if (encoded, kind, tags) != (work["publication_types"], work["automatic_type"], work["automatic_tags"]):
                db.execute("""UPDATE work SET publication_types=?,automatic_type=?,automatic_tags=?
                              WHERE id=?""", (encoded, kind, tags, work["id"]))
                updated += 1
        return {"matched": len(records), "updated": updated}

    @staticmethod
    def _attach(db, topic_id, work_id, *, topic_run=None, tracking_run=None, manual_citation_run=None):
        db.execute("""INSERT OR IGNORE INTO topic_work
                      (topic_id,work_id,first_topic_run,first_tracking_run,first_manual_citation_run,intake_order)
                      VALUES (?,?,?,?,?,(SELECT coalesce(max(intake_order),0)+1 FROM topic_work))""",
                   (topic_id, work_id, topic_run, tracking_run, manual_citation_run))

    def _membership(self, db, work_id):
        row = db.execute("SELECT * FROM topic_work WHERE topic_id=? AND work_id=?",
                         (self.topic_id, work_id)).fetchone()
        if row is None:
            raise ValueError("这篇文献尚未进入当前主题。")
        return row

    @staticmethod
    def _sync_legacy_a(db, work_id):
        # Keep the single-topic export fields available to existing consumers.
        db.execute("""UPDATE work SET (decision,reading_conflict,first_topic_run,first_tracking_run,
                         first_observation_unknown)=(SELECT decision,reading_conflict,first_topic_run,
                         first_tracking_run,observation_unknown FROM topic_work WHERE topic_id=1 AND work_id=?)
                      WHERE id=? AND EXISTS (SELECT 1 FROM topic_work WHERE topic_id=1 AND work_id=?)""",
                   (work_id, work_id, work_id))

    @staticmethod
    def _merge_memberships(db, target_id, other_id):
        memberships = db.execute(
            "SELECT * FROM topic_work WHERE work_id IN (?,?) ORDER BY topic_id,work_id",
            (target_id, other_id),
        ).fetchall()
        observed = {(row["topic_id"], row["work_id"]): row["observed"] for row in db.execute(
            f"SELECT * FROM ({TOPIC_OBSERVATIONS}) WHERE work_id IN (?,?)", (target_id, other_id))}
        for topic_id in sorted({row["topic_id"] for row in memberships}):
            by_work = {row["work_id"]: row for row in memberships if row["topic_id"] == topic_id}
            for row in by_work.values():
                Store._remember_reading(db, row)
            other = by_work.get(other_id)
            if other is None:
                continue
            target = by_work.get(target_id)
            if target is None:
                db.execute("UPDATE topic_work SET work_id=? WHERE topic_id=? AND work_id=?",
                           (target_id, topic_id, other_id))
                continue
            decided = {row[0] for row in db.execute(
                "SELECT DISTINCT work_id FROM reading_event WHERE topic_id=? AND work_id IN (?,?)",
                (topic_id, target_id, other_id))}
            decision = target["decision"] if target_id in decided else other["decision"]
            conflict = target["reading_conflict"] or other["reading_conflict"] or (
                len(decided) == 2 and target["decision"] != other["decision"])
            target_time = observed.get((topic_id, target_id))
            other_time = observed.get((topic_id, other_id))
            first = target
            if other_time and target_time and other_time != target_time:
                first = other if other_time < target_time else target
            # Publication times can tie, or be pending while this task folds an alias.
            elif (other["intake_order"] or 0) < (target["intake_order"] or 0):
                first = other
            db.execute("""UPDATE topic_work SET decision=?,reading_conflict=?,first_topic_run=?,
                              first_tracking_run=?,first_manual_citation_run=?,intake_order=?,observation_unknown=?
                          WHERE topic_id=? AND work_id=?""",
                       (decision, conflict, first["first_topic_run"], first["first_tracking_run"],
                        first["first_manual_citation_run"], first["intake_order"],
                        target["observation_unknown"] or other["observation_unknown"], topic_id, target_id))
            db.execute("DELETE FROM topic_work WHERE topic_id=? AND work_id=?", (topic_id, other_id))
        Store._sync_legacy_a(db, target_id)

    @staticmethod
    def _merge_works(db, target_id, other_id):
        """Fold one compatible work into another, keeping paths and decisions."""
        target = db.execute("SELECT * FROM work WHERE id=?", (target_id,)).fetchone()
        other = db.execute("SELECT * FROM work WHERE id=?", (other_id,)).fetchone()
        Store._merge_memberships(db, target_id, other_id)
        db.execute("""INSERT INTO topic_selection(topic_id,work_id,selected_at,publication_order)
                      SELECT topic_id,?,selected_at,publication_order FROM topic_selection WHERE work_id=?
                      ON CONFLICT(topic_id,work_id) DO UPDATE SET
                        selected_at=excluded.selected_at, publication_order=excluded.publication_order
                      WHERE (excluded.selected_at,coalesce(excluded.publication_order,0))
                            < (topic_selection.selected_at,coalesce(topic_selection.publication_order,0))""",
                   (target_id, other_id))
        db.execute("DELETE FROM topic_selection WHERE work_id=?", (other_id,))
        merge_work_recommendations(db, target_id, other_id)
        for table in ("reading_note", "reading_event", "triage_revision", "triage_result"):
            db.execute(f"UPDATE OR IGNORE {table} SET work_id=? WHERE work_id=?", (target_id, other_id))
            db.execute(f"DELETE FROM {table} WHERE work_id=?", (other_id,))
        db.execute("UPDATE classification_revision SET work_id=? WHERE work_id=?", (target_id, other_id))
        Store._merge_zotero(db, target_id, other_id)
        db.execute("UPDATE work_alias SET work_id=? WHERE work_id=?", (target_id, other_id))
        db.execute("INSERT INTO work_alias VALUES (?,?)", (other_id, target_id))
        db.execute("UPDATE identifier SET work_id=? WHERE work_id=?", (target_id, other_id))
        db.execute("UPDATE OR IGNORE discovery SET work_id=? WHERE work_id=?", (target_id, other_id))
        db.execute("DELETE FROM discovery WHERE work_id=?", (other_id,))
        db.execute("""INSERT INTO citation_path(run_id,work_id,seed_id,source,direction,confirmed)
                      SELECT run_id,?,seed_id,source,direction,confirmed FROM citation_path WHERE work_id=?
                      ON CONFLICT(run_id,work_id,seed_id,source,direction) DO UPDATE
                      SET confirmed=max(citation_path.confirmed,excluded.confirmed)""", (target_id, other_id))
        db.execute("DELETE FROM citation_path WHERE work_id=?", (other_id,))
        date_value, date_basis, sort_date = target["date"], target["date_basis"], target["sort_date"]
        if Store._prefer_date(date_value, date_basis, other["date"], other["date_basis"]):
            date_value, date_basis = other["date"], other["date_basis"]
            sort_date = other["sort_date"] or date_value
        note = target["identity_note"]
        if other["identity"] == "review" and other["identity_note"]:
            note = (note + " " if note else "") + other["identity_note"]
        identity = "review" if other["identity"] == "review" else target["identity"]
        title = target["title"] or other["title"]
        # Only a PMID match can supply publication types. Compatible works
        # have at most one PMID between them, so only one can carry evidence.
        types = target["publication_types"] if other["publication_types"] == "[]" else other["publication_types"]
        classification = Store._classification_values(title, identity, types)
        db.execute(
            """UPDATE work SET title=?,date=?,date_basis=?,sort_date=?,journal=?,url=?,
                               identity=?,identity_note=?,publication_types=?,automatic_type=?,automatic_tags=?
               WHERE id=?""",
            (title, date_value, date_basis, sort_date, target["journal"] or other["journal"],
             target["url"] or other["url"], identity, note, types, *classification, target_id),
        )
        for column, key in (("work_a", other_id), ("work_b", other_id)):
            db.execute(f"UPDATE OR IGNORE identity_conflict SET {column}=? WHERE {column}=?", (target_id, other_id))
        db.execute("DELETE FROM identity_conflict WHERE work_a=? OR work_b=?", (other_id, other_id))
        db.execute("DELETE FROM work WHERE id=?", (other_id,))

    def _resolve(self, db, record, run_id=None, *, publication_types="[]", subscription_history=None):
        """Return the linked work IDs, creation status, and confidence in the link."""
        source_value = self._source_value(record)
        matches, candidates, verified = {}, {}, set()
        for kind, value in (("pmid", record.pmid), ("doi", record.doi), ("source", source_value)):
            if value:
                work = self._find_work(db, kind, value)
                if work is None:
                    continue
                matches[kind] = work["id"]
                candidates[work["id"]] = work
                evidence = db.execute(
                    "SELECT confirmed FROM citation_identifier_evidence WHERE kind=? AND value=?", (kind, value),
                ).fetchone()
                trusted = (evidence[0] if evidence else kind != "source" or subscription_history is not None)
                if trusted or (kind == "pmid" and record.source == "pubmed"):
                    verified.add(work["id"])
        pmids, dois = set(), set()
        for work_id in candidates:
            ids = self._identifiers(db, work_id)
            if ids.get("pmid"):
                pmids.add(ids["pmid"])
            if ids.get("doi"):
                dois.add(ids["doi"])
        if record.pmid:
            pmids.add(record.pmid)
        if record.doi:
            dois.add(record.doi)

        if subscription_history is not None:
            dois.update(subscription_history["doi"])
            pmids.update(subscription_history["pmid"])
        incompatible = len(pmids) > 1 or len(dois) > 1
        unsafe_merge = len(candidates) > 1 and (
            verified != candidates.keys() or any(work["reader_merge_review"] for work in candidates.values()))
        if incompatible or unsafe_merge:
            # Subscription observations stay in their original source history
            # when their identifiers cannot establish one compatible work.
            if subscription_history is not None:
                return [], False, False
            target = matches.get("source") or matches.get("pmid") or matches["doi"]
            detail = (f"PMID {sorted(pmids)} / DOI {sorted(dois)} 指向不同记录，未合并"
                      if incompatible else f"来源标识 {source_value} 的归并依据待核")
            peers = [work_id for work_id in candidates if work_id != target]
            # A disagreement with one existing work also counts as a conflict.
            for other_id in (peers or [target]) if run_id is not None else ():
                low, high = sorted((target, other_id))
                db.execute(
                    """INSERT OR IGNORE INTO identity_conflict(run_id,work_a,work_b,detail)
                       VALUES (?,?,?,?)""", (run_id, low, high, detail),
                )
            if incompatible:
                db.executemany(
                    """UPDATE work SET identity='review', identity_note=?,
                                       automatic_type='unclassified', automatic_tags='[]' WHERE id=?""",
                    ((detail, work_id) for work_id in candidates),
                )
                if source_value and "source" not in matches:
                    db.execute("INSERT INTO identifier(kind,value,work_id) VALUES ('source',?,?)",
                               (source_value, target))
                if run_id is not None and source_value:
                    db.execute("""INSERT INTO citation_identifier_evidence VALUES ('source',?,0)
                                  ON CONFLICT(kind,value) DO UPDATE SET confirmed=0""", (source_value,))
            return list(candidates), False, False

        # A source association and a canonical identifier have distinct evidence.
        # A v25 identifier written through a disputed key is still provisional.
        if candidates and not verified:
            return ([] if subscription_history is not None else list(candidates)), False, False

        if not candidates:
            work_id = self._new_work(db, record, publication_types=publication_types)
            if run_id is not None and source_value:
                self._confirm_source(db, source_value)
            return [work_id], True, True

        target_id = min(candidates)
        for work_id in candidates:
            if work_id != target_id:
                self._merge_works(db, target_id, work_id)
        linked_identifier = False
        for kind, value in (("pmid", record.pmid), ("doi", record.doi), ("source", source_value)):
            if value and not db.execute(
                "SELECT 1 FROM identifier WHERE kind=? AND value=?", (kind, value),
            ).fetchone():
                db.execute("INSERT INTO identifier(kind,value,work_id) VALUES (?,?,?)",
                           (kind, value, target_id))
                linked_identifier |= kind != "source"
        if run_id is not None and source_value:
            self._confirm_source(db, source_value)
        if run_id is not None:
            db.execute("DELETE FROM citation_identifier_evidence WHERE kind='pmid' AND value=?", (record.pmid,))
        if run_id is not None or record.source == "pubmed":
            db.execute("DELETE FROM citation_identifier_evidence WHERE kind='doi' AND value=?", (record.doi,))
        if len(candidates) > 1 or linked_identifier:
            link_work_observations(db, target_id)
        if record.source != "pubmed":
            self._merge_metadata(db, db.execute("SELECT * FROM work WHERE id=?", (target_id,)).fetchone(), record)
        return [target_id], False, True

    @staticmethod
    def _confirm_source(db, source_value):
        db.execute("""INSERT INTO citation_identifier_evidence VALUES ('source',?,1)
                      ON CONFLICT(kind,value) DO UPDATE SET confirmed=1""", (source_value,))

    def complete(self, run_id):
        with self.connection(write=True) as db:
            job = db.execute("SELECT run.*,topic.topic_id FROM run JOIN topic USING(version) WHERE run.id=?",
                             (run_id,)).fetchone()
            if job["state"] == "complete":
                return
            if job["state"] != "running":
                raise ValueError("采集任务尚未运行。")
            pmids = json.loads(job["pmids"])
            # Resolving conflicting identifiers can depend on which PMID is published first.
            staged = db.execute("SELECT * FROM staging WHERE run_id=? ORDER BY pmid", (run_id,)).fetchall()
            offsets = db.execute("SELECT offset FROM batch WHERE run_id=?", (run_id,)).fetchall()
            if (job["next_offset"] != len(pmids) or {s["pmid"] for s in staged} != set(pmids)
                    or {row["offset"] for row in offsets} != set(range(0, len(pmids), BATCH_SIZE))):
                raise RuntimeError("书目批次尚未完整。")
            changed = 0
            for row in staged:
                basis = "pubmed:pubdate"
                record = SimpleNamespace(**{**dict(row), "source": "pubmed", "source_key": None,
                                            "date_basis": basis, "url": PUBMED_URL.format(row["pmid"])})
                types = row["publication_types"]
                linked, _, _ = self._resolve(db, record, publication_types=types)
                work = self._find_work(db, "pmid", row["pmid"])
                if work is None:
                    # Preserve the independently confirmed PMID when the DOI
                    # points to a different or provisional association.
                    note, = db.execute("SELECT identity_note FROM work WHERE id=?", (linked[0],)).fetchone()
                    record.doi = None
                    work_id = self._new_work(db, record, publication_types=types)
                    db.execute("""UPDATE work SET identity='review',identity_note=?,
                                                  automatic_type='unclassified',automatic_tags='[]' WHERE id=?""",
                               (note or "DOI 的关联依据待核", work_id))
                else:
                    work_id = work["id"]
                    if types == "[]":
                        # Older staged batches and summaries without evidence preserve stored types.
                        types = work["publication_types"]
                    fields = ("title", "date", "sort_date", "journal")
                    if (types != work["publication_types"]
                            or any(work[field] != row[field] for field in fields)):
                        changed += 1
                        date_value, date_basis = row["date"], basis
                        if len(work["date"]) == 10 and len(row["date"]) != 10:
                            date_value, date_basis = work["date"], work["date_basis"]
                        classification = self._classification_values(row["title"], work["identity"], types)
                        db.execute(
                            """UPDATE work SET title=?,date=?,sort_date=?,journal=?,date_basis=?,
                               url=?,publication_types=?,automatic_type=?,automatic_tags=? WHERE id=?""",
                            (row["title"], date_value, work["sort_date"] if date_basis != basis else row["sort_date"],
                             row["journal"], date_basis,
                             PUBMED_URL.format(row["pmid"]), types, *classification, work_id),
                        )
                db.execute("DELETE FROM citation_identifier_evidence WHERE kind='pmid' AND value=?", (row["pmid"],))
                self._attach(db, job["topic_id"], work_id, topic_run=run_id)
                db.execute("INSERT OR IGNORE INTO discovery(run_id,work_id) VALUES (?,?)", (run_id, work_id))
            added = db.execute("SELECT count(*) FROM topic_work WHERE first_topic_run=?", (run_id,)).fetchone()[0]
            if job["topic_id"] == 1:
                db.execute("UPDATE work SET first_topic_run=? WHERE id IN "
                           "(SELECT work_id FROM topic_work WHERE first_topic_run=?)", (run_id, run_id))
            db.execute("DELETE FROM staging WHERE run_id=?", (run_id,))
            db.execute(
                """INSERT INTO checkpoint VALUES (?,?)
                   ON CONFLICT(version) DO UPDATE SET end=max(checkpoint.end,excluded.end)""",
                (job["version"], job["end"]),
            )
            db.execute(
                f"""UPDATE run SET state='complete', finished_at=CURRENT_TIMESTAMP, new_count=?,changed_count=?,
                       publication_order={NEXT_PUBLICATION_ORDER} WHERE id=?""", (added, changed, run_id),
            )

    def fail(self, run_id, message):
        with self.connection(write=True) as db:
            db.execute(
                """UPDATE run SET state='failed', finished_at=CURRENT_TIMESTAMP,error=?
                   WHERE id=? AND state='running'""", (message, run_id),
            )

    @staticmethod
    def _work(db, work_id):
        work = db.execute("SELECT * FROM work WHERE id=? OR id=(SELECT work_id FROM work_alias WHERE old_id=?)",
                          (work_id, work_id)).fetchone()
        if work is None:
            raise ValueError("找不到这篇文献。")
        return work

    @staticmethod
    def _remember_reading(db, membership):
        work_id, topic_id = membership["work_id"], membership["topic_id"]
        if membership["decision"] != "pending" and not db.execute(
                "SELECT 1 FROM reading_event WHERE topic_id=? AND work_id=?", (topic_id, work_id)).fetchone():
            db.execute("INSERT INTO reading_event(work_id,origin_id,decision,topic_id) VALUES (?,?,?,?)",
                       (work_id, work_id, membership["decision"], topic_id))

    @staticmethod
    def is_included(db, work_id, *, resolved=False, topic_id=None):
        memberships = "topic_work" if topic_id is None else "reader_topic_work"
        return db.execute(f"""SELECT 1 FROM {memberships} WHERE work_id=? AND decision='included'
                             AND (NOT ? OR NOT reading_conflict) AND (? IS NULL OR topic_id=?)""",
                          (work_id, resolved, topic_id, topic_id)).fetchone() is not None

    def decide(self, work_id, decision, *, zotero_library=None):
        if decision not in ("pending", "included", "skipped"):
            raise ValueError("无效筛选决定。")
        with self.connection(write=True) as db:
            self._decide(db, work_id, decision, zotero_library)

    def _decide(self, db, work_id, decision, zotero_library, *, conflict=0):
        work = self._work(db, int(work_id))
        membership = self._membership(db, work["id"])
        if not conflict and membership["decision"] == decision and not membership["reading_conflict"]:
            return
        was_included = self.is_included(db, work["id"], resolved=True)
        self._remember_reading(db, membership)
        db.execute("INSERT INTO reading_event(work_id,origin_id,decision,topic_id) VALUES (?,?,?,?)",
                   (work["id"], int(work_id), decision, self.topic_id))
        db.execute("UPDATE topic_work SET decision=?,reading_conflict=? WHERE topic_id=? AND work_id=?",
                   (decision, conflict, self.topic_id, work["id"]))
        if self.topic_id == 1:
            self._sync_legacy_a(db, work["id"])
        if decision == "included" and zotero_library and not conflict:
            if not was_included or not db.execute(
                    "SELECT 1 FROM zotero_sync WHERE work_id=? AND library=? AND state!='paused'",
                    (work["id"], zotero_library)).fetchone():
                self._queue_zotero(db, work["id"], zotero_library, False)
        elif not self.is_included(db, work["id"]):
            db.execute("""UPDATE zotero_sync SET state='paused', revision=revision+1, fetch_pdf=0
                          WHERE work_id=? AND state!='paused'""", (work["id"],))

    def _reading_state(self, db, work):
        row = db.execute(f"""SELECT decision,reading_conflict,{READING_REVISION} AS revision
                             FROM topic_work tw WHERE topic_id=? AND work_id=?""",
                         (self.topic_id, work)).fetchone()
        if not row:
            raise ValueError("文献不属于当前课题。")
        return row

    def apply_reading(self, revisions=(), decision=None, *, undo=None, zotero_library=None):
        """Validate the whole selection in the same transaction as its events and outbox."""
        stale = "阅读决定或文献已变化，未保存。请刷新后重试。"
        with self.connection(write=True) as db:
            if undo is not None:
                row = db.execute("""SELECT changes FROM reading_action WHERE topic_id=? AND id=?
                                    AND undo_of IS NULL AND NOT EXISTS
                                    (SELECT 1 FROM reading_action WHERE undo_of=?)""",
                                 (self.topic_id, undo, undo)).fetchone()
                if not row:
                    raise ValueError(stale)
                requests = [(item["revision"], item["before"], item["conflict"])
                            for item in json.loads(row["changes"])]
            else:
                if decision not in ("included", "skipped", "pending") or not 1 <= len(revisions) <= 100:
                    raise ValueError("请选择 1 至 100 篇文献和有效决定。")
                requests = [(rev, decision, 0) for rev in revisions]
            changes = []
            seen = set()
            for revision, target, conflict in requests:
                match = re.fullmatch(r"[0-9]+\.([0-9]{1,19})\..+", revision)
                if not match or int(match[1]) >= 2**63 or match[1] in seen:
                    raise ValueError("无效或重复的文献。")
                seen.add(match[1])
                work = int(match[1])
                state = self._reading_state(db, work)
                if state["revision"] != revision:
                    raise ValueError(stale)
                if state["decision"] == target and state["reading_conflict"] == conflict:
                    continue
                self._decide(db, work, target, zotero_library, conflict=conflict)
                changes.append(dict(work=work, before=state["decision"], conflict=state["reading_conflict"],
                                    after=target, restored_conflict=conflict,
                                    revision=self._reading_state(db, work)["revision"]))
            if not changes:
                raise ValueError("所选文献已是该状态，没有更改。")
            return db.execute("INSERT INTO reading_action(topic_id,changes,undo_of) VALUES (?,?,?)",
                              (self.topic_id, json.dumps(changes), undo)).lastrowid

    def reading_actions(self):
        with self.connection() as db:
            return [dict(row, changes=json.loads(row["changes"])) for row in db.execute("""
                SELECT a.*,u.id AS undone FROM reading_action a LEFT JOIN reading_action u ON u.undo_of=a.id
                WHERE a.topic_id=? ORDER BY a.id DESC LIMIT 20""", (self.topic_id,))]

    def add_note(self, work, body):
        if not 0 < work < 2**63 or not 1 <= len(body.strip()) <= 2000:
            raise ValueError("请填写 1 至 2000 字的笔记。")
        with self.connection(write=True) as db:
            self._membership(db, work)
            db.execute("INSERT INTO reading_note(topic_id,work_id,body) VALUES (?,?,?)",
                       (self.topic_id, work, body.strip()))

    @staticmethod
    def _merge_zotero(db, target_id, other_id):
        for row in db.execute("SELECT * FROM zotero_sync WHERE work_id=?", (other_id,)).fetchall():
            current = db.execute("SELECT * FROM zotero_sync WHERE work_id=? AND library=?",
                                 (target_id, row["library"])).fetchone()
            if current is None:
                db.execute("""UPDATE zotero_sync SET work_id=?, state='queued', revision=revision+1
                              WHERE work_id=? AND library=?""", (target_id, other_id, row["library"]))
                continue
            binding = current["item_key"] or row["item_key"]
            conflict = current["conflicting_key"] or row["conflicting_key"]
            if current["item_key"] and row["item_key"] and current["item_key"] != row["item_key"]:
                conflict = conflict or row["item_key"]
            db.execute("""UPDATE zotero_sync SET state=?, revision=revision+1, item_key=?, conflicting_key=?,
                              item_url=NULL, attachment_key=NULL, checked_at=NULL, detail=?, fetch_pdf=?
                          WHERE work_id=? AND library=?""",
                       ("review" if conflict else "queued", binding, conflict,
                        "请在 Zotero 核对原条目，再补同步。" if conflict else "",
                        0 if conflict else max(current["fetch_pdf"], row["fetch_pdf"]),
                        target_id, row["library"]))
            db.execute("DELETE FROM zotero_sync WHERE work_id=? AND library=?", (other_id, row["library"]))

    @staticmethod
    def _queue_zotero(db, work_id, library, fetch_pdf):
        db.execute("""INSERT INTO zotero_sync(work_id,library,fetch_pdf) VALUES (?,?,?)
                      ON CONFLICT(work_id,library) DO UPDATE SET state='queued', revision=revision+1,
                        fetch_pdf=max(zotero_sync.fetch_pdf,excluded.fetch_pdf)
                      WHERE state<>'queued' OR excluded.fetch_pdf>zotero_sync.fetch_pdf""",
                   (work_id, library, int(fetch_pdf)))

    def queue_zotero(self, work_id, library, *, fetch_pdf=False):
        with self.connection(write=True) as db:
            work = self._work(db, work_id)
            membership = self._membership(db, work["id"])
            if membership["decision"] != "included":
                raise ValueError("请先收录这篇文献。")
            if work["identity"] == "review" or membership["reading_conflict"]:
                raise ValueError("请先核对文献身份和阅读决定。")
            self._queue_zotero(db, work["id"], library, fetch_pdf)

    def revise_triage(self, work_id, version, tier, reason):
        reason = reason.strip()
        if tier != "auto" and (tier not in TIERS or not reason or len(reason.encode()) > 1200):
            raise ValueError("修订需要阅读建议和 1 至 1200 字节的理由。")
        with self.connection(write=True) as db:
            current = self.topic(db)
            if current is None or current["version"] != version:
                raise ValueError("主题版本已更新，请重新打开后修订。")
            work = self._work(db, int(work_id))
            self._membership(db, work["id"])
            revisions = """work_id=? AND version IN (SELECT version FROM topic WHERE topic_id=?)"""
            active = db.execute(f"SELECT tier,reason FROM triage_revision WHERE {revisions} AND active",
                                (work["id"], self.topic_id)).fetchall()
            if active and {(row["tier"], row["reason"]) for row in active} == {(tier, reason)}:
                return
            db.execute(f"UPDATE triage_revision SET active=0 WHERE {revisions}", (work["id"], self.topic_id))
            if tier != "auto":
                db.execute(
                    "INSERT INTO triage_revision(work_id,origin_id,version,tier,reason) VALUES (?,?,?,?,?)",
                    (work["id"], int(work_id), version, tier, reason),
                )

    def revise_classification(self, work_id, literature_type, tags, *, expected_snapshot, catalog=False):
        if literature_type not in TYPES:
            raise ValueError("无效的文献一级类型。")
        tags = validate_tags(tags)
        work_id = int(work_id)
        if not 0 < work_id < 2**63:
            raise ValueError("找不到这篇文献。")
        with self.connection(write=True) as db:
            work = self._work(db, work_id)
            if not catalog:
                self._membership(db, work["id"])
            current = classified_work(db.execute(
                f"SELECT {CLASSIFICATION_FIELDS} FROM work {CLASSIFICATION_JOIN} WHERE work.id=?", (work["id"],)
            ).fetchone())
            if current["classification_revision"] and (current["literature_type"], current["tags"]) == (
                    literature_type, tags):
                return
            if work_id != work["id"] or expected_snapshot != classification_snapshot(current):
                raise ValueError("文献分类已在其他页面更新或书目已归并，请重新打开后保存。")
            db.execute("""INSERT INTO classification_revision(work_id,origin_id,literature_type,tags)
                          VALUES (?,?,?,?)""", (work["id"], work_id, literature_type, json.dumps(tags)))

    def _active_citation_run(self, db, *, scheduled=None):
        return db.execute(
            """SELECT 1 FROM citation_run JOIN topic USING(version)
               WHERE topic_id=? AND state IN ('queued','running')
               AND (? IS NULL OR (scheduled_at IS NOT NULL)=?)""", (self.topic_id, scheduled, scheduled),
        ).fetchone()

    def enqueue_citation(self, *, expected_version=None):
        with self.connection(write=True) as db:
            topic = self.topic(db)
            if expected_version is not None and (not topic or expected_version != topic["version"]):
                raise ValueError("主题配置已更新，请重新打开后开始采集。")
            if not topic:
                raise ValueError("请先保存主题。")
            if self._active_run(db) or self._active_citation_run(db):
                raise ValueError("已有采集任务正在运行。")
            seeds = db.execute("SELECT * FROM seed WHERE version=? ORDER BY id", (topic["version"],)).fetchall()
            if not seeds:
                raise ValueError("请先保存课题种子。")
            return self._enqueue_citation(db, topic, seeds)

    @staticmethod
    def _enqueue_citation(db, topic, seeds, *, scheduled_at=None):
        directions = ("forward",) if scheduled_at else DIRECTIONS
        run_id = db.execute(
            """INSERT INTO citation_run(version,start,end,state,scheduled_at)
               VALUES (?,?,?,'queued',?)""",
            (topic["version"], topic["start"], topic["end"], scheduled_at),
        ).lastrowid
        db.executemany(
            """INSERT INTO citation_task(run_id,seed_id,source,direction,state,tracking_reason)
               VALUES (?,?,?,?,'queued',?)""",
            ((run_id, seed["id"], source, direction, seed["tracking_reason"] if scheduled_at else "")
             for seed in seeds for source in SOURCES for direction in directions),
        )
        return run_id

    def schedule_tracking(self, interval, *, now=None):
        """Admit one due round and return the next deadline as a UTC Unix timestamp."""
        tick = datetime.now(UTC).timestamp() if now is None else now
        with self.connection(write=True) as db:
            topic = self.topic(db)
            if not topic:
                return tick + 1
            schedule = db.execute("SELECT interval_seconds,next_due FROM citation_schedule WHERE id=?",
                                  (self.topic_id,)).fetchone()
            # A cadence change may move a future deadline, but an overdue round
            # keeps its original slot until admitted in the same transaction.
            if not schedule or (tick < schedule["next_due"] and schedule["interval_seconds"] != interval):
                deadline = tick + interval
                db.execute(
                    """INSERT INTO citation_schedule VALUES (?,?,?)
                       ON CONFLICT(id) DO UPDATE SET interval_seconds=excluded.interval_seconds,
                                                     next_due=excluded.next_due""",
                    (self.topic_id, interval, deadline),
                )
                return deadline
            deadline = schedule["next_due"]
            if tick < deadline or self._active_citation_run(db):
                return deadline
            seeds = db.execute(
                "SELECT * FROM seed WHERE version=? AND tracking=1 ORDER BY id", (topic["version"],),
            ).fetchall()
            if seeds:
                scheduled_at = datetime.fromtimestamp(deadline, UTC).isoformat(timespec="milliseconds")
                self._enqueue_citation(db, topic, seeds, scheduled_at=scheduled_at)
            deadline = tick + interval
            db.execute("UPDATE citation_schedule SET interval_seconds=?,next_due=? WHERE id=?",
                       (interval, deadline, self.topic_id))
            return deadline

    def tracking_deadline(self, interval):
        with self.connection() as db:
            row = db.execute("SELECT next_due FROM citation_schedule WHERE id=? AND interval_seconds=?",
                             (self.topic_id, interval)).fetchone()
        if row:
            try:
                return datetime.fromtimestamp(row["next_due"], UTC)
            except (OSError, OverflowError, TypeError, ValueError):
                pass
        return None

    def claim_citation(self, *, topic_id=None):
        with self.connection(write=True) as db:
            row = db.execute(
                """SELECT citation_run.*,topic.topic_id FROM citation_run JOIN topic USING(version)
                   WHERE state IN ('queued','running') AND (? IS NULL OR topic_id=?)
                   ORDER BY state='running' DESC,id LIMIT 1""", (topic_id, topic_id),
            ).fetchone()
            if row:
                db.execute(
                    """UPDATE citation_run SET state='running',
                       started_at=coalesce(started_at,strftime('%Y-%m-%dT%H:%M:%fZ','now')) WHERE id=?""",
                    (row["id"],),
                )
            return row

    @staticmethod
    def _citation_tasks(db, run_id):
        return db.execute(
            """SELECT task.*, seed.pmid AS seed_pmid, seed.doi AS seed_doi, seed.title AS seed_title
               FROM citation_task task JOIN seed ON seed.id=task.seed_id
               WHERE task.run_id=? ORDER BY task.seed_id, task.source, task.direction""", (run_id,),
        ).fetchall()

    def citation_tasks(self, run_id):
        with self.connection() as db:
            return self._citation_tasks(db, run_id)

    def save_citation_cursor(self, run_id, seed_id, source, direction, cursor):
        with self.connection(write=True) as db:
            db.execute(
                """UPDATE citation_task SET state='running', cursor=?, total=?
                   WHERE run_id=? AND seed_id=? AND source=? AND direction=?
                     AND state IN ('queued','running') AND cursor IS NULL""",
                (json.dumps(cursor, ensure_ascii=False), cursor.get("total"), run_id, seed_id, source, direction),
            )

    def stage_citation(self, run_id, seed_id, source, direction, records, cursor):
        with self.connection(write=True) as db:
            updated = db.execute(
                """UPDATE citation_task SET state='running', cursor=?, total=?, fetched=fetched+?
                   WHERE run_id=? AND seed_id=? AND source=? AND direction=? AND state IN ('queued','running')
                     AND coalesce(json_extract(cursor,'$.pages'),0)=?
                     AND NOT coalesce(json_extract(cursor,'$.done'),0)""",
                (json.dumps(cursor, ensure_ascii=False), cursor.get("total"), len(records),
                 run_id, seed_id, source, direction, cursor["pages"] - 1),
            ).rowcount
            if not updated:
                return
            db.executemany(
                """INSERT OR IGNORE INTO citation_staging
                   (run_id,seed_id,source,direction,source_key,pmid,doi,title,date,date_basis,journal,url)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                ((run_id, seed_id, source, direction, r.source_key, r.pmid, r.doi, r.title,
                  r.date, r.date_basis, r.journal, r.url) for r in records),
            )

    def fail_citation_task(self, run_id, seed_id, source, direction, message):
        with self.connection(write=True) as db:
            db.execute(
                """UPDATE citation_task SET state='failed', error=?, finished_at=CURRENT_TIMESTAMP,
                       finished_order=(SELECT coalesce(max(finished_order),0)+1 FROM citation_task)
                   WHERE run_id=? AND seed_id=? AND source=? AND direction=? AND state IN ('queued','running')""",
                (message, run_id, seed_id, source, direction),
            )

    def stop_citation_source(self, run_id, source, message):
        with self.connection(write=True) as db:
            db.execute(
                """UPDATE citation_task SET state='failed', error=?, finished_at=CURRENT_TIMESTAMP,
                       finished_order=(SELECT coalesce(max(finished_order),0)+1 FROM citation_task)
                   WHERE run_id=? AND source=? AND state IN ('queued','running')""",
                (message, run_id, source),
            )

    def publish_citation_task(self, run_id, seed_id, source, direction):
        """Resolve staged rows into works and record every discovery path."""
        with self.connection(write=True) as db:
            task = db.execute(
                """SELECT task.*, run.scheduled_at, topic.topic_id FROM citation_task task JOIN citation_run run
                     ON run.id=task.run_id JOIN topic ON topic.version=run.version
                   WHERE task.run_id=? AND task.seed_id=? AND task.source=? AND task.direction=?""",
                (run_id, seed_id, source, direction),
            ).fetchone()
            if task["state"] not in ("queued", "running") or not task["cursor"]:
                return
            cursor = json.loads(task["cursor"])
            if not cursor["done"]:
                return
            state = "truncated" if cursor.get("truncated") else "incomplete" if cursor.get("degraded") else "complete"
            error = cursor.get("note")
            rows = db.execute(
                """SELECT * FROM citation_staging
                   WHERE run_id=? AND seed_id=? AND source=? AND direction=? ORDER BY source_key""",
                (run_id, seed_id, source, direction),
            ).fetchall()
            if state == "complete" and len(rows) != task["total"]:
                state = "incomplete"
                error = ("来源未报告总数，无法核对覆盖。" if task["total"] is None else
                         f"来源报告 {task['total']} 条，采回 {len(rows)} 个不同来源标识。")
            new_count = 0
            for row in rows:
                record = _StagedRecord(row, source)
                linked, created, confirmed = self._resolve(db, record, run_id)
                if created and not task["scheduled_at"]:
                    new_count += 1
                for linked_id in linked:
                    self._attach(db, task["topic_id"], linked_id,
                                 tracking_run=run_id if task["scheduled_at"] else None,
                                 manual_citation_run=None if task["scheduled_at"] else run_id)
                    if task["topic_id"] == 1:
                        self._sync_legacy_a(db, linked_id)
                    db.execute(
                        """INSERT INTO citation_path(run_id,work_id,seed_id,source,direction,confirmed)
                           VALUES (?,?,?,?,?,?) ON CONFLICT(run_id,work_id,seed_id,source,direction) DO UPDATE
                           SET confirmed=max(citation_path.confirmed,excluded.confirmed)""",
                        (run_id, linked_id, seed_id, source, direction, confirmed),
                    )
            if state == "complete" and not rows:
                state = "empty"
            db.execute(
                f"""UPDATE citation_task SET state=?, error=?, new_count=?, finished_at=CURRENT_TIMESTAMP,
                   finished_order=(SELECT coalesce(max(finished_order),0)+1 FROM citation_task),
                   publication_order={NEXT_PUBLICATION_ORDER}
                   WHERE run_id=? AND seed_id=? AND source=? AND direction=?""",
                (state, error, new_count, run_id, seed_id, source, direction),
            )

    def finish_citation(self, run_id):
        with self.connection(write=True) as db:
            run = db.execute("SELECT * FROM citation_run WHERE id=?", (run_id,)).fetchone()
            tasks = db.execute("SELECT state FROM citation_task WHERE run_id=?", (run_id,)).fetchall()
            states = [task["state"] for task in tasks]
            if any(state in ("queued", "running") for state in states):
                return run["state"]
            if all(state == "failed" for state in states):
                state = "failed"
            elif all(state in ("complete", "empty") for state in states):
                state = "complete"
            else:
                state = "partial"
            db.execute(
                """UPDATE citation_task SET unique_count=(
                       SELECT count(*) FROM citation_path path WHERE path.run_id=citation_task.run_id
                         AND path.seed_id=citation_task.seed_id AND path.source=citation_task.source
                         AND path.direction=citation_task.direction)
                   WHERE run_id=?""", (run_id,),
            )
            if run["scheduled_at"]:
                candidates, new_count = self._tracking_counts(db, run_id)
            else:
                candidates = db.execute(
                    "SELECT count(DISTINCT work_id) FROM citation_path WHERE run_id=?", (run_id,)).fetchone()[0]
                new_count = db.execute(
                    "SELECT coalesce(sum(new_count),0) FROM citation_task WHERE run_id=?", (run_id,)).fetchone()[0]
            conflicts = db.execute(
                "SELECT count(*) FROM identity_conflict WHERE run_id=?", (run_id,)).fetchone()[0]
            error = None
            if state != "complete":
                failed = db.execute(
                    """SELECT count(*) FROM citation_task WHERE run_id=? AND state NOT IN ('complete','empty')""",
                    (run_id,),
                ).fetchone()[0]
                error = f"{failed} 组查询未完整成功，结果不完整。"
            db.execute(
                """UPDATE citation_run SET state=?, finished_at=CASE WHEN scheduled_at IS NULL
                   THEN CURRENT_TIMESTAMP ELSE strftime('%Y-%m-%dT%H:%M:%fZ','now') END, candidates=?,
                   new_count=?, conflict_count=?, error=? WHERE id=?""",
                (state, candidates, new_count, conflicts, error, run_id),
            )
            return state

    @staticmethod
    def _tracking_counts(db, run_id):
        return db.execute(
            """SELECT count(DISTINCT path.work_id),
                      count(DISTINCT CASE WHEN tw.first_tracking_run=path.run_id THEN path.work_id END)
               FROM citation_path path JOIN citation_run ON citation_run.id=path.run_id
               JOIN topic USING(version)
               JOIN topic_work tw ON tw.work_id=path.work_id AND tw.topic_id=topic.topic_id
               WHERE path.run_id=?""", (run_id,),
        ).fetchone()

    def fail_citation(self, run_id, message):
        with self.connection(write=True) as db:
            db.execute(
                """UPDATE citation_run SET state='failed', finished_at=CASE WHEN scheduled_at IS NULL
                   THEN CURRENT_TIMESTAMP ELSE strftime('%Y-%m-%dT%H:%M:%fZ','now') END, error=?
                   WHERE id=?""", (message, run_id),
            )

    def retry_citation(self, run_id):
        with self.connection(write=True) as db:
            if self._active_citation_run(db):
                raise ValueError("已有采集任务正在运行。")
            if not db.execute(
                """UPDATE citation_run SET state='queued', error=NULL, finished_at=NULL
                   WHERE id=? AND state IN ('failed','partial')
                     AND version IN (SELECT version FROM topic WHERE topic_id=?)""", (run_id, self.topic_id),
            ).rowcount:
                raise ValueError("找不到可继续的引文采集。")
            db.execute(
                """UPDATE citation_task SET state='queued', error=NULL, finished_at=NULL
                   WHERE run_id=? AND state='failed'""", (run_id,),
            )

    def citation_runs(self, limit=8, *, run_id=None):
        with self.connection() as db:
            citation = CitationHistory(db, self.topic_id, read_only=self.read_only)
            return self._citation_receipts(db, citation, limit, run_id=run_id)

    def single_seed_tracking_receipts(self, pmid, natural):
        """Read the seed's shared forward baseline and the scheduler's verified enqueue."""
        with self.connection() as db:
            citation = CitationHistory(db, self.topic_id)
            groups = defaultdict(dict)
            for (seed_pmid, doi, direction, source), task in citation.first_complete.items():
                if seed_pmid == pmid and direction == "forward":
                    groups[doi][source] = task["run_id"]
            baseline_ids = {next(iter(runs.values())) for runs in groups.values()
                            if runs.keys() == set(SOURCES) and len(set(runs.values())) == 1}
            ids = baseline_ids | ({natural.run_id} if natural else set())
            receipts = {}
            for run_id in ids:
                runs = self._citation_receipts(db, citation, 1, run_id=run_id)
                if not runs or not runs[0]["scheduled_at"]:
                    continue
                run = runs[0]
                tasks = run["tasks"]
                if (len(tasks) == len(SOURCES)
                        and len(run["seeds"]) == 1 and run["seeds"][0]["pmid"] == pmid
                        and {(task["source"], task["direction"]) for task in tasks}
                        == {(source, "forward") for source in SOURCES}):
                    receipts[run_id] = run
            baseline = next((receipts[run_id] for run_id in sorted(baseline_ids)
                             if run_id in receipts and receipts[run_id]["coverage"]["complete"]), None)
            latest = receipts.get(natural.run_id) if natural else None
            if latest:
                try:
                    created = datetime.fromisoformat(latest["created_at"]).replace(tzinfo=UTC).timestamp()
                except (TypeError, ValueError):
                    latest = None
                else:
                    if not natural.started_at <= created <= natural.logged_at:
                        latest = None
            return baseline, latest

    def _citation_receipts(self, db, citation, limit, *, run_id=None, detail_run=None):
        rows = db.execute(
            """SELECT citation_run.* FROM citation_run JOIN topic USING(version)
               WHERE topic_id=? AND (? IS NULL OR id=?) ORDER BY id DESC LIMIT ?""",
            (self.topic_id, run_id, run_id, -1 if limit is None else limit),
        ).fetchall()
        if not rows:
            return []
        intake = ("""observed.arrival,
                     CASE WHEN observed.arrival IN ('citation','tracking') THEN observed.run_id END AS first_citation"""
                  if self.read_only else
                  "NULL AS arrival,coalesce(tw.first_tracking_run,tw.first_manual_citation_run) AS first_citation")
        observed_at = ("observed.observed" if self.read_only else
                       "CASE WHEN NOT tw.observation_unknown THEN observed.observed END")
        works = {row["id"]: dict(row) for row in db.execute(
            f"""WITH observed AS ({self._observations})
                SELECT work.id,work.title,work.date,work.date_basis,
                       {intake}, {observed_at} AS first_observed_at
                FROM {self._memberships} tw JOIN work ON work.id=tw.work_id
                LEFT JOIN observed ON (observed.topic_id,observed.work_id)=(tw.topic_id,tw.work_id)
                WHERE tw.topic_id=? AND EXISTS (SELECT 1 FROM {self._citation_paths} WHERE work_id=work.id)""",
            (self.topic_id,),
        )}
        possible_citations = defaultdict(set)
        if self.read_only:
            for work_id, candidate_run in db.execute(
                """SELECT work_id,run_id FROM reader_first_events
                   WHERE topic_id=? AND arrival IN ('citation','tracking')""", (self.topic_id,),
            ):
                possible_citations[work_id].add(candidate_run)
        runs = []
        for run in rows:
            entry = dict(run)
            tasks = [citation.task_receipt(task) for task in self._citation_tasks(db, run["id"])]
            entry["tasks"] = tasks
            entry["coverage"] = citation.summarize(run, tasks)
            members = []
            for work_id, relations in citation.by_run.get(run["id"], {}).items():
                work = works.get(work_id)
                if not work:
                    continue
                first_citation = work["first_citation"]
                # Older manual receipts did not record which citations created topic memberships.
                if first_citation == run["id"]:
                    intake = "first"
                elif self.read_only:
                    # A known channel does not imply a known first round.
                    # Only rounds still eligible to be first are uncertain.
                    intake = ("unknown" if work["first_observed_at"] is None
                              or run["id"] in possible_citations[work_id] else "existing")
                elif run["scheduled_at"] or all(relation["recorded"] for relation in relations):
                    intake = "existing"
                else:
                    intake = "unknown"
                members.append(dict(work, intake=intake, relations=relations))
            entry["observed_works"] = len(members)
            entry["first_intakes"] = sum(work["intake"] == "first" for work in members)
            entry["unknown_intakes"] = sum(work["intake"] == "unknown" for work in members)
            if detail_run == run["id"]:
                entry["works"] = sorted(members, key=lambda work: work["id"], reverse=True)
            if self.read_only:
                entry["candidates"] = entry["observed_works"]
                entry["new_count"] = entry["first_intakes"]
                entry["conflict_count"] = None
            if run["scheduled_at"]:
                if not self.read_only and run["candidates"] is not None and run["state"] in (
                        "complete", "partial", "failed"):
                    counts = (len(members), entry["first_intakes"])
                    if counts != (run["candidates"], run["new_count"]):
                        entry["finished_counts"] = {"candidates": run["candidates"], "new_count": run["new_count"]}
                        entry["candidates"], entry["new_count"] = counts
                entry["seeds"] = list({
                    task["seed_id"]: {
                        "id": task["seed_id"], "pmid": task["seed_pmid"], "doi": task["seed_doi"],
                        "title": task["seed_title"], "tracking_reason": task["tracking_reason"],
                    } for task in tasks
                }.values())
                for task in tasks:
                    task.pop("new_count")
            runs.append(entry)
        return runs

    @staticmethod
    def _screening_inputs(db, version, engine, history, *, limit=None):
        return db.execute(
            f"""SELECT id,title,identity FROM work
                JOIN topic_work tw ON tw.work_id=work.id
                WHERE tw.topic_id=(SELECT topic_id FROM topic WHERE version=?)
                AND (? OR id IN ({CURRENT_WORKS}))
                AND NOT EXISTS (SELECT 1 FROM triage_result r WHERE r.work_id=work.id
                    AND r.version=? AND r.engine=? AND r.title=work.title AND r.identity=work.identity)
                ORDER BY sort_date DESC,id DESC LIMIT ?""",
            (version, history, version, version, version, engine, limit if limit is not None else -1),
        ).fetchall()

    @staticmethod
    def _save_triage(db, work, version, engine, result, error=""):
        db.execute(
            """INSERT OR IGNORE INTO triage_result
               (work_id,version,engine,title,identity,tier,relevance,category,reason,basis,error)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (work["id"], version, engine, work["title"], work["identity"],
             *triage_payload(result, error)),
        )

    def refresh_triage(self, *, history=False):
        """Fill missing deterministic recommendations without invoking a model."""
        with self.connection() as db:
            topic = self.topic(db)
            if not topic:
                return
            version = topic["version"]
            if not self._screening_inputs(db, version, VERSION, history, limit=1):
                return
        with self.connection(write=True) as db:
            topic = self.topic(db)
            version = topic["version"]
            for work in self._screening_inputs(db, version, VERSION, history):
                result, error = rule_triage(topic, work["title"], work["identity"])
                self._save_triage(db, work, version, VERSION, result, error)

    def screen_one(self, model, *, version=None):
        """Evaluate one candidate outside the write transaction, then check its inputs."""
        with self.connection() as db:
            topic = self.topic(db)
            if not topic or (version is not None and version != topic["version"]):
                return False
            version = topic["version"]
            if db.execute(
                "SELECT 1 FROM triage_result WHERE version=? AND engine=? AND error LIKE '连接失败%'",
                (version, model.version),
            ).fetchone():
                return False
            pending = self._screening_inputs(db, version, model.version, True, limit=1)
        if not pending:
            return False
        work = pending[0]
        error = ""
        if work["identity"] == "review" or not work["title"]:
            result = screen(topic, work["title"], work["identity"])
            error = "书目信息不足，已保留题名规则结果。"
        else:
            try:
                result = model.screen(topic, work["title"])
            except (InvalidJudgment, ModelUnavailable) as failure:
                error = f"连接失败：{failure}" if isinstance(failure, ModelUnavailable) else str(failure)
                result = "review", "unknown", "unknown", error, {"source": "title"}

        with self.connection(write=True) as db:
            latest = self.topic(db)
            current = db.execute("SELECT id,title,identity FROM work WHERE id=?", (work["id"],)).fetchone()
            if latest["version"] == version and current == work:
                self._save_triage(db, work, version, model.version, result, error)
        return True

    def retry_triage(self, version, model_version=None):
        with self.connection(write=True) as db:
            topic = self.topic(db)
            if topic is None or topic["version"] != version:
                raise ValueError("主题版本已更新，请重新打开后重试。")
            db.execute(
                """DELETE FROM triage_result WHERE version=? AND engine IN (?,?)
                   AND error!='' AND error!='书目信息不足，已保留题名规则结果。'""",
                (version, VERSION, model_version),
            )

    @staticmethod
    def _triage_for_view(db, topic, model_version, *, uncached=()):
        results = {}
        if topic is None:
            return results
        version = topic["version"]
        for row in db.execute(
            f"""SELECT r.* FROM triage_result r JOIN work w ON w.id=r.work_id
               WHERE r.version=? AND r.title=w.title AND r.identity=w.identity
                 AND (r.engine=? OR ? IS NULL OR r.engine=?)
               ORDER BY r.engine=? DESC, {TRIAGE_RECENCY}""",
            (version, VERSION, model_version, model_version, VERSION),
        ):
            entry = results.setdefault(row["work_id"], {"revisions": []})
            key = "rule" if row["engine"] == VERSION else "model"
            entry[key] = dict(row)
        for paper in uncached:
            entry = results.setdefault(paper["id"], {"revisions": []})
            if "rule" not in entry:
                result, error = rule_triage(topic, paper["title"], paper["identity"])
                tier, relevance, category, reason, _ = result
                entry["rule"] = dict(version=version, engine=VERSION, tier=tier, relevance=relevance,
                                     category=category, reason=reason, error=error)
        for row in db.execute("""SELECT triage_revision.* FROM triage_revision JOIN topic USING(version)
                                 WHERE active AND topic_id=(SELECT topic_id FROM topic WHERE version=?)
                                 ORDER BY id""", (version,)):
            entry = results.setdefault(row["work_id"], {"revisions": []})
            entry["revisions"].append(dict(row))
        for entry in results.values():
            rule, model = entry.get("rule"), entry.get("model")
            entry["error"] = (model and model["error"]) or (rule and rule["error"]) or ""
            # A model's inability to verify a recommendation is not evidence
            # against a usable title-based suggestion.
            use_model = (model and not model["error"]
                         and (not rule or model["tier"] != "review" or rule["tier"] == "review"))
            entry["auto"] = model if use_model else rule
        return results

    def overview(self, *, day=None, topic_id=None):
        day = day or datetime.now(UTC).date()
        observed_at = ("observed.observed" if self.read_only else
                       "CASE WHEN NOT tw.observation_unknown THEN observed.observed END")
        with self.connection() as db:
            totals = {row["topic_id"]: dict(row) for row in db.execute(
                f"""WITH observed AS ({self._observations})
                    SELECT tw.topic_id, count(*) AS total,
                           sum(tw.decision='pending') AS pending, sum(tw.decision='included') AS included,
                           sum(tw.decision='skipped') AS skipped,
                           sum(CASE WHEN date({observed_at})=?
                                    THEN 1 ELSE 0 END) AS new_count
                    FROM {self._memberships} tw LEFT JOIN observed USING(topic_id,work_id)
                    WHERE (? IS NULL OR tw.topic_id=?)
                    GROUP BY tw.topic_id""", (str(day), topic_id, topic_id))}
            topics = []
            for visible_id in topic_ids(db) if topic_id is None else (topic_id,):
                scoped = self.for_topic(visible_id, db=db)
                topic = scoped.topic(db)
                version = topic["version"] if topic else None
                last = None
                if self.read_only:
                    checks = db.execute(
                        """SELECT run.*, datetime(finished_at) AS observed FROM run JOIN topic USING(version)
                           WHERE topic_id=? AND state='complete'
                           ORDER BY observed DESC, publication_order IS NULL DESC, publication_order DESC LIMIT 2""",
                        (visible_id,),
                    ).fetchall()
                    if checks:
                        last = dict(checks[0])
                        if len(checks) == 2 and last["observed"] == checks[1]["observed"] and (
                            last["publication_order"] is None or last["publication_order"] == checks[1]["publication_order"]
                        ):
                            last["id"] = None
                else:
                    last = db.execute(
                        """SELECT run.* FROM run JOIN topic USING(version)
                           WHERE topic_id=? AND state='complete' ORDER BY datetime(finished_at) DESC,id DESC LIMIT 1""",
                        (visible_id,),
                    ).fetchone()
                point = db.execute("SELECT end FROM checkpoint WHERE version=?", (version,)).fetchone()
                topics.append({"id": visible_id, "topic": topic, "last": last,
                               "checkpoint": point["end"] if point else None,
                               **totals.get(visible_id, dict.fromkeys(
                                   ("total", "pending", "included", "skipped", "new_count"), 0))})
            unique = (db.execute("SELECT count(*) FROM work").fetchone()[0] if topic_id is None
                      else topics[0]["total"])
            return unique, topics

    def catalog(self, *, topic_id=None):
        with self.connection() as db:
            rows = db.execute(f"""SELECT work.id,title,topic_id,{CLASSIFICATION_FIELDS},
                                        (SELECT value FROM identifier WHERE work_id=work.id AND kind='pmid') AS pmid,
                                        (SELECT value FROM identifier WHERE work_id=work.id AND kind='doi') AS doi
                                 FROM work LEFT JOIN {self._memberships} tw ON work.id=tw.work_id
                                 {CLASSIFICATION_JOIN}
                                 WHERE (? IS NULL OR topic_id=?)
                                 ORDER BY work.id DESC,topic_id""", (topic_id, topic_id)).fetchall()
            works = {}
            for row in rows:
                if row["id"] not in works:
                    works[row["id"]] = dict(classified_work(row), topics=[])
                if row["topic_id"] is not None:
                    works[row["id"]]["topics"].append(row["topic_id"])
            return list(works.values())

    def zotero_open_binding(self, work_id, library, *, pdf=False, topic_id=None):
        """Read the saved binding and its authorization in a single snapshot."""
        with self.connection() as db:
            if topic_id is None:
                work = self._work(db, work_id)
            else:
                # Historical aliases lack topic provenance. Scoped URLs use canonical IDs.
                work = db.execute("""SELECT work.* FROM work JOIN reader_topic_work tw ON work.id=tw.work_id
                                     WHERE work.id=? AND tw.topic_id=? AND tw.decision='included'
                                       AND NOT tw.reading_conflict""", (work_id, topic_id)).fetchone()
                if not work:
                    return None
            work_id = work["id"]
            sync = db.execute("""
                SELECT work_id,library,revision,state,item_key,attachment_key,conflicting_key,pmid,doi
                FROM zotero_sync WHERE work_id=? AND library=?
            """, (work_id, library)).fetchone()
            ids = self._identifiers(db, work_id)
            included = topic_id is not None or self.is_included(db, work_id, resolved=True)
            return zotero_binding({"identity": work["identity"], "zotero": sync,
                                   "pmid": ids.get("pmid"), "doi": ids.get("doi"),
                                   "shared_included": included}, pdf=pdf)

    def zotero_inclusions(self, library):
        """Read all topic inclusions and their current-library records in one snapshot."""
        with self.connection() as db:
            topics = {topic_id: self.for_topic(topic_id, db=db).topic(db) for topic_id in topic_ids(db)}
            rows = db.execute("""
                SELECT work.id,work.title,work.identity,tw.topic_id,tw.reading_conflict,
                       pmid.value AS pmid,doi.value AS doi
                FROM topic_work tw JOIN work ON work.id=tw.work_id
                LEFT JOIN identifier pmid ON pmid.work_id=work.id AND pmid.kind='pmid'
                LEFT JOIN identifier doi ON doi.work_id=work.id AND doi.kind='doi'
                WHERE tw.decision='included'
                ORDER BY work.sort_date DESC,work.id DESC,tw.topic_id
            """)
            papers = {}
            for row in rows:
                work_id = row["id"]
                if work_id not in papers:
                    papers[work_id] = {key: row[key] for key in ("id", "title", "identity", "pmid", "doi")}
                    papers[work_id].update(topics=[], reading_conflict=False, shared_included=False)
                paper = papers[work_id]
                topic_id, conflict = row["topic_id"], bool(row["reading_conflict"])
                topic = topics[topic_id]
                paper["topics"].append((topic_id, topic["name"] if topic else "", conflict))
                paper["reading_conflict"] |= conflict
                paper["shared_included"] |= not conflict
            if library:
                for row in db.execute("""
                    SELECT work_id,state,item_key,item_url,attachment_key,conflicting_key,pmid,doi
                    FROM zotero_sync WHERE library=? AND EXISTS (
                        SELECT 1 FROM topic_work WHERE work_id=zotero_sync.work_id
                        AND decision='included' AND NOT reading_conflict)
                """, (library,)):
                    papers[row["work_id"]]["zotero"] = row
            return list(papers.values())

    def view(self, decision, *, history=False, model_version=None, zotero_library=None, with_citations=False,
             citation_detail=None, refresh=True):
        if refresh and not self.read_only:
            self.refresh_triage(history=history)
        with self.connection() as db:
            if self.read_only and citation_detail is not None and not db.execute(
                """SELECT 1 FROM citation_run JOIN topic USING(version) WHERE id=? AND topic_id=?""",
                (citation_detail, self.topic_id),
            ).fetchone():
                raise CitationRunUnavailable
            topic = self.topic(db)
            active_version = topic["version"] if topic else None
            version = None if history else active_version
            citation = CitationHistory(db, self.topic_id, read_only=self.read_only) if with_citations else None
            current_works = WORKS_IN_VERSION.format(paths=self._citation_paths)
            observed_at = ("observed.observed" if self.read_only else
                           "CASE WHEN NOT tw.observation_unknown THEN observed.observed END")
            reader_fields = ("""observed.arrival AS reader_arrival, observed.run_id AS reader_run,
                                 observed.version AS reader_version"""
                             if self.read_only else
                             "NULL AS reader_arrival,NULL AS reader_run,NULL AS reader_version")
            # Recommendation snapshots are owner-only. Never expose monitor data via a shared work.
            summary = "NULL" if self.read_only else """(
                SELECT s.summary FROM discovery_recommendation r
                JOIN monitor_item i ON i.recommendation_id=r.id
                JOIN monitor_assessment_snapshot s ON s.item_id=i.id
                WHERE r.work_id=tw.work_id AND trim(s.summary)!='' ORDER BY s.id DESC LIMIT 1)"""
            revision = "NULL" if self.read_only else READING_REVISION
            rows = db.execute(
                f"""WITH observed AS ({self._observations})
                   SELECT tw.decision, tw.reading_conflict, {revision} AS reading_revision,
                          {summary} AS abstract,
                          (SELECT group_concat(body, char(10)) FROM
                            (SELECT body FROM reading_note WHERE topic_id=tw.topic_id
                             AND work_id=tw.work_id ORDER BY id)) AS notes,
                          tw.first_topic_run,tw.first_tracking_run,{reader_fields},
                          work.id,work.title,work.date,work.date_basis,work.sort_date,work.journal,work.url,
                          work.identity,work.identity_note,work.created_at,work.reader_merge_review,
                          {CLASSIFICATION_FIELDS},
                          (SELECT value FROM identifier WHERE work_id=work.id AND kind='pmid') AS pmid,
                          (SELECT value FROM identifier WHERE work_id=work.id AND kind='doi') AS doi,
                          (SELECT value FROM identifier WHERE work_id=work.id AND kind='source') AS source_key,
                          EXISTS (SELECT 1 FROM topic_selection selected
                                  WHERE selected.topic_id=tw.topic_id AND selected.work_id=work.id) AS manual_selection,
                          first_topic.version AS first_topic_version,
                          first_tracking.version AS first_tracking_version,
                          {observed_at} AS first_observed_at,
                          EXISTS (SELECT 1 FROM {self._memberships} included WHERE included.work_id=work.id
                                  AND (NOT ? OR included.topic_id=tw.topic_id)
                                  AND included.decision='included' AND NOT included.reading_conflict) AS shared_included
                   FROM {self._memberships} tw JOIN work ON work.id=tw.work_id
                   {CLASSIFICATION_JOIN}
                   LEFT JOIN observed ON observed.topic_id=tw.topic_id AND observed.work_id=tw.work_id
                   LEFT JOIN run first_topic ON first_topic.id=tw.first_topic_run
                   LEFT JOIN citation_run first_tracking ON first_tracking.id=tw.first_tracking_run
                   WHERE tw.topic_id=? AND (? IS NULL OR work.id IN ({current_works}))
                   ORDER BY work.sort_date DESC, work.id DESC""",
                (self.read_only, self.topic_id, version, version, version),
            ).fetchall()
            zotero = {row["work_id"]: dict(row) for row in db.execute(f"""
                SELECT * FROM zotero_sync WHERE library=? AND (NOT ? OR EXISTS (
                    SELECT 1 FROM {self._memberships} WHERE work_id=zotero_sync.work_id
                    AND topic_id=? AND decision='included' AND NOT reading_conflict))
            """, (zotero_library, self.read_only, self.topic_id))} if zotero_library else {}
            counts = Counter()
            for paper in rows:
                counts[paper["decision"]] += 1
            runs = db.execute("""SELECT run.* FROM run JOIN topic USING(version)
                                 WHERE topic_id=? ORDER BY id DESC LIMIT ?""",
                              (self.topic_id, -1 if history else 12)).fetchall()
            if self.read_only:
                new = {row["id"]: row for row in db.execute(
                    """WITH first_pubmed AS (
                           SELECT * FROM reader_first_events WHERE topic_id=? AND arrival='topic'
                       )
                       SELECT run.id,
                              sum(intake.arrival IS 'topic' AND intake.run_id IS run.id) AS added,
                              max(intake.work_id IS NULL OR (intake.run_id IS NULL AND first_pubmed.run_id IS NOT NULL))
                                  AS uncertain
                       FROM run JOIN topic USING(version) JOIN discovery ON discovery.run_id=run.id
                       JOIN reader_topic_work tw ON (tw.topic_id,tw.work_id)=(topic.topic_id,discovery.work_id)
                       LEFT JOIN reader_intake intake ON (intake.topic_id,intake.work_id)=(tw.topic_id,tw.work_id)
                       LEFT JOIN first_pubmed ON (first_pubmed.work_id,first_pubmed.run_id)=(discovery.work_id,run.id)
                       WHERE topic.topic_id=? AND run.state='complete'
                       GROUP BY run.id""", (self.topic_id, self.topic_id)
                )}
                runs = [dict(run, new_count=0, new_count_uncertain=False) if run["id"] not in new else
                        dict(run, new_count=new[run["id"]]["added"], new_count_uncertain=new[run["id"]]["uncertain"])
                        for run in runs]
            pubmed_paths = db.execute(
                """SELECT discovery.work_id, run.version, run.kind, run.start, run.end,
                          max(run.id) AS run_id, group_concat(run.id) AS run_ids
                   FROM discovery JOIN run ON run.id=discovery.run_id JOIN topic USING(version)
                   WHERE topic_id=? AND (? IS NULL OR run.version=?) AND (NOT ? OR run.state='complete')
                   GROUP BY discovery.work_id, run.version, run.kind, run.start, run.end
                   ORDER BY run_id DESC""",
                (self.topic_id, version, version, self.read_only),
            ).fetchall()
            citation_paths = db.execute(
                f"""SELECT path.work_id, citation_run.version, citation_run.start, citation_run.end,
                          path.seed_id, path.source, path.direction,
                          (citation_run.scheduled_at IS NOT NULL) AS scheduled,
                          max(citation_run.id) AS run_id, group_concat(citation_run.id) AS run_ids,
                          seed.pmid AS seed_pmid, seed.doi AS seed_doi, seed.title AS seed_title
                   FROM {self._citation_paths} path JOIN citation_run ON citation_run.id=path.run_id
                   JOIN topic ON topic.version=citation_run.version
                   JOIN seed ON seed.id=path.seed_id
                   WHERE topic_id=? AND (? IS NULL OR citation_run.version=?)
                   GROUP BY path.work_id, citation_run.version, citation_run.start, citation_run.end,
                            path.seed_id, path.source, path.direction, scheduled
                   ORDER BY run_id DESC""",
                (self.topic_id, version, version),
            ).fetchall()
            discoveries = {}
            for row in db.execute("SELECT work_id FROM topic_selection WHERE topic_id=?", (self.topic_id,)):
                discoveries[row["work_id"]] = [{"kind": "recommendation"}]
            citation_windows = {}
            for row in pubmed_paths:
                discoveries.setdefault(row["work_id"], []).append({
                    "kind": "pubmed", "version": row["version"], "run_kind": row["kind"],
                    "start": row["start"], "end": row["end"], "run_id": row["run_id"],
                    "run_ids": sorted(map(int, row["run_ids"].split(","))),
                })
            for row in citation_paths:
                previous = citation_windows.get(row["work_id"])
                if previous is None or row["run_id"] > previous[2]:
                    citation_windows[row["work_id"]] = (row["start"], row["end"], row["run_id"])
                path = {
                    "kind": "citation", "version": row["version"], "source": row["source"],
                    "direction": row["direction"], "seed_id": row["seed_id"], "scheduled": row["scheduled"],
                    "seed_pmid": row["seed_pmid"], "seed_doi": row["seed_doi"], "seed_title": row["seed_title"],
                    "start": row["start"], "end": row["end"], "run_id": row["run_id"],
                    "run_ids": sorted(map(int, row["run_ids"].split(","))),
                }
                if citation:
                    path["relation"] = citation.relations.get((*seed_direction(row), row["work_id"]))
                discoveries.setdefault(row["work_id"], []).append(path)
            papers = []
            screening = self._triage_for_view(db, topic, model_version, uncached=rows if self.read_only or not refresh else ())
            for row in rows:
                paper = classified_work(row)
                if zotero_library:
                    paper["zotero"] = zotero.get(row["id"])
                if self.read_only:
                    paper["arrival"] = (row["reader_arrival"]
                                        if history or row["reader_version"] in (None, version) else None)
                elif row["first_topic_version"] is not None and (history or row["first_topic_version"] == version):
                    paper["arrival"] = "topic"
                elif row["first_tracking_version"] is not None and (history or row["first_tracking_version"] == version):
                    paper["arrival"] = "tracking"
                elif row["manual_selection"]:
                    paper["arrival"] = "recommendation"
                else:
                    paper["arrival"] = None
                paper["triage"] = screening.get(row["id"], {"auto": None, "revisions": [], "error": ""})
                if row["reading_conflict"]:
                    paper["reading_events"] = db.execute(
                        "SELECT * FROM reading_event WHERE work_id=? AND topic_id=? ORDER BY id",
                        (row["id"], self.topic_id)).fetchall()
                window = citation_windows.get(row["id"])
                if window:
                    paper["bucket"] = bucket_for(
                        row["date"], date.fromisoformat(window[0]), date.fromisoformat(window[1]))
                else:
                    paper["bucket"] = ""
                if decision in ("all", paper["decision"]):
                    papers.append(paper)
            collected = db.execute("SELECT 1 FROM checkpoint WHERE version=?", (active_version,)).fetchone()
            if not collected:
                collected = db.execute(
                    """SELECT 1 FROM citation_run WHERE version=? AND state IN ('complete','partial')""",
                    (active_version,),
                ).fetchone()
            result = (topic, counts, papers, runs, discoveries, collected is not None)
            if citation:
                return (*result, self._citation_receipts(db, citation, None if history else 8,
                                                         detail_run=citation_detail))
            return result


class _StagedRecord:
    def __init__(self, row, source):
        self.source = source
        self.source_key = row["source_key"]
        self.pmid = row["pmid"]
        self.doi = row["doi"]
        self.title = row["title"]
        self.date = row["date"]
        self.date_basis = row["date_basis"]
        self.journal = row["journal"]
        self.url = row["url"]
        self.sort_date = row["date"] if len(row["date"]) == 10 else (row["date"] + "-00-00"
                                                                    if len(row["date"]) == 4 else "")
