import asyncio
import json
import signal
import sys
from datetime import date, timedelta, timezone

from common import require
from gate import wait_for
from scheduler import SCHEDULE, boot_count, business_snapshot, schedule_rows, scheduler_loop, wait_for_eligible_rows
from store import canonical_json, connect, digest

DAYS = tuple(sorted(SCHEDULE["expected_attempts"])[:3])
OFFSETS_S = (8, 27, 41)
LATER = DAYS[1:]


def as_utc(timestamp):
    return timestamp.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def calendar():
    with connect() as conn:
        conn.read_only = True
        return conn.execute("SELECT due_day::text,due_at FROM m2.wall_calendar ORDER BY due_day").fetchall()


def mark(event, subject="calendar", actor="controller"):
    with connect() as conn:
        return conn.execute(
            "INSERT INTO m2.wall_trace(actor,event,subject) VALUES (%s,%s,%s) RETURNING at", (actor, event, subject),
        ).fetchone()["at"]


def open_calendar():
    with connect() as conn:
        base = conn.execute("SELECT clock_timestamp() AS at").fetchone()["at"]
        for day, seconds in zip(DAYS, OFFSETS_S, strict=True):
            conn.execute("INSERT INTO m2.wall_calendar VALUES (%s,%s)", (date.fromisoformat(day), base + timedelta(seconds=seconds)))
    return [{"day": row["due_day"], "scheduled_utc": as_utc(row["due_at"])} for row in calendar()]


def eligible_through(conn):
    return conn.execute(
        "SELECT max(due_day) AS through FROM m2.wall_calendar WHERE due_at <= clock_timestamp()",
    ).fetchone()["through"]


async def serve():
    shutdown = asyncio.Event()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, shutdown.set)
    await scheduler_loop(eligible_through, fixture_interruption=False, shutdown=shutdown)
    mark("graceful_exit", actor="process")


def wait_while_stopped():
    def crossed():
        with connect() as conn:
            conn.read_only = True
            return conn.execute(
                "SELECT clock_timestamp() >= max(due_at) + interval '1 second' AS crossed FROM m2.wall_calendar",
            ).fetchone()["crossed"]

    wait_for(crossed)
    snapshot = schedule_rows()
    require([r["due_day"] for r in snapshot] == [DAYS[0]], "a due window materialized while the scheduler was stopped")
    at = mark("outage_observed")
    return {"observed_utc": as_utc(at), "absent_due_days": list(LATER), "persisted_windows": snapshot}


def seconds_between(end, start):
    return round((end - start).total_seconds(), 1)


def proof():
    require(boot_count() == 3, "expected initial process, recovery process and one post-recovery restart")
    result = business_snapshot()
    require([(r["due_day"], r["status"], r["attempts"]) for r in result["windows"]] ==
            [(day, "complete", 1) for day in DAYS], "wrong final calendar reconciliation")
    require([w["end"] for w in result["projection"]["windows"]] == ["2025-01-04", *DAYS], "wrong durable projection")
    with connect() as conn:
        conn.read_only = True
        trace = conn.execute("SELECT actor,event,subject,at FROM m2.wall_trace ORDER BY seq").fetchall()

    def one(event, subject="calendar"):
        rows = [r["at"] for r in trace if r["event"] == event and r["subject"] == subject]
        require(len(rows) == 1, f"expected one wall event {event}/{subject}")
        return rows[0]

    boots = [r["at"] for r in trace if r["event"] == "boot"]
    stop_request = one("stop_requested")
    stopped = one("stop_confirmed")
    restart_request = one("restart_requested")
    observed = one("outage_observed")
    require(stop_request <= stopped < observed <= restart_request <= boots[1], "unexpected ordering of outage markers")
    exits = [r["at"] for r in trace if r["event"] == "graceful_exit"]
    require(len(exits) == 2 and stop_request <= exits[0] <= stopped and boots[1] < exits[1] <= boots[2],
            "normal scheduler exits were not recorded inside the expected stop intervals")
    windows = []
    for row in calendar():
        day, due = row["due_day"], row["due_at"]
        discovered, claimed, complete = one("discovered", day), one("claimed", day), one("complete", day)
        require(due <= discovered <= claimed <= complete, "window triggered before due instant or out of order")
        if day in LATER:
            require(stopped < due < observed and boots[1] <= discovered, "recovered window was not due while stopped")
        else:
            require(complete < stop_request, "initial window did not finish before stopping")
        windows.append({"logical_day": day, "scheduled_utc": as_utc(due), "discovered_utc": as_utc(discovered),
                        "dispatched_utc": as_utc(claimed), "completed_utc": as_utc(complete),
                        "dispatch_after_due_s": seconds_between(claimed, due),
                        "complete_after_recovery_boot_s": seconds_between(complete, boots[1]) if day in LATER else None})
    return {"clock": "PostgreSQL clock_timestamp() on the isolated runtime, recorded in UTC",
            "clock_calibration": "Uncalibrated against an external clock. Stop and recovery are bounded by observed markers.",
            "scheduler_poll_interval_s": 0.25, "report_rounding_s": 0.1,
            "windows": windows, "stopped_to_recovery_boot_s_range": [seconds_between(boots[1], stopped), seconds_between(boots[1], stop_request)],
            "snapshot_sha256": digest(canonical_json(result)), "trace": [r | {"at": as_utc(r["at"])} for r in trace]}


def main(command, args):
    if command == "serve":
        asyncio.run(serve())
        return
    handlers = {
        "plan": open_calendar,
        "first": lambda: wait_for(lambda: wait_for_eligible_rows({DAYS[0]: ("complete", 1)})),
        "mark": lambda: as_utc(mark(args[0])),
        "outage": wait_while_stopped,
        "recovered": lambda: wait_for(lambda: wait_for_eligible_rows({day: ("complete", 1) for day in DAYS})),
        "snapshot": lambda: digest(canonical_json(business_snapshot())),
        "wait-third-boot": lambda: wait_for(lambda: boot_count() == 3),
        "proof": proof,
    }
    print(json.dumps(handlers[command](), indent=2, sort_keys=True))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
