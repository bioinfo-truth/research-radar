import asyncio
import json
import sys
from collections import Counter, defaultdict
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Lock
from urllib.request import Request, urlopen

import psycopg

DSN = "postgresql://postgres@postgres/app?connect_timeout=2"
QUEUE = "rr-synthetic"
TEMPORAL = "temporal:7233"
PREFECT = "http://prefect:4200/api"
STEPS = ("page0", "page1", "page2", "analysis", "notify")
PAGES = {"page0": [0, 1, 2, 3], "page1": [3, 4, 5, 6], "page2": [6, 7, 8, 9]}
EVENTS = defaultdict(Counter)
SIGNALS = defaultdict(Event)
HOLDS = set()
DELIVERIES = defaultdict(set)
MUTEX = Lock()


def remote(path, post=False):
    request = Request(
        "http://mock:8080/" + path,
        method="POST" if post else "GET",
    )
    with urlopen(request, timeout=10) as response:
        return json.load(response)


class Mock(BaseHTTPRequestHandler):
    def emit(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass

    def handle_request(self):
        run, _, action = self.path.removeprefix("/").partition("/")
        if not action:
            self.emit(200, {})
            return
        status, payload, signal = 200, {}, None
        with MUTEX:
            hits = EVENTS[run]
            if action == "stats":
                payload = {"hits": dict(hits), "deliveries": len(DELIVERIES[run])}
            elif action == "hold":
                HOLDS.add(run)
                SIGNALS[run].clear()
            elif action == "release":
                HOLDS.discard(run)
                SIGNALS[run].set()
            else:
                hits[action] += 1
                if action == "page1" and run in HOLDS:
                    signal = SIGNALS[run]
                if action in PAGES:
                    payload = {"ids": PAGES[action]}
                    if action == "page1" and "api429" in run and hits[action] == 1:
                        status = 429
                        hits["injected429"] += 1
                elif action == "analysis" and "llm-off" in run and hits[action] == 1:
                    status = 503
                    hits["injectedLLM503"] += 1
                elif action == "notify":
                    DELIVERIES[run].add("daily-digest")
                    if "notice-off" in run and hits[action] == 1:
                        status = 503
                        hits["injectedNotice503"] += 1
        if signal and not signal.wait(8):
            status = 503
        self.emit(status, payload)

    do_GET = handle_request
    do_POST = handle_request


def pg():
    return psycopg.connect(DSN)


def initialize():
    with pg() as database:
        database.execute("CREATE TABLE IF NOT EXISTS jobs (id text PRIMARY KEY, step integer NOT NULL DEFAULT 0)")
        database.execute(
            "CREATE TABLE IF NOT EXISTS items (id text REFERENCES jobs NOT NULL, paper integer NOT NULL, PRIMARY KEY(id, paper))"
        )


def execute_job(run):
    with pg() as database:
        database.execute("INSERT INTO jobs(id) VALUES (%s) ON CONFLICT DO NOTHING", (run,))
    while True:
        with pg() as database:
            step = database.execute("SELECT step FROM jobs WHERE id=%s", (run,)).fetchone()[0]
        if step == len(STEPS):
            return run
        endpoint = STEPS[step]
        outcome = remote(f"{run}/{endpoint}", endpoint == "notify")
        with pg() as database:
            with database.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO items VALUES (%s,%s) ON CONFLICT DO NOTHING",
                    [(run, paper) for paper in outcome.get("ids", ())],
                )
            database.execute(
                "UPDATE jobs SET step = step + 1 WHERE id=%s AND step=%s", (run, step)
            )


def status(run):
    evidence = remote(f"{run}/stats")
    with pg() as database:
        state = database.execute("SELECT step FROM jobs WHERE id=%s", (run,)).fetchone()
        rows = database.execute("SELECT paper FROM items WHERE id=%s ORDER BY 1", (run,)).fetchall()
    print(json.dumps(evidence | {"step": state[0] if state else None, "papers": [row[0] for row in rows]}))


from temporalio import activity, workflow
from temporalio.common import RetryPolicy

