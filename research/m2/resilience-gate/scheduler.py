import asyncio

from psycopg.types.json import Jsonb
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError, WorkflowAlreadyStartedError

from common import PROTOCOL, PROTOCOL_SHA, audit, events, require
from export import export_results
from pilot import client, run_request, start
from store import VERSION, connect

SCHEDULE = PROTOCOL["schedule"]


def place_clock():
    first = SCHEDULE["first_due"]
    with connect() as conn:
        conn.execute("INSERT INTO m2.scheduler_clock VALUES (true,%s,%s,%s)", (first, first, PROTOCOL_SHA))


def advance_clock(day):
    with connect() as conn:
        row = conn.execute(
            "UPDATE m2.scheduler_clock SET through_day=%s WHERE singleton AND through_day<%s RETURNING through_day",
            (day, day),
        ).fetchone()
        require(row is not None, "the test clock must advance strictly")


def claim_next(read_clock=None):
    with connect() as conn:
        clock = conn.execute("SELECT * FROM m2.scheduler_clock WHERE singleton FOR UPDATE").fetchone()
        require(clock and clock["protocol_digest"] == PROTOCOL_SHA, "schedule does not match frozen protocol")
        if read_clock is not None:
            through = read_clock(conn)
            if through is None:
                return None
            if through > clock["through_day"]:
                conn.execute("UPDATE m2.scheduler_clock SET through_day=%s WHERE singleton", (through,))
                clock["through_day"] = through
        new = conn.execute(
            """INSERT INTO m2.schedule_window(due_day,status)
               SELECT day::date,'queued' FROM generate_series(%s::date,%s::date,interval '1 day') AS calendar(day)
               ON CONFLICT (due_day) DO NOTHING RETURNING due_day""",
            (clock["first_due"], clock["through_day"]),
        ).fetchall()
        for row in sorted(new, key=lambda item: item["due_day"]):
            audit(conn, "scheduler", "discovered", row["due_day"], {"through": str(clock["through_day"])})

        item = conn.execute(
            "SELECT * FROM m2.schedule_window WHERE status<>'complete' ORDER BY due_day LIMIT 1 FOR UPDATE"
        ).fetchone()
        if item is None or item["status"] == "failed":
            return None
        if item["status"] == "retry" and item["retry_on"] > clock["through_day"]:
            return None
        if item["status"] == "running":
            return item
        item = conn.execute(
            """UPDATE m2.schedule_window SET status='running',attempts=attempts+1,retry_on=NULL
               WHERE due_day=%s RETURNING *""", (item["due_day"],),
        ).fetchone()
        audit(conn, "scheduler", "claimed", item["due_day"], {"attempt": item["attempts"]})
        return item


def settle(item, status, outcome, retry_on=None):
    with connect() as conn:
        changed = conn.execute(
            """UPDATE m2.schedule_window SET status=%s,retry_on=%s,result=%s
               WHERE due_day=%s AND attempts=%s AND status='running' RETURNING due_day""",
            (status, retry_on, Jsonb(outcome), item["due_day"], item["attempts"]),
        ).fetchone()
        require(changed is not None, "stale settlement cannot modify a newer attempt")
        audit(conn, "scheduler", status, item["due_day"], {"attempt": item["attempts"], "result": outcome})


async def execute(connection, item, fixture_interruption=True):
    day = str(item["due_day"])
    attempt = item["attempts"]
    identifier = f"m2-schedule-{day}-{attempt}"
    request = run_request("scheduled" if attempt == 1 else "resume", day)
    if fixture_interruption and attempt == 1 and day == SCHEDULE["interrupted"]:
        request["interrupt"] = ["europe_pmc", 1]
    try:
        handle = await start(connection, identifier, request)
    except WorkflowAlreadyStartedError:
        handle = connection.get_workflow_handle(identifier)
    try:
        result = await asyncio.wait_for(handle.result(), timeout=85)
    except WorkflowFailureError as exc:
        cause = exc.cause
        while cause is not None and not isinstance(cause, ApplicationError):
            cause = getattr(cause, "cause", None)
        failure = cause.type if cause is not None else "workflow_failure"
        if failure == "FixturePageInterrupted" and day == SCHEDULE["interrupted"] and attempt == 1:
            settle(item, "retry", {"failure": failure}, SCHEDULE["pending_retry_available"])
        else:
            settle(item, "failed", {"failure": failure})
        return
    settle(item, "complete", result)


async def scheduler_loop(read_clock=None, *, fixture_interruption=True, shutdown=None):
    connection = await client()
    with connect() as conn:
        audit(conn, "scheduler", "boot", "calendar", {})
    while shutdown is None or not shutdown.is_set():
        item = claim_next(read_clock)
        if item:
            await execute(connection, item, fixture_interruption)
        else:
            await asyncio.sleep(0.25)


def schedule_rows():
    with connect() as conn:
        conn.read_only = True
        return conn.execute(
            "SELECT due_day::text,status,attempts,retry_on::text,result FROM m2.schedule_window ORDER BY due_day",
        ).fetchall()


def business_snapshot():
    return {"windows": schedule_rows(), "projection": export_results(VERSION)}


def wait_for_eligible_rows(expected):
    rows = schedule_rows()
    result = {row["due_day"]: (row["status"], row["attempts"]) for row in rows}
    if any(status == "failed" for status, _ in result.values()):
        raise AssertionError("a scheduled window has failed permanently")
    return rows if result == expected else None


def boot_count():
    return sum(entry["event"] == "boot" for entry in events("scheduler"))


async def seed_history():
    from store import initialize

    initialize()
    connection = await client()
    handle = await start(connection, "m2-history-seed", run_request("history"))
    await asyncio.wait_for(handle.result(), timeout=75)
    place_clock()
