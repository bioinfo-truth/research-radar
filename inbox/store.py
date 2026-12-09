"""Topic revisions, run receipts, and the SQLite inbox."""

import json
import sqlite3
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta

from .pubmed import BATCH_SIZE, ONE_DAY

FIELDS = ("name", "scope", "criteria", "query", "start", "end")
SCHEMA = """
CREATE TABLE IF NOT EXISTS topic (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    scope TEXT NOT NULL,
    criteria TEXT NOT NULL,
    query TEXT NOT NULL,
    start TEXT NOT NULL,
    end TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run (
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
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_run ON run ((1))
    WHERE state IN ('queued', 'running');
CREATE TABLE IF NOT EXISTS checkpoint (
    version INTEGER PRIMARY KEY REFERENCES topic,
    end TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper (
    pmid TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    date TEXT NOT NULL,
    sort_date TEXT NOT NULL,
    journal TEXT NOT NULL,
    decision TEXT NOT NULL DEFAULT 'pending' CHECK (decision IN ('pending', 'included', 'skipped'))
);
CREATE TABLE IF NOT EXISTS discovery (
    run_id INTEGER NOT NULL REFERENCES run,
    pmid TEXT NOT NULL REFERENCES paper,
    PRIMARY KEY (run_id, pmid)
);
CREATE INDEX IF NOT EXISTS discovery_by_pmid ON discovery (pmid);
CREATE TABLE IF NOT EXISTS batch (
    run_id INTEGER NOT NULL REFERENCES run,
    offset INTEGER NOT NULL,
    sha TEXT NOT NULL,
    PRIMARY KEY (run_id, offset)
);
CREATE TABLE IF NOT EXISTS staging (
    run_id INTEGER NOT NULL REFERENCES run,
    pmid TEXT NOT NULL,
    title TEXT NOT NULL,
    date TEXT NOT NULL,
    sort_date TEXT NOT NULL,
    journal TEXT NOT NULL,
    PRIMARY KEY (run_id, pmid)
);
"""


def validate_topic(fields):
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


