import asyncio
import json
import sys
from datetime import timedelta

from psycopg.errors import ObjectNotInPrerequisiteState, ReadOnlySqlTransaction
from temporalio import activity
from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest
from temporalio.client import Client, WorkflowFailureError
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError, WorkflowAlreadyStartedError
from temporalio.worker import Worker

from export import cursor_snapshot, export_results
from orchestration import PilotReady, TopicWindow
from store import (FIXTURE, FIXTURE_BYTES, NATIVE_RETEST, ROOT, SOURCES, TOPIC, VERSION, FixturePageInterrupted,
                   canonical_json, collect_window, configuration, connect, digest, initialize)

ENDPOINT = "127.0.0.1:7233" if NATIVE_RETEST else "temporal:7233"
QUEUE = "m1-synthetic-topic"
EXPECTED_BYTES = (ROOT / "expected.json").read_bytes()
EXPECTED = json.loads(EXPECTED_BYTES)


def verify(claim, message):
    if not claim:
        raise AssertionError(message)


@activity.defn(name="collect-topic-window")
async def collect(request: dict) -> dict:
    try:
        return await asyncio.to_thread(collect_window, request)
    except FixturePageInterrupted as error:
        raise ApplicationError(str(error), type="FixturePageInterrupted", non_retryable=True) from error


async def client():
    return await Client.connect(ENDPOINT)


async def health():
    connection = await client()
    await connection.workflow_service.describe_namespace(DescribeNamespaceRequest(namespace="default"))


async def worker():
    connection = await client()
    async with Worker(connection, task_queue=QUEUE, workflows=[PilotReady, TopicWindow], activities=[collect], max_concurrent_activities=1):
        print("PILOT_WORKER_READY", flush=True)
        await asyncio.Event().wait()


async def readiness_probe(attempt):
    connection = await client()
    result = await asyncio.wait_for(
        connection.execute_workflow(
            PilotReady.run, id=f"m1-ready-{attempt}", task_queue=QUEUE,
            execution_timeout=timedelta(seconds=10),
        ),
        timeout=12,
    )
    verify(result is True, "pilot worker did not acknowledge the readiness workflow")


def validate_export(projection, expected_windows):
    verify(projection["read_only"] == "on", "export must use a read-only transaction")
    verify(projection["config_version"] == VERSION, "export used the wrong configuration")
    verify(len(projection["windows"]) == len(expected_windows), "wrong number of published windows")
    union = set()
    for actual, expected in zip(projection["windows"], expected_windows, strict=True):
        verify(all(actual[key] == expected[key] for key in ("lane", "start", "end", "new")), "window oracle mismatch")
        verify(set(actual["sources"]) == set(SOURCES), "incomplete source publication")
        for source in SOURCES:
            detail = actual["sources"][source]
            rows = detail["observations"]
            verify([row["pmid"] for row in rows] == expected[source], "source identifiers disagree with oracle")
            union.update(expected[source])
            pages = detail["pages"]
            verify([page["ordinal"] for page in pages] == list(range(len(pages))), "missing acquisition page")
            verify([page["is_final"] for page in pages] == [False] * (len(pages) - 1) + [True], "missing terminal page")
            for page in pages:
                verify(digest(canonical_json(page["payload"])) == page["sha256"], "exported bytes do not reproduce the digest")
            for row in rows:
                page = pages[row["ordinal"]]
                verify((row["run_id"], row["epoch"], row["sha256"]) == (page["run_id"], page["epoch"], page["sha256"]),
                       "provenance reference did not match the page receipt")
                native = row["pmid"] if source == "pubmed" else f"MED:{row['pmid']}"
                verify(row["native_id"] == native, "source-native identity was lost")
    verify(projection["unique_ids"] == sorted(union), "canonical result set mismatch")


def sql_guards():
    try:
        with connect() as conn:
            conn.execute("UPDATE rr.topic_config_version SET config=config WHERE topic_id=%s AND version=%s", (TOPIC, VERSION))
    except ObjectNotInPrerequisiteState as error:
        immutable = error.sqlstate
    else:
        raise AssertionError("published configuration is mutable")

    try:
        with connect() as conn:
            conn.read_only = True
            conn.execute("UPDATE rr.topic SET active_version=active_version WHERE false")
    except ReadOnlySqlTransaction as error:
        readonly = error.sqlstate
    else:
        raise AssertionError("read-only export role accepted a write statement")
    return {"immutable_configuration_sqlstate": immutable, "readonly_export_sqlstate": readonly}


def run_request(mode, logical_end=None, **options):
    return {"mode": mode, "version": VERSION, "logical_end": logical_end,
            "timer_seconds": FIXTURE["timer_seconds"] if mode == "scheduled" else 0, **options}


async def start(connection, run_id, request):
    return await connection.start_workflow(
        TopicWindow.run, request, id=run_id, task_queue=QUEUE,
        id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        execution_timeout=timedelta(seconds=75),
    )


async def history_receipt(handle, scheduled):
    events = (await handle.fetch_history()).events
    timer_started = [event.event_id for event in events if event.HasField("timer_started_event_attributes")]
    timer_fired = [event.event_id for event in events if event.HasField("timer_fired_event_attributes")]
    activities = [event.event_id for event in events if event.HasField("activity_task_scheduled_event_attributes")]
    if scheduled:
        verify(len(timer_started) == len(timer_fired) == len(activities) == 1,
               "scheduled collection must use exactly one durable timer and activity")
        verify(timer_started[0] < timer_fired[0] < activities[0], "activity did not follow timer firing")
    else:
        verify(not timer_started, "unscheduled collection unexpectedly started a timer")
    return {"status": (await handle.describe()).status.name,
            "timer_started_event": timer_started, "timer_fired_event": timer_fired,
            "activity_scheduled_event": activities}


