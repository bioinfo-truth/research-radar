"""Run inside the isolated Compose driver. The sampler only reads."""
import asyncio
import json
import sys
from datetime import datetime, timedelta
from importlib.metadata import version
from pathlib import Path

from google.protobuf.json_format import MessageToDict
from psycopg import IsolationLevel
from temporalio.service import RPCError, RPCStatusCode

from export import export_results
from pilot import client
from store import VERSION, connect

EVENTS = ("workflow_execution_started", "timer_started", "timer_fired",
          "activity_task_scheduled", "activity_task_completed", "workflow_execution_completed")


def server_facts():
    with connect() as conn:
        conn.read_only = True
        postgres = conn.execute("SHOW server_version_num").fetchone()["server_version_num"]
    python = ".".join(map(str, sys.version_info[:3]))
    installed = {name: version(name) for name in ("temporalio", "psycopg")}
    return {"postgresql_version_num": int(postgres), "python": python, "packages": installed}


def database_snapshot():
    with connect() as conn:
        conn.read_only = True
        conn.isolation_level = IsolationLevel.REPEATABLE_READ
        conn.execute("SET LOCAL statement_timeout = '1500ms'")
        state = {
            "db_utc": conn.execute("SELECT clock_timestamp() AS utc").fetchone()["utc"].isoformat(),
            "read_only": conn.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"],
            "windows": conn.execute("""SELECT due_day::text,status,attempts,retry_on::text,result
                                       FROM m2.schedule_window ORDER BY due_day""").fetchall(),
            "clock": conn.execute("SELECT through_day::text FROM m2.scheduler_clock").fetchone(),
            "calendar": conn.execute("SELECT due_day::text,due_at FROM m2.wall_calendar ORDER BY due_day").fetchall(),
            "trace": conn.execute("SELECT seq,actor,event,subject,at FROM m2.wall_trace ORDER BY seq").fetchall(),
            "cursors": conn.execute("""SELECT lane,source,covered_until::text,generation FROM rr.source_cursor
                                       ORDER BY lane,source""").fetchall(),
            "runs": conn.execute("""SELECT c.lane,r.source,r.id::text,r.window_start::text,r.window_end::text,
                                           r.status,r.expected_generation,r.next_page,r.scan_epoch,r.continuation_hint
                                    FROM rr.collection_run r JOIN rr.source_cursor c ON c.id=r.cursor_id
                                    ORDER BY r.window_end,r.source,r.id""").fetchall(),
            "canonical_ids": [row["value"] for row in conn.execute(
                "SELECT value FROM rr.paper_identifier WHERE scheme='pmid' ORDER BY value"
            )],
            "outbox_count": conn.execute("SELECT count(*) FROM m2.outbox").fetchone()["count"],
        }
        return state


async def workflow(temporal, identifier, run_id=None, *, raw=False):
    handle = temporal.get_workflow_handle(identifier, run_id=run_id)
    try:
        description = await handle.describe(rpc_timeout=timedelta(seconds=1.5))
        history = await temporal.get_workflow_handle(
            identifier, run_id=description.run_id
        ).fetch_history(rpc_timeout=timedelta(seconds=1.5))
    except RPCError as error:
        if error.status != RPCStatusCode.NOT_FOUND:
            raise
        return None
    events = [
        {"type": kind, "seq": event.event_id, "at": event.event_time.ToJsonString()}
        for event in history.events
        for kind in EVENTS if event.HasField(kind + "_event_attributes")
    ]
    result = {"id": identifier, "run_id": description.run_id,
              "status": description.status.name, "events": events}
    if raw:
        result["history"] = [MessageToDict(event) for event in history.events]
    return result


async def observe():
    temporal = await client()
    for line in sys.stdin:
        request = json.loads(line)
        if request["op"] == "clock":
            with connect() as conn:
                conn.read_only = True
                result = {"db_utc": conn.execute("SELECT clock_timestamp() AS utc").fetchone()["utc"].isoformat()}
        elif request["op"] == "load":
            with connect() as conn:
                for window in request["calendar"]:
                    conn.execute("INSERT INTO m2.wall_calendar VALUES (%s,%s)",
                                 (window["due_day"], datetime.fromisoformat(window["due_at"])))
            result = {"loaded": len(request["calendar"])}
        elif request["op"] == "facts":
            result = server_facts()
        elif request["op"] == "sample":
            result = database_snapshot()
            result["workflows"] = [
                item for item in await asyncio.gather(*(
                    workflow(temporal, identifier) for identifier in request["ids"]
                )) if item is not None
            ]
            result["projection"] = export_results(VERSION)
        elif request["op"] == "histories":
            executions = [(row.id, row.run_id) async for row in temporal.list_workflows()]
            result = await asyncio.gather(*(workflow(temporal, ident, run, raw=True) for ident, run in executions))
            if any(row is None for row in result):
                raise RuntimeError("visible workflow is missing immutable history")
            result.sort(key=lambda row: (row["id"], row["run_id"]))
        else:
            raise ValueError(request["op"])
        print(json.dumps(result, default=lambda value: value.isoformat()), flush=True)


if __name__ == "__main__":
    assert Path("/gate/real-evidence/retest/protocol.json").is_file()
    asyncio.run(observe())