class Store:
    def __init__(self, path):
        self.path = path
        with self.connection() as db:
            db.executescript("PRAGMA journal_mode=WAL;\n" + SCHEMA)

    @contextmanager
    def connection(self, *, write=False):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    @staticmethod
    def topic(db):
        return db.execute("SELECT * FROM topic ORDER BY version DESC LIMIT 1").fetchone()

    def save(self, fields, expected_version=None):
        values = validate_topic(fields)
        with self.connection(write=True) as db:
            current = self.topic(db)
            version = current["version"] if current else 0
            if expected_version is not None and expected_version != version:
                raise ValueError("主题已在另一个页面更新，请重新打开后保存。")
            if current and values == tuple(current[field] for field in FIELDS):
                return version
            return db.execute(
                "INSERT INTO topic (name,scope,criteria,query,start,end) VALUES (?,?,?,?,?,?)", values,
            ).lastrowid

    def enqueue(self, kind, *, today=None, expected_version=None):
        with self.connection(write=True) as db:
            topic = self.topic(db)
            if expected_version is not None and (not topic or expected_version != topic["version"]):
                raise ValueError("主题配置已更新，请重新打开后开始回溯。")
            if db.execute("SELECT 1 FROM run WHERE state IN ('queued','running')").fetchone():
                if kind == "incremental":
                    return None
                raise ValueError("已有采集任务正在运行。")
            if not topic:
                if kind == "incremental":
                    return None
                raise ValueError("请先保存主题。")
            version = topic["version"]
            start = date.fromisoformat(topic["start"])
            end = date.fromisoformat(topic["end"]) + ONE_DAY
            if kind == "incremental":
                point = db.execute("SELECT end FROM checkpoint WHERE version=?", (version,)).fetchone()
                if not point:
                    return None
                watermark = date.fromisoformat(point["end"])
                end = today or datetime.now(UTC).date()
                if end <= watermark:
                    return None
                start = max(start, watermark - timedelta(days=min(7, (watermark - start).days)))
                if db.execute("""SELECT 1 FROM run WHERE version=? AND kind=? AND start=? AND end=?
                                 AND state='failed'""", (version, kind, str(start), str(end))).fetchone():
                    return None
            return db.execute(
                "INSERT INTO run(version,kind,start,end,state) VALUES (?,?,?,?,'queued')",
                (version, kind, str(start), str(end)),
            ).lastrowid

    def retry(self, run_id):
        with self.connection(write=True) as db:
            if db.execute("SELECT 1 FROM run WHERE state IN ('queued','running')").fetchone():
                raise ValueError("已有采集任务正在运行。")
            if not db.execute(
                "UPDATE run SET state='queued', error=NULL, finished_at=NULL WHERE id=? AND state='failed'", (run_id,),
            ).rowcount:
                raise ValueError("找不到可继续的采集任务。")

    def claim(self):
        with self.connection(write=True) as db:
            row = db.execute(
                """SELECT run.*, topic.query FROM run JOIN topic USING(version)
                   WHERE state IN ('queued','running') ORDER BY id LIMIT 1""",
            ).fetchone()
            if row:
                db.execute("UPDATE run SET state='running' WHERE id=?", (row["id"],))
            return row

    def snapshot(self, run_id, pmids, sha):
        with self.connection(write=True) as db:
            db.execute("UPDATE run SET pmids=?,search_sha=? WHERE id=?", (json.dumps(pmids), sha, run_id))

    def stage(self, run_id, offset, papers, sha):
        with self.connection(write=True) as db:
            db.executemany("INSERT INTO staging VALUES (?,?,?,?,?,?)", (
                (run_id, p.pmid, p.title, p.date, p.sort_date, p.journal) for p in papers
            ))
            db.execute("INSERT INTO batch VALUES (?,?,?)", (run_id, offset, sha))
            db.execute("UPDATE run SET next_offset=? WHERE id=?", (offset + len(papers), run_id))

    def complete(self, run_id):
        with self.connection(write=True) as db:
            job = db.execute("SELECT * FROM run WHERE id=?", (run_id,)).fetchone()
            pmids = json.loads(job["pmids"])
            staged = db.execute("SELECT pmid FROM staging WHERE run_id=?", (run_id,)).fetchall()
            offsets = db.execute("SELECT offset FROM batch WHERE run_id=?", (run_id,)).fetchall()
            if (job["next_offset"] != len(pmids) or {s["pmid"] for s in staged} != set(pmids)
                    or {row["offset"] for row in offsets} != set(range(0, len(pmids), BATCH_SIZE))):
                raise RuntimeError("书目批次尚未完整。")
            added, changed = db.execute(
                """SELECT count(*) FILTER (WHERE p.pmid IS NULL),
                          count(*) FILTER (WHERE (p.title,p.date,p.sort_date,p.journal)
                                              <> (s.title,s.date,s.sort_date,s.journal))
                   FROM staging s LEFT JOIN paper p USING(pmid) WHERE run_id=?""", (run_id,),
            ).fetchone()
            db.execute(
                """INSERT INTO paper(pmid,title,date,sort_date,journal)
                   SELECT pmid,title,date,sort_date,journal FROM staging WHERE run_id=?
                   ON CONFLICT(pmid) DO UPDATE SET title=excluded.title,date=excluded.date,
                   sort_date=excluded.sort_date,journal=excluded.journal""", (run_id,),
            )
            db.executemany("INSERT INTO discovery VALUES (?,?)", ((run_id, pmid) for pmid in pmids))
            db.execute("DELETE FROM staging WHERE run_id=?", (run_id,))
            db.execute(
                """INSERT INTO checkpoint VALUES (?,?)
                   ON CONFLICT(version) DO UPDATE SET end=max(checkpoint.end,excluded.end)""",
                (job["version"], job["end"]),
            )
            db.execute(
                """UPDATE run SET state='complete', finished_at=CURRENT_TIMESTAMP, new_count=?,changed_count=?
                   WHERE id=?""", (added, changed, run_id),
            )

    def fail(self, run_id, message):
        with self.connection(write=True) as db:
            db.execute(
                "UPDATE run SET state='failed', finished_at=CURRENT_TIMESTAMP,error=? WHERE id=?", (message, run_id),
            )

    def decide(self, pmid, decision):
        if decision not in ("pending", "included", "skipped"):
            raise ValueError("无效筛选决定。")
        with self.connection(write=True) as db:
            if not db.execute("UPDATE paper SET decision=? WHERE pmid=?", (decision, pmid)).rowcount:
                raise ValueError("找不到这篇文献。")

    def view(self, decision, *, history=False):
        with self.connection() as db:
            topic = self.topic(db)
            active_version = topic["version"] if topic else None
            version = None if history else active_version
            rows = db.execute(
                """SELECT * FROM paper WHERE ? IS NULL OR pmid IN (
                       SELECT discovery.pmid FROM discovery JOIN run ON run.id=discovery.run_id
                       WHERE run.version=?
                   ) ORDER BY sort_date DESC,pmid DESC""", (version, version),
            )
            counts = Counter()
            papers = []
            for paper in rows:
                counts[paper["decision"]] += 1
                if decision in ("all", paper["decision"]):
                    papers.append(paper)
            runs = db.execute("SELECT * FROM run ORDER BY id DESC LIMIT 12").fetchall()
            paths = db.execute(
                """SELECT pmid,version,kind,start,end,max(run.id) AS id
                   FROM discovery JOIN run ON run.id=discovery.run_id
                   JOIN paper USING(pmid) WHERE (?='all' OR decision=?)
                       AND (? IS NULL OR version=?)
                   GROUP BY pmid,version,kind,start,end ORDER BY id DESC""",
                (decision, decision, version, version),
            )
            discoveries = {}
            for row in paths:
                discoveries.setdefault(row["pmid"], []).append(row)
            collected = db.execute("SELECT 1 FROM checkpoint WHERE version=?", (active_version,)).fetchone()
            return topic, counts, papers, runs, discoveries, collected is not None
