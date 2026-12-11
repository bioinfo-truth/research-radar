SET search_path = rr, pg_catalog;
BEGIN;
DO $$
DECLARE
    topic_a uuid := '00000000-0000-0000-0000-000000000001';
    topic_b uuid := '00000000-0000-0000-0000-000000000002';
    author uuid := '00000000-0000-0000-0000-000000000003';
    article uuid := '00000000-0000-0000-0000-000000000004';
    distinct_article uuid := '00000000-0000-0000-0000-000000000005';
    old_cursor uuid := '00000000-0000-0000-0000-000000000006';
    new_cursor uuid := '00000000-0000-0000-0000-000000000007';
    run_a uuid := '00000000-0000-0000-0000-000000000008';
    stale_run uuid := '00000000-0000-0000-0000-000000000009';
    gap_run uuid := '00000000-0000-0000-0000-000000000010';
    evidence_id uuid := '00000000-0000-0000-0000-000000000011';
    fixture_digest text := repeat('a', 64);
    distinct_digest text := repeat('b', 64);
BEGIN
    INSERT INTO topic (id) VALUES (topic_a), (topic_b);
    INSERT INTO topic_member VALUES (topic_a, author, 'owner');
    INSERT INTO topic_config_version (topic_id, version, config, digest, created_by) VALUES
        (topic_a, 1, '{"query":"fixture-a"}', fixture_digest, author),
        (topic_a, 2, '{"query":"fixture-b"}', distinct_digest, author),
        (topic_b, 1, '{"query":"fixture-c"}', fixture_digest, author);
    UPDATE topic SET active_version = 1 WHERE id = topic_a;

    INSERT INTO paper (id) VALUES (article), (distinct_article);
    INSERT INTO paper_identifier VALUES ('pmid', '42', article);
    INSERT INTO paper_source VALUES ('pubmed', '42', article), ('europepmc', 'MED:42', article);
    INSERT INTO paper_observation (source, native_id, body_digest) VALUES
        ('pubmed', '42', fixture_digest), ('europepmc', 'MED:42', distinct_digest);
    INSERT INTO topic_paper VALUES (topic_a, article, 1, 'included'), (topic_b, article, 1, 'excluded');
    INSERT INTO topic_paper VALUES (topic_a, article, 1, 'included') ON CONFLICT DO NOTHING;
    IF (SELECT count(DISTINCT paper_id) FROM paper_source) <> 1 OR
       (SELECT count(*) FROM paper_observation) <> 2 OR
       (SELECT count(*) FROM topic_paper) <> 2 THEN
        RAISE EXCEPTION 'source merge or separate topic link invariant failed';
    END IF;
    BEGIN
        INSERT INTO paper_identifier VALUES ('pmid', '42', distinct_article);
        RAISE EXCEPTION 'conflicting canonical identifier accepted';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;

    INSERT INTO source_cursor (id, topic_id, config_version, source, query_digest, lane, covered_until) VALUES
        (old_cursor, topic_a, 1, 'pubmed', fixture_digest, 'incremental', '2025-01-01'),
        (new_cursor, topic_a, 2, 'pubmed', distinct_digest, 'incremental', '2025-01-01');
    INSERT INTO collection_run
        (id, cursor_id, topic_id, config_version, source, window_start, window_end, expected_generation) VALUES
        (run_a, old_cursor, topic_a, 1, 'pubmed', '2025-01-01', '2025-01-03', 0),
        (stale_run, old_cursor, topic_a, 1, 'pubmed', '2025-01-01', '2025-01-04', 0),
        (gap_run, old_cursor, topic_a, 1, 'pubmed', '2025-01-04', '2025-01-05', 1);
    INSERT INTO collection_run
        (id, cursor_id, topic_id, config_version, source, window_start, window_end, expected_generation)
        VALUES (distinct_article, old_cursor, topic_a, 1, 'pubmed', '2025-01-01', '2025-01-03', 0)
        ON CONFLICT (cursor_id, window_start, window_end, expected_generation) DO NOTHING;
    IF FOUND THEN
        RAISE EXCEPTION 'duplicate logical run accepted';
    END IF;

    IF NOT record_page(run_a, 0, 0, fixture_digest, 'fixture-continuation', false) OR
       record_page(run_a, 0, 0, fixture_digest, 'fixture-continuation', false) THEN
        RAISE EXCEPTION 'duplicate page receipt changed state';
    END IF;
    BEGIN
        PERFORM record_page(run_a, 0, 0, distinct_digest, 'fixture-continuation', false);
        RAISE EXCEPTION 'nonidentical retry accepted';
    EXCEPTION WHEN data_exception THEN NULL;
    END;
    INSERT INTO evidence (id, run_id, topic_id, config_version, scan_epoch, ordinal, source, native_id, body_digest)
        VALUES (evidence_id, run_a, topic_a, 1, 0, 0, 'pubmed', '42', fixture_digest);
    BEGIN
        UPDATE evidence SET topic_id = topic_b WHERE id = evidence_id;
        RAISE EXCEPTION 'cross-topic evidence allowed';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;
    BEGIN
        UPDATE evidence SET source = 'europepmc', native_id = 'MED:42', body_digest = distinct_digest
            WHERE id = evidence_id;
        RAISE EXCEPTION 'wrong source attached to run';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;

    UPDATE topic SET active_version = 2 WHERE id = topic_a;
    BEGIN
        UPDATE topic_config_version SET config = '{}' WHERE topic_id = topic_a AND version = 1;
        RAISE EXCEPTION 'historical config overwritten';
    EXCEPTION WHEN object_not_in_prerequisite_state THEN NULL;
    END;
    BEGIN
        PERFORM record_page(run_a, 0, 1, distinct_digest, NULL, true);
        RAISE EXCEPTION 'simulated transaction failure' USING ERRCODE = 'RR001';
    EXCEPTION WHEN SQLSTATE 'RR001' THEN NULL;
    END;
    IF (SELECT covered_until FROM source_cursor WHERE id = old_cursor) <> DATE '2025-01-01' OR
       (SELECT next_page FROM collection_run WHERE id = run_a) <> 1 OR
       (SELECT count(*) FROM collection_page WHERE run_id = run_a) <> 1 THEN
        RAISE EXCEPTION 'failed transaction advanced cursor or lost page checkpoint';
    END IF;

    IF NOT record_page(run_a, 0, 1, distinct_digest, NULL, true) OR
       record_page(run_a, 0, 1, distinct_digest, NULL, true) THEN
        RAISE EXCEPTION 'final page was not idempotent';
    END IF;
    IF (SELECT (covered_until, generation) FROM source_cursor WHERE id = old_cursor) <>
        (DATE '2025-01-03', 1::bigint) OR
       (SELECT covered_until FROM source_cursor WHERE id = new_cursor) <> DATE '2025-01-01' OR
       (SELECT config_version FROM collection_run WHERE id = run_a) <> 1 THEN
        RAISE EXCEPTION 'configuration change contaminated in-flight run or new cursor';
    END IF;

    BEGIN
        PERFORM record_page(stale_run, 0, 0, fixture_digest, NULL, true);
        RAISE EXCEPTION 'stale cursor advanced';
    EXCEPTION WHEN serialization_failure THEN NULL;
    END;
    BEGIN
        PERFORM record_page(gap_run, 0, 0, fixture_digest, NULL, true);
        RAISE EXCEPTION 'incomplete coverage advanced';
    EXCEPTION WHEN serialization_failure THEN NULL;
    END;
    IF EXISTS (SELECT 1 FROM collection_page WHERE run_id IN (stale_run, gap_run)) THEN
        RAISE EXCEPTION 'rejected cursor has a committed page receipt';
    END IF;
END;
$$;
SELECT 'PASS duplicate run, cross-source identity, cursor rollback, stale/gap guard, immutable config and scoped evidence' AS verification;
ROLLBACK;