async def verify_pilot():
    initialize()
    guards = sql_guards()
    connection = await client()
    original = run_request("history", duplicate_page=["pubmed", 0])
    history = await start(connection, "m1-history", original)
    history_result = await history.result()
    verify(history_result["sources"]["pubmed"]["duplicate_pages"] == 1, "page duplicate was not exercised")
    first = export_results(VERSION)
    validate_export(first, EXPECTED["windows"][:1])

    try:
        await start(connection, "m1-history", original)
    except WorkflowAlreadyStartedError:
        duplicate_workflow = True
    else:
        raise AssertionError("duplicate Temporal workflow was accepted")
    repeat = await start(connection, "m1-history-rerun", run_request("history"))
    repeat_result = await repeat.result()
    verify(sum(source["committed_pages"] for source in repeat_result["sources"].values()) == 0, "unchanged rerun rewrote a page")
    verify(first == export_results(VERSION), "unchanged rerun moved the exported snapshot")

    tick = await start(connection, "m1-tick-1", run_request("scheduled", "2025-01-05"))
    tick_result = await tick.result()
    second = export_results(VERSION)
    validate_export(second, EXPECTED["windows"][:2])
    tick_receipt = await history_receipt(tick, scheduled=True)
    tick_repeat = await start(connection, "m1-tick-1-rerun", run_request("resume", "2025-01-05"))
    tick_repeat_result = await tick_repeat.result()
    verify(sum(source["committed_pages"] for source in tick_repeat_result["sources"].values()) == 0,
           "unchanged incremental rerun rewrote a page")
    verify(second == export_results(VERSION), "unchanged incremental rerun moved the exported snapshot")

    failing = await start(connection, "m1-tick-2-interrupt", run_request("scheduled", "2025-01-06", interrupt=["europe_pmc", 1]))
    try:
        await failing.result()
    except WorkflowFailureError as error:
        cause = error.cause
        while cause is not None and not isinstance(cause, ApplicationError):
            cause = getattr(cause, "cause", None)
        verify(cause is not None and cause.type == "FixturePageInterrupted", "unexpected failure instead of page interruption")
        failure = {"type": cause.type, "message": cause.message}
    else:
        raise AssertionError("requested page interruption did not fail")
    failure_receipt = await history_receipt(failing, scheduled=True)
    after_failure = cursor_snapshot("incremental", "2025-01-06")
    verify(len(after_failure) == len(SOURCES), "interruption snapshot did not include both sources")
    for row in after_failure:
        expected = EXPECTED["interrupted"][row["source"]]
        verify(all(row[key] == value for key, value in expected.items()), "interrupted source advanced or lost checkpoint")
        verify(row["pages"] == list(range(row["next_page"])), "rolled-back page left a receipt")
    europe = next(row for row in after_failure if row["source"] == "europe_pmc")
    verify(europe["next_marker"] == "p:2" and europe["observations"] == 2, "final-page data escaped rollback")
    verify(export_results(VERSION) == second, "incomplete two-source window leaked into the export")

    resume = await start(connection, "m1-tick-2-resume", run_request("resume", "2025-01-06"))
    resume_result = await resume.result()
    verify(resume_result["sources"]["europe_pmc"] == {"resumed_at": 1, "committed_pages": 1, "duplicate_pages": 0},
           "Europe PMC failed to resume at its persisted marker")
    verify(resume_result["sources"]["pubmed"]["committed_pages"] == 0, "recovery replayed a completed source")
    final = export_results(VERSION)
    validate_export(final, EXPECTED["windows"])
    detail = [source for window in final["windows"] for source in window["sources"].values()]
    totals = {"unique": len(final["unique_ids"]), "pages": sum(len(source["pages"]) for source in detail),
              "observations": sum(len(source["observations"]) for source in detail)}
    verify(totals == {"unique": EXPECTED["final_unique"], "pages": EXPECTED["final_pages"],
                      "observations": EXPECTED["final_evidence"]}, "export totals mismatch")
    final_cursors = cursor_snapshot("incremental", "2025-01-06")
    verify(all(row["status"] == "complete" and row["covered_until"] == "2025-01-06" for row in final_cursors),
           "recovery did not finish both source windows")

    return {
        "receipt": {"fixture_sha256": digest(FIXTURE_BYTES), "expected_sha256": digest(EXPECTED_BYTES),
                    "config": configuration(), "config_sha256": final["config_sha256"], "guards": guards,
                    "history": history_result, "unchanged_rerun": repeat_result, "duplicate_workflow_rejected": duplicate_workflow,
                    "schedule_1": tick_result, "schedule_1_history": tick_receipt,
                    "unchanged_incremental_rerun": tick_repeat_result, "failure": failure,
                    "schedule_2_history": failure_receipt, "interrupted_cursors": after_failure,
                    "partial_window_export_unchanged": True, "resume": resume_result,
                    "resume_history": await history_receipt(resume, scheduled=False), "final_cursors": final_cursors,
                    "totals": totals, "expected_differences": []},
        "export": final,
    }


if __name__ == "__main__":
    action = sys.argv[1]
    if action == "health":
        asyncio.run(health())
    elif action == "worker":
        asyncio.run(worker())
    elif action == "ready-check":
        asyncio.run(asyncio.wait_for(readiness_probe(sys.argv[2]), timeout=15))
    elif action == "verify":
        print(json.dumps(asyncio.run(verify_pilot()), indent=2, sort_keys=True))
    else:
        raise SystemExit(f"Unknown pilot action {action}")
