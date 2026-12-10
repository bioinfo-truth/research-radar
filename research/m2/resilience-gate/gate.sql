CREATE SCHEMA m2;

CREATE TABLE m2.scheduler_clock (
    singleton boolean PRIMARY KEY CHECK (singleton),
    first_due date NOT NULL,
    through_day date NOT NULL CHECK (through_day >= first_due),
    protocol_digest text NOT NULL
);

CREATE TABLE m2.schedule_window (
    due_day date PRIMARY KEY,
    status text NOT NULL CHECK (status IN ('queued','running','retry','complete','failed')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    retry_on date,
    result jsonb
);

CREATE TABLE m2.audit (
    sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    component text NOT NULL,
    event text NOT NULL,
    subject text NOT NULL,
    details jsonb NOT NULL
);

CREATE TABLE m2.search_cursor (
    name text PRIMARY KEY,
    covered_until date NOT NULL,
    generation integer NOT NULL DEFAULT 0
);

CREATE TABLE m2.search_result (
    name text REFERENCES m2.search_cursor NOT NULL,
    pmid text NOT NULL,
    PRIMARY KEY (name, pmid)
);

CREATE TABLE m2.outbox (
    name text PRIMARY KEY,
    supports_key boolean NOT NULL,
    message_key text NOT NULL UNIQUE,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','retryable','pending_confirmation','delivered')),
    receipt text,
    CHECK ((state='delivered') = (receipt IS NOT NULL))
);

CREATE TABLE m2.send_attempt (
    name text REFERENCES m2.outbox NOT NULL,
    attempt integer NOT NULL,
    classification text NOT NULL CHECK (classification IN ('unconfirmed','rejected','acknowledged')),
    receipt text,
    PRIMARY KEY (name, attempt),
    CHECK ((classification='acknowledged') = (receipt IS NOT NULL))
);

CREATE TABLE m2.receiver_attempt (
    name text NOT NULL,
    attempt integer NOT NULL,
    outcome text NOT NULL,
    wire_key text,
    PRIMARY KEY (name, attempt)
);

CREATE TABLE m2.receiver_delivery (
    name text NOT NULL,
    receipt text NOT NULL,
    wire_key text,
    PRIMARY KEY (name, receipt),
    UNIQUE (name, wire_key)
);
