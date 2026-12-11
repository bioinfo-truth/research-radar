CREATE SCHEMA rr;
SET search_path = rr, pg_catalog;

CREATE TABLE topic (
    id uuid PRIMARY KEY,
    active_version integer
);

CREATE TABLE topic_member (
    topic_id uuid REFERENCES topic NOT NULL,
    actor_id uuid NOT NULL,
    role text NOT NULL CHECK (role IN ('owner', 'editor', 'viewer')),
    PRIMARY KEY (topic_id, actor_id)
);

CREATE TABLE topic_config_version (
    topic_id uuid REFERENCES topic NOT NULL,
    version integer NOT NULL CHECK (version > 0),
    config jsonb NOT NULL CHECK (jsonb_typeof(config) = 'object'),
    digest text NOT NULL CHECK (digest ~ '^[a-f0-9]{64}$'),
    created_by uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (topic_id, version)
);

ALTER TABLE topic ADD FOREIGN KEY (id, active_version)
    REFERENCES topic_config_version (topic_id, version);

CREATE FUNCTION forbid_config_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'configuration versions are immutable' USING ERRCODE = '55000';
END;
$$;

CREATE TRIGGER immutable_topic_config
    BEFORE UPDATE OR DELETE ON topic_config_version
    FOR EACH ROW EXECUTE FUNCTION forbid_config_change();

CREATE TABLE paper (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE paper_identifier (
    scheme text NOT NULL CHECK (scheme IN ('pmid', 'pmcid', 'doi')),
    value text NOT NULL CHECK (value <> ''),
    paper_id uuid REFERENCES paper NOT NULL,
    PRIMARY KEY (scheme, value)
);

CREATE TABLE paper_source (
    source text NOT NULL,
    native_id text NOT NULL,
    paper_id uuid REFERENCES paper NOT NULL,
    PRIMARY KEY (source, native_id)
);

CREATE TABLE paper_observation (
    source text NOT NULL,
    native_id text NOT NULL,
    body_digest text NOT NULL CHECK (body_digest ~ '^[a-f0-9]{64}$'),
    observed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, native_id, body_digest),
    FOREIGN KEY (source, native_id) REFERENCES paper_source
);

CREATE TABLE topic_paper (
    topic_id uuid NOT NULL,
    paper_id uuid REFERENCES paper NOT NULL,
    config_version integer NOT NULL,
    decision text NOT NULL CHECK (decision IN ('included', 'excluded', 'review')),
    PRIMARY KEY (topic_id, paper_id, config_version),
    FOREIGN KEY (topic_id, config_version) REFERENCES topic_config_version
);

CREATE TABLE source_cursor (
    id uuid PRIMARY KEY,
    topic_id uuid NOT NULL,
    config_version integer NOT NULL,
    source text NOT NULL,
    query_digest text NOT NULL CHECK (query_digest ~ '^[a-f0-9]{64}$'),
    lane text NOT NULL CHECK (lane IN ('backfill', 'incremental')),
    covered_until date NOT NULL,
    generation bigint NOT NULL DEFAULT 0 CHECK (generation >= 0),
    UNIQUE (topic_id, config_version, source, query_digest, lane),
    UNIQUE (id, topic_id, config_version, source),
    FOREIGN KEY (topic_id, config_version) REFERENCES topic_config_version
);

CREATE TABLE collection_run (
    id uuid PRIMARY KEY,
    cursor_id uuid NOT NULL,
    topic_id uuid NOT NULL,
    config_version integer NOT NULL,
    source text NOT NULL,
    window_start date NOT NULL,
    window_end date NOT NULL CHECK (window_end > window_start),
    expected_generation bigint NOT NULL CHECK (expected_generation >= 0),
    status text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'complete', 'failed')),
    next_page integer NOT NULL DEFAULT 0 CHECK (next_page >= 0),
    continuation_hint text,
    scan_epoch integer NOT NULL DEFAULT 0 CHECK (scan_epoch >= 0),
    UNIQUE (cursor_id, window_start, window_end, expected_generation),
    UNIQUE (id, topic_id, config_version, source),
    FOREIGN KEY (cursor_id, topic_id, config_version, source)
        REFERENCES source_cursor (id, topic_id, config_version, source)
);

CREATE TABLE collection_page (
    run_id uuid REFERENCES collection_run NOT NULL,
    scan_epoch integer NOT NULL CHECK (scan_epoch >= 0),
    ordinal integer NOT NULL CHECK (ordinal >= 0),
    response_digest text NOT NULL CHECK (response_digest ~ '^[a-f0-9]{64}$'),
    is_final boolean NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, scan_epoch, ordinal)
);

CREATE TABLE evidence (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL,
    topic_id uuid NOT NULL,
    config_version integer NOT NULL,
    scan_epoch integer NOT NULL,
    ordinal integer NOT NULL,
    source text NOT NULL,
    native_id text NOT NULL,
    body_digest text NOT NULL,
    observed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, scan_epoch, ordinal, source, native_id, body_digest),
    FOREIGN KEY (run_id, topic_id, config_version, source)
        REFERENCES collection_run (id, topic_id, config_version, source),
    FOREIGN KEY (run_id, scan_epoch, ordinal) REFERENCES collection_page,
    FOREIGN KEY (source, native_id, body_digest) REFERENCES paper_observation
);

CREATE FUNCTION record_page(
    target_run uuid, expected_epoch integer, page_ordinal integer,
    digest text, next_hint text, final_page boolean
) RETURNS boolean LANGUAGE plpgsql SET search_path = rr, pg_catalog AS $$
DECLARE
    run collection_run%ROWTYPE;
    prior collection_page%ROWTYPE;
BEGIN
    SELECT * INTO STRICT run FROM collection_run WHERE id = target_run FOR UPDATE;
    IF run.scan_epoch <> expected_epoch THEN
        RAISE EXCEPTION 'stale scan epoch' USING ERRCODE = '40001';
    END IF;

    SELECT * INTO prior FROM collection_page
        WHERE run_id = target_run AND scan_epoch = expected_epoch AND ordinal = page_ordinal;
    IF FOUND THEN
        IF prior.response_digest <> digest OR prior.is_final <> final_page THEN
            RAISE EXCEPTION 'page identity reused with different content' USING ERRCODE = '22000';
        END IF;
        RETURN false;
    END IF;

    IF run.status <> 'running' OR run.next_page <> page_ordinal THEN
        RAISE EXCEPTION 'invalid page transition' USING ERRCODE = '40001';
    END IF;
    IF final_page AND next_hint IS NOT NULL THEN
        RAISE EXCEPTION 'final page has a continuation hint' USING ERRCODE = '22000';
    END IF;

    INSERT INTO collection_page (run_id, scan_epoch, ordinal, response_digest, is_final)
        VALUES (target_run, expected_epoch, page_ordinal, digest, final_page);
    IF final_page THEN
        UPDATE source_cursor
            SET covered_until = greatest(covered_until, run.window_end), generation = generation + 1
            WHERE id = run.cursor_id AND generation = run.expected_generation
                AND covered_until >= run.window_start;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'stale cursor generation or incomplete coverage' USING ERRCODE = '40001';
        END IF;
    END IF;

    UPDATE collection_run
        SET next_page = next_page + 1, continuation_hint = next_hint,
            status = CASE WHEN final_page THEN 'complete' ELSE 'running' END
        WHERE id = target_run;
    RETURN true;
END;
$$;
