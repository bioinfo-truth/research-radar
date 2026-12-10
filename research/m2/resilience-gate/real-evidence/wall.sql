CREATE TABLE m2.wall_calendar (
    due_day date PRIMARY KEY,
    due_at timestamptz NOT NULL UNIQUE
);

CREATE TABLE m2.wall_trace (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor text NOT NULL,
    event text NOT NULL,
    subject text NOT NULL,
    at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE FUNCTION m2.trace_scheduler() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.component = 'scheduler' THEN
        INSERT INTO m2.wall_trace(actor,event,subject) VALUES ('scheduler',NEW.event,NEW.subject);
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER observe_scheduler AFTER INSERT ON m2.audit
FOR EACH ROW EXECUTE FUNCTION m2.trace_scheduler();
