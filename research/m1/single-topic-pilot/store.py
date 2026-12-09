import json
import os
from datetime import date, timedelta
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from verify import check, digest, parse_page

SOURCES = ("pubmed", "europe_pmc")
ROOT = Path(__file__).parent
NATIVE_RETEST = os.environ.get("RR_M2_NATIVE_RETEST") == "1"
fixture_path = Path(os.environ["RR_M2_RETEST_FIXTURE"]) if NATIVE_RETEST else ROOT / "fixture.json"
FIXTURE_BYTES = fixture_path.read_bytes()
FIXTURE = json.loads(FIXTURE_BYTES)
VERSION = FIXTURE["config_version"]
DATABASE_HOST = "127.0.0.1" if NATIVE_RETEST else "postgres"
DATABASE = f"postgresql://postgres@{DATABASE_HOST}/app?connect_timeout=3"


class FixturePageInterrupted(RuntimeError):
    pass


def stable_id(*parts):
    return uuid5(NAMESPACE_URL, "/".join(("research-radar-m1-fixture", *map(str, parts))))


TOPIC = stable_id("topic")


def canonical_json(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()


def configuration():
    config = {key: value for key, value in FIXTURE.items() if key != "rows"}
    config.update(sources=list(SOURCES), fixture_sha256=digest(FIXTURE_BYTES))
    return config


def connect(*, autocommit=False):
    return psycopg.connect(DATABASE, row_factory=dict_row, autocommit=autocommit)


def config_row(conn, version):
    row = conn.execute(
        "SELECT config, digest FROM rr.topic_config_version WHERE topic_id=%s AND version=%s",
        (TOPIC, version),
    ).fetchone()
    check(row is not None and row["config"] == configuration(), "unknown or mismatched fixture configuration")
    check(row["digest"] == digest(canonical_json(row["config"])), "configuration digest mismatch")
    return row


def initialize():
    config = configuration()
    with connect() as conn:
        conn.execute("INSERT INTO rr.topic(id) VALUES (%s) ON CONFLICT DO NOTHING", (TOPIC,))
        conn.execute(
            """INSERT INTO rr.topic_config_version(topic_id,version,config,digest,created_by)
               VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (TOPIC, VERSION, Jsonb(config), digest(canonical_json(config)), stable_id("actor")),
        )
        config_row(conn, VERSION)
        conn.execute("UPDATE rr.topic SET active_version=%s WHERE id=%s", (VERSION, TOPIC))


def window_plan(conn, request, config):
    mode = request["mode"]
    check(mode in ("history", "scheduled", "resume"), "unknown collection mode")
    if mode == "history":
        return "backfill", date.fromisoformat(config["history_start"]), date.fromisoformat(config["history_end"])

    end = date.fromisoformat(request["logical_end"])
    history_end = date.fromisoformat(config["history_end"])
    if mode == "scheduled":
        check(request["timer_seconds"] == config["timer_seconds"], "schedule interval differs from pinned configuration")
    historical = conn.execute(
        "SELECT covered_until FROM rr.source_cursor WHERE topic_id=%s AND config_version=%s AND lane='backfill'",
        (TOPIC, request["version"]),
    ).fetchall()
    check(len(historical) == len(SOURCES) and all(r["covered_until"] == history_end for r in historical),
          "all history sources must complete before incremental collection")
    saved = conn.execute(
        """SELECT DISTINCT window_start FROM rr.collection_run r JOIN rr.source_cursor c ON c.id=r.cursor_id
           WHERE r.topic_id=%s AND r.config_version=%s AND c.lane='incremental' AND r.window_end=%s""",
        (TOPIC, request["version"], end),
    ).fetchall()
    check(len(saved) <= 1, "sources disagree on the window start")
    if saved:
        return "incremental", saved[0]["window_start"], end
    check(mode != "resume", "cannot resume a window that has never started")

    state = conn.execute(
        "SELECT min(covered_until) AS watermark FROM rr.source_cursor WHERE topic_id=%s AND config_version=%s AND lane='incremental'",
        (TOPIC, request["version"]),
    ).fetchone()
    watermark = state["watermark"] or history_end
    check(end == watermark + timedelta(days=1), "fixture tick must advance by one day")
    start = max(date.fromisoformat(config["history_start"]), watermark - timedelta(days=config["lookback_days"]))
    return "incremental", start, end


def get_run(conn, source, version, lane, start, end, config):
    cursor = stable_id(version, lane, source)
    run = stable_id(version, lane, source, start, end)
    origin = date.fromisoformat(config["history_start"] if lane == "backfill" else config["history_end"])
    with conn.transaction():
        conn.execute(
            """INSERT INTO rr.source_cursor(id,topic_id,config_version,source,query_digest,lane,covered_until)
               VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (cursor, TOPIC, version, source, digest(canonical_json([config["tag"], source])), lane, origin),
        )
        state = conn.execute("SELECT covered_until,generation FROM rr.source_cursor WHERE id=%s FOR UPDATE", (cursor,)).fetchone()
        existing = conn.execute("SELECT id FROM rr.collection_run WHERE id=%s", (run,)).fetchone()
        if existing is None:
            check(start <= state["covered_until"] < end, "source window is non-contiguous or already covered")
            conn.execute(
                """INSERT INTO rr.collection_run(id,cursor_id,topic_id,config_version,source,window_start,window_end,expected_generation)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                (run, cursor, TOPIC, version, source, start, end, state["generation"]),
            )
    return run


def fixture_page(source, start, end, marker, config):
    ids = sorted(row["id"] for row in FIXTURE["rows"] if (
        row["tag"] == config["tag"] and source in row["sources"]
        and start.isoformat() <= row["indexed"] < end.isoformat() and row["visible"] <= end.isoformat()
    ))
    if source == "pubmed":
        offset = marker
    else:
        offset = 0 if marker == "*" else int(marker.removeprefix("p:"))
    hits = ids[offset:offset + config["page_size"]]
    if source == "pubmed":
        return {"esearchresult": {"count": str(len(ids)), "retstart": str(offset), "idlist": hits}}
    next_offset = offset + len(hits)
    return {
        "request": {"cursorMark": marker}, "hitCount": len(ids),
        "nextCursorMark": f"p:{next_offset}" if next_offset < len(ids) else None,
        "resultList": {"result": [{"source": "MED", "id": item, "pmid": item} for item in hits]},
    }


def save_observation(conn, run, version, source, epoch, ordinal, record):
    scheme, value = record.canonical_key.split(":", 1)
    check(scheme == "pmid", "fixture profiles only canonical PubMed identifiers")
    paper = stable_id(scheme, value)
    conn.execute("INSERT INTO rr.paper(id) VALUES (%s) ON CONFLICT DO NOTHING", (paper,))
    conn.execute("INSERT INTO rr.paper_identifier VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", (scheme, value, paper))
    conn.execute("INSERT INTO rr.paper_source VALUES (%s,%s,%s) ON CONFLICT DO NOTHING", (source, record.source_key, paper))
    linked = conn.execute(
        """SELECT i.paper_id AS canonical, s.paper_id AS native FROM rr.paper_identifier i, rr.paper_source s
           WHERE i.scheme=%s AND i.value=%s AND s.source=%s AND s.native_id=%s""",
        (scheme, value, source, record.source_key),
    ).fetchone()
    check(linked["canonical"] == paper == linked["native"], "source or canonical record aliases another paper")
    conn.execute(
        "INSERT INTO rr.paper_observation(source,native_id,body_digest) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
        (source, record.source_key, record.body_sha256),
    )
    conn.execute("INSERT INTO rr.topic_paper VALUES (%s,%s,%s,'included') ON CONFLICT DO NOTHING", (TOPIC, paper, version))
    conn.execute(
        """INSERT INTO rr.evidence(id,run_id,topic_id,config_version,scan_epoch,ordinal,source,native_id,body_digest)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (stable_id(run, epoch, ordinal, record.source_key), run, TOPIC, version, epoch,
         ordinal, source, record.source_key, record.body_sha256),
    )


def apply_page(conn, run, epoch, ordinal, source, version, marker, payload, config, interrupt):
    raw = canonical_json(payload)
    sha = digest(raw)
    count, records, next_marker = parse_page(source, payload, marker, sha)
    with conn.transaction():
        conn.execute("SELECT id FROM rr.collection_run WHERE id=%s FOR UPDATE", (run,)).fetchone()
        prior = conn.execute(
            "SELECT is_final FROM rr.collection_page WHERE run_id=%s AND scan_epoch=%s AND ordinal=%s", (run, epoch, ordinal),
        ).fetchone()
        if prior:
            return conn.execute(
                "SELECT rr.record_page(%s,%s,%s,%s,NULL,%s) AS applied", (run, epoch, ordinal, sha, prior["is_final"]),
            ).fetchone()["applied"]

        seen = {row["native_id"] for row in conn.execute(
            "SELECT native_id FROM rr.evidence WHERE run_id=%s AND scan_epoch=%s", (run, epoch),
        )}
        counts = conn.execute(
            "SELECT DISTINCT reported_count FROM rr.pilot_page WHERE run_id=%s AND scan_epoch=%s", (run, epoch),
        ).fetchall()
        check(all(row["reported_count"] == count for row in counts), "provider count drift")
        ids = {record.source_key for record in records}
        check(len(ids) == len(records) <= config["page_size"] and not (seen & ids), "duplicate or oversized source page")
        returned = len(seen) + len(ids)
        check(0 <= returned <= count <= 100, "bounded fixture hit count exceeded")
        final = returned == count
        past_markers = conn.execute(
            "SELECT requested_marker FROM rr.pilot_page WHERE run_id=%s AND scan_epoch=%s", (run, epoch),
        ).fetchall()
        check(final or (ids and next_marker is not None and next_marker != marker
              and str(next_marker) not in {row["requested_marker"] for row in past_markers}), "truncated or stuck pagination")
        conn.execute(
            "SELECT rr.record_page(%s,%s,%s,%s,%s,%s)",
            (run, epoch, ordinal, sha, None if final else str(next_marker), final),
        )
        conn.execute(
            "INSERT INTO rr.pilot_page VALUES (%s,%s,%s,%s,%s,%s,%s)", (run, epoch, ordinal, str(marker), count, sha, raw),
        )
        for record in records:
            save_observation(conn, run, version, source, epoch, ordinal, record)
        if interrupt:
            raise FixturePageInterrupted(f"{source} ordinal {ordinal} before commit")
    return True


def collect_source(conn, request, config, source, lane, start, end):
    version = request["version"]
    run = get_run(conn, source, version, lane, start, end, config)
    result = {"committed_pages": 0, "duplicate_pages": 0, "resumed_at": None}
    while True:
        row = conn.execute(
            "SELECT status,scan_epoch,next_page,continuation_hint FROM rr.collection_run WHERE id=%s", (run,),
        ).fetchone()
        if row["status"] == "complete":
            return result
        ordinal = row["next_page"]
        if result["resumed_at"] is None:
            result["resumed_at"] = ordinal
        hint = row["continuation_hint"]
        marker = (int(hint) if hint else 0) if source == "pubmed" else (hint or "*")
        payload = fixture_page(source, start, end, marker, config)
        arguments = (conn, run, row["scan_epoch"], ordinal, source, version, marker, payload, config)
        interrupted = request.get("interrupt") == [source, ordinal]
        if apply_page(*arguments, interrupt=interrupted):
            result["committed_pages"] += 1
        if request.get("duplicate_page") == [source, ordinal]:
            check(not apply_page(*arguments, interrupt=False), "identical duplicate page was applied")
            result["duplicate_pages"] += 1


def collect_window(request):
    with connect(autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (str(TOPIC),))
        config = config_row(conn, request["version"])["config"]
        lane, start, end = window_plan(conn, request, config)
        return {"lane": lane, "start": str(start), "end": str(end), "sources": {
            source: collect_source(conn, request, config, source, lane, start, end) for source in SOURCES
        }}
