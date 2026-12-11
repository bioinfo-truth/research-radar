#!/usr/bin/env bash
set -euo pipefail

: "${RR_M0_TEST_DATABASE_URL:?Set this to a disposable PostgreSQL database after loading schema.sql.}"

db() {
    psql -X -v ON_ERROR_STOP=1 "$RR_M0_TEST_DATABASE_URL" "$@"
}

wait_for_activity() {
    local condition=$1
    local attempt
    for attempt in {1..40}; do
        if [[ $(db -Atc "SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE $condition)") == t ]]; then
            return 0
        fi
        sleep 0.1
    done
    return 1
}

db <<'SQL'
INSERT INTO rr.topic (id) VALUES ('10000000-0000-0000-0000-000000000001');
INSERT INTO rr.topic_config_version (topic_id, version, config, digest, created_by)
VALUES ('10000000-0000-0000-0000-000000000001', 1, '{}', repeat('a', 64), '10000000-0000-0000-0000-000000000002');
INSERT INTO rr.source_cursor (id, topic_id, config_version, source, query_digest, lane, covered_until)
VALUES ('10000000-0000-0000-0000-000000000003', '10000000-0000-0000-0000-000000000001', 1,
        'pubmed', repeat('a', 64), 'incremental', '2025-01-01');
INSERT INTO rr.collection_run (id, cursor_id, topic_id, config_version, source, window_start, window_end, expected_generation)
VALUES ('10000000-0000-0000-0000-000000000004', '10000000-0000-0000-0000-000000000003',
        '10000000-0000-0000-0000-000000000001', 1, 'pubmed', '2025-01-01', '2025-01-02', 0),
       ('10000000-0000-0000-0000-000000000005', '10000000-0000-0000-0000-000000000003',
        '10000000-0000-0000-0000-000000000001', 1, 'pubmed', '2025-01-01', '2025-01-03', 0);
SQL

(export PGAPPNAME=rr_m0_d_winner; db <<'SQL'
BEGIN;
SELECT rr.record_page('10000000-0000-0000-0000-000000000004', 0, 0, repeat('a', 64), NULL, true);
SELECT pg_sleep(5);
COMMIT;
SQL
) &
winner=$!

wait_for_activity "application_name='rr_m0_d_winner' AND wait_event='PgSleep'"

(export PGAPPNAME=rr_m0_d_loser; db <<'SQL'
DO $$
BEGIN
    PERFORM rr.record_page('10000000-0000-0000-0000-000000000005', 0, 0, repeat('b', 64), NULL, true);
    RAISE EXCEPTION 'stale concurrent run committed';
EXCEPTION WHEN serialization_failure THEN
    RAISE NOTICE 'Observed serialization failure for stale concurrent run';
END;
$$;
SQL
) &
loser=$!

wait_for_activity "application_name='rr_m0_d_loser' AND wait_event_type='Lock'"
wait "$winner"
wait "$loser"

db <<'SQL'
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM rr.source_cursor
        WHERE id = '10000000-0000-0000-0000-000000000003'
            AND generation = 1 AND covered_until = '2025-01-02'
    ) OR EXISTS (
        SELECT 1 FROM rr.collection_page WHERE run_id = '10000000-0000-0000-0000-000000000005'
    ) OR NOT EXISTS (
        SELECT 1 FROM rr.collection_run WHERE id = '10000000-0000-0000-0000-000000000004' AND status = 'complete'
    ) THEN
        RAISE EXCEPTION 'concurrent cursor state differs from expected';
    END IF;
END;
$$;
SELECT 'PASS observed two competing transactions, one cursor advance and no committed stale page';
SQL
