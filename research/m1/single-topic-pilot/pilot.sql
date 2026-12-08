CREATE TABLE rr.pilot_page (
    run_id uuid NOT NULL,
    scan_epoch integer NOT NULL,
    ordinal integer NOT NULL,
    requested_marker text NOT NULL,
    reported_count integer NOT NULL CHECK (reported_count >= 0),
    response_digest text NOT NULL,
    payload bytea NOT NULL,
    PRIMARY KEY (run_id, scan_epoch, ordinal),
    FOREIGN KEY (run_id, scan_epoch, ordinal) REFERENCES rr.collection_page,
    CHECK (response_digest = encode(sha256(payload), 'hex'))
);