@activity.defn(name="fixture-pages")
async def collect(run: str) -> str:
    return await asyncio.to_thread(execute_job, run)

@workflow.defn(name="fixture-flow", sandboxed=False)
class FixtureWorkflow:
    @workflow.run
    async def run(self, run: str) -> str:
        return await workflow.execute_activity(
            "fixture-pages",
            run,
            start_to_close_timeout=timedelta(seconds=9),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(seconds=1),
                maximum_interval=timedelta(seconds=1),
                maximum_attempts=5,
            ),
            result_type=str,
        )


async def temporal_worker():
    from temporalio.client import Client
    from temporalio.worker import Worker

    client = await Client.connect(TEMPORAL)
    async with Worker(
        client,
        task_queue=QUEUE,
        activities=[collect],
        workflows=[FixtureWorkflow],
        max_concurrent_activities=1,
    ):
        print("WORKER_READY", flush=True)
        await asyncio.Event().wait()


async def temporal_submit(run):
    from temporalio.client import Client
    from temporalio.exceptions import WorkflowAlreadyStartedError

    client = await Client.connect(TEMPORAL)
    try:
        await client.start_workflow("fixture-flow", run, id=run, task_queue=QUEUE)
    except WorkflowAlreadyStartedError:
        print("DUPLICATE", flush=True)


async def temporal_health():
    from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest
    from temporalio.client import Client

    client = await Client.connect(TEMPORAL)
    await client.workflow_service.describe_namespace(DescribeNamespaceRequest(namespace="default"))


def prefect_worker():
    from prefect import serve

    from prefect_flow import collect_pages

    serve(collect_pages.to_deployment(name=QUEUE), limit=1, pause_on_shutdown=False)


def prefect_request(path, payload=None):
    request = Request(PREFECT + path)
    if payload is not None:
        request = Request(
            PREFECT + path,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
    with urlopen(request, timeout=7) as response:
        return json.load(response)


def prefect_submit(run):
    deployment = prefect_request(f"/deployments/name/rr-synthetic-flow/{QUEUE}")
    created = prefect_request(
        f"/deployments/{deployment['id']}/create_flow_run",
        {"idempotency_key": run, "parameters": {"run": run}},
    )
    print(created["id"], flush=True)


async def terminal_state(engine, identifier):
    if engine == "temporal":
        from temporalio.client import Client
        from temporalio.worker import Replayer

        client = await Client.connect(TEMPORAL)
        handle = client.get_workflow_handle(identifier)
        description = await handle.describe()
        result = {"state": description.status.name}
        if result["state"] == "COMPLETED":
            history = await handle.fetch_history()
            await Replayer(workflows=[FixtureWorkflow]).replay_workflow(history)
            result["history_replayed"] = True
            result["activity_attempts"] = [
                event.activity_task_started_event_attributes.attempt
                for event in history.events if event.HasField("activity_task_started_event_attributes")
            ]
    else:
        run = prefect_request(f"/flow_runs/{identifier}")
        result = {"state": run["state_type"], "run_count": run["run_count"]}
    print(json.dumps(result), flush=True)


def main():
    command, *arguments = sys.argv[1:]
    if command == "mock":
        ThreadingHTTPServer(("0.0.0.0", 8080), Mock).serve_forever()
    elif command == "init":
        initialize()
    elif command == "status":
        status(*arguments)
    elif command == "control":
        print(json.dumps(remote("/".join(arguments), post=True)))
    elif command == "temporal":
        asyncio.run(temporal_worker())
    elif command == "prefect":
        prefect_worker()
    elif command == "submit-temporal":
        asyncio.run(temporal_submit(*arguments))
    elif command == "submit-prefect":
        prefect_submit(*arguments)
    elif command == "engine-state":
        asyncio.run(terminal_state(*arguments))
    elif command == "engine-health":
        if arguments == ["temporal"]:
            asyncio.run(temporal_health())
        else:
            prefect_request("/health")
    else:
        raise ValueError(command)


if __name__ == "__main__":
    main()
