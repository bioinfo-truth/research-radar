import json
from collections import defaultdict

from psycopg import IsolationLevel

from store import SOURCES, TOPIC, VERSION, config_row, connect, digest
from verify import check


def export_results(version):
    with connect() as conn:
        conn.read_only = True
        conn.isolation_level = IsolationLevel.REPEATABLE_READ
        pinned = config_row(conn, version)
        windows = conn.execute(
            """SELECT c.lane, r.window_start::text AS start, r.window_end::text AS end
               FROM rr.collection_run r JOIN rr.source_cursor c ON c.id=r.cursor_id
               WHERE r.topic_id=%s AND r.config_version=%s
               GROUP BY c.lane,r.window_start,r.window_end
               HAVING count(*)=%s AND bool_and(r.status='complete')
               ORDER BY r.window_end,r.window_start,c.lane""",
            (TOPIC, version, len(SOURCES)),
        ).fetchall()
        all_ids = set()
        for window in windows:
            window["sources"], window_ids = get_sources(conn, version, window)
            window["new"] = sorted(window_ids - all_ids)
            all_ids.update(window_ids)
        return {"config_version": version, "config_sha256": pinned["digest"], "unique_ids": sorted(all_ids),
                "read_only": conn.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"],
                "windows": windows}


def get_sources(conn, version, window):
    params = (TOPIC, version, window["lane"], window["start"], window["end"])
    pages = conn.execute(
        """SELECT r.source,r.id::text AS run_id,c.scan_epoch AS epoch,c.ordinal,p.requested_marker AS marker,
                  c.response_digest AS sha256,p.payload,c.is_final
           FROM rr.collection_run r JOIN rr.source_cursor s ON s.id=r.cursor_id
           JOIN rr.collection_page c ON c.run_id=r.id
           JOIN rr.pilot_page p ON p.run_id=c.run_id AND p.scan_epoch=c.scan_epoch AND p.ordinal=c.ordinal
           WHERE r.topic_id=%s AND r.config_version=%s AND s.lane=%s AND r.window_start=%s AND r.window_end=%s
           ORDER BY r.source,c.scan_epoch,c.ordinal""",
        params,
    ).fetchall()
    observations = conn.execute(
        """SELECT e.source, e.native_id, i.value AS pmid, e.ordinal, e.run_id::text AS run_id,
                  e.scan_epoch AS epoch,e.body_digest AS sha256
           FROM rr.collection_run r JOIN rr.source_cursor c ON c.id=r.cursor_id
           JOIN rr.evidence e ON e.run_id=r.id
           JOIN rr.paper_source s ON s.source=e.source AND s.native_id=e.native_id
           JOIN rr.paper_identifier i ON i.paper_id=s.paper_id AND i.scheme='pmid'
           JOIN rr.topic_paper t ON t.topic_id=r.topic_id AND t.config_version=r.config_version
                                AND t.paper_id=s.paper_id AND t.decision='included'
           WHERE r.topic_id=%s AND r.config_version=%s AND c.lane=%s AND r.window_start=%s AND r.window_end=%s
           ORDER BY e.source,i.value,e.ordinal""",
        params,
    ).fetchall()
    sources = defaultdict(lambda: {"pages": [], "observations": []})
    page_digests = {}
    for page in pages:
        raw = bytes(page.pop("payload"))
        check(digest(raw) == page["sha256"], "page bytes do not match acquisition receipt")
        page["payload"] = json.loads(raw)
        page_digests[(page["run_id"], page["epoch"], page["ordinal"])] = page["sha256"]
        sources[page.pop("source")]["pages"].append(page)
    for row in observations:
        check(page_digests[(row["run_id"], row["epoch"], row["ordinal"])] == row["sha256"], "orphan source observation")
        sources[row.pop("source")]["observations"].append(row)
    return dict(sources), {row["pmid"] for row in observations}


def cursor_snapshot(lane, end):
    with connect() as conn:
        conn.read_only = True
        return conn.execute(
            """SELECT r.source,r.status,r.next_page,c.covered_until::text,c.generation,
                      r.continuation_hint AS next_marker,
                      (SELECT array_agg(ordinal ORDER BY ordinal) FROM rr.collection_page p WHERE p.run_id=r.id) AS pages,
                      (SELECT count(*) FROM rr.evidence e WHERE e.run_id=r.id) AS observations
               FROM rr.collection_run r JOIN rr.source_cursor c ON c.id=r.cursor_id
               WHERE r.topic_id=%s AND r.config_version=%s AND c.lane=%s AND r.window_end=%s
               ORDER BY r.source""",
            (TOPIC, VERSION, lane, end),
        ).fetchall()
