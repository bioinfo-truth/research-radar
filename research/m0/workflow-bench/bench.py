import json
import os
import subprocess
import sys
import time
from pathlib import Path

ENGINE = sys.argv[1]
if ENGINE not in {"temporal", "prefect"}:
    raise SystemExit("Select one engine")
PROJECT = os.environ["RR_BENCH_PROJECT"]
WORKER = ENGINE + "-worker"
STAMP = str(int(time.time()))
COMPOSE = ("docker", "compose", "-p", PROJECT, "-f", "compose.yaml", "-f", "bench.yaml")
CASES = ("baseline", "api429", "llm-off", "notice-off", "duplicate", "service-restart", "db-pause", "offline", "worker-kill")


def dc(*arguments, timeout=35):
    completed = subprocess.run(
        (*COMPOSE, *arguments),
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    return completed.stdout.strip()


def lab(*arguments, timeout=12):
    return dc("exec", "-T", "mock", "python", "/lab/lab.py", *arguments, timeout=timeout)


def until(check, limit=30):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        try:
            answer = check()
            if answer:
                return answer
        except (subprocess.SubprocessError, json.JSONDecodeError):
            pass
        time.sleep(0.25)
    return None


def state(run):
    return json.loads(lab("status", run))


def complete(run):
    observed = state(run)
    return observed if (
        observed["step"] == 5 and observed["papers"] == list(range(10))
        and observed["deliveries"] == 1
    ) else None


def submit(run):
    result = lab("submit-" + ENGINE, run)
    return result if ENGINE == "prefect" else run


def observed_page(run):
    return until(lambda: state(run)["step"] == 1 and state(run)["hits"].get("page1") == 1, 22)


def inspect(service, format_argument):
    container = dc("ps", "-a", "-q", service)
    return subprocess.check_output(
        ("docker", "inspect", "--format", format_argument, container), text=True
    ).strip()


def case(name):
    run = f"{ENGINE}-{name}-{STAMP}"
    before = time.monotonic()
    fault_cleared = before
    events = []
    windows = [run]
    engine_ids = []

    if name == "offline":
        engine_ids.append(submit(run))
        if not until(lambda: complete(run)):
            raise AssertionError("base window not committed")
        dc("stop", WORKER)
        if inspect(WORKER, "{{.State.Running}}") != "false":
            raise AssertionError("worker still active")
        planned = [f"{run}-window-{day}" for day in range(1, 4)]
        if not all(state(window)["step"] is None for window in planned):
            raise AssertionError("offline fixture already present")
        time.sleep(2)
        dc("up", "-d", WORKER)
        for window in planned:
            identifier = until(lambda: submit(window), 20)
            if not identifier:
                raise AssertionError("could not submit missing synthetic window")
            engine_ids.append(identifier)
        events.extend(("worker_stopped", "three_absent_windows", "gap_plan_submitted"))
        fault_cleared = time.monotonic()
        windows.extend(planned)
    else:
        gated = name in {"worker-kill", "service-restart", "db-pause", "duplicate"}
        if gated:
            lab("control", run, "hold")
        first = submit(run)
        engine_ids.append(first)
        if gated:
            if not observed_page(run):
                lab("control", run, "release")
                raise AssertionError("failed to reach the committed first-page checkpoint")
            events.append("observed_checkpoint_before_fault")

        if name == "worker-kill":
            dc("kill", "-s", "KILL", WORKER)
            exit_code = inspect(WORKER, "{{.State.ExitCode}}")
            if exit_code != "137":
                raise AssertionError("expected SIGKILL exit status")
            events.append("worker_exit_137")
            lab("control", run, "release")
            dc("up", "-d", WORKER)
        elif name == "service-restart":
            start = inspect(ENGINE, "{{.State.StartedAt}}")
            dc("restart", "-t", "1", ENGINE)
            if inspect(ENGINE, "{{.State.StartedAt}}") == start:
                raise AssertionError("engine start timestamp did not change")
            events.append("engine_restarted")
            lab("control", run, "release")
        elif name == "db-pause":
            dc("pause", "postgres")
            try:
                if inspect("postgres", "{{.State.Paused}}") != "true":
                    raise AssertionError("database did not pause")
                events.append("database_pause_observed")
                lab("control", run, "release")
                time.sleep(3)
            finally:
                dc("unpause", "postgres")
        elif name == "duplicate":
            second = lab("submit-" + ENGINE, run)
            events.append("same_run_submitted_twice")
            events.append("engine_dedup_confirmation" if second == first or second == "DUPLICATE" else "different_engine_acceptance")
            lab("control", run, "release")
        fault_cleared = time.monotonic()

    outcomes = []
    for window in windows:
        observed = until(lambda: complete(window), 33)
        outcomes.append(observed or state(window))
    finished = time.monotonic()
    engine_checks = []
    for identifier in engine_ids:
        last_result = {}

        def completed_at_engine():
            last_result.update(json.loads(lab("engine-state", ENGINE, identifier)))
            return last_result if last_result.get("state") == "COMPLETED" else None

        engine_checks.append(until(completed_at_engine, 35) or last_result)
    terminal_checked = time.monotonic()
    required = {
        "api429": "injected429",
        "llm-off": "injectedLLM503",
        "notice-off": "injectedNotice503",
    }.get(name)
    if required and outcomes[0]["hits"].get(required) == 1:
        events.append(required)
    elif required:
        events.append("configured_fault_not_observed")
    if name == "db-pause" and outcomes[0]["hits"].get("page1", 0) > 1:
        events.append("unfinished_page_retried")
    passed = all(
        record["step"] == 5 and record["papers"] == list(range(10))
        and record["deliveries"] == 1 and record["hits"].get("page0") == 1
        for record in outcomes
    )
    passed &= not required or required in events
    passed &= name != "db-pause" or "unfinished_page_retried" in events
    passed &= name != "duplicate" or "engine_dedup_confirmation" in events
    passed &= all(check.get("state") == "COMPLETED" for check in engine_checks)
    return {
        "engine": ENGINE, "case": name, "passed": bool(passed), "observed": outcomes,
        "events": events, "engine_checks": engine_checks, "elapsed_s": round(finished - before, 3),
        "after_fault_action_s": round(finished - fault_cleared, 3),
        "engine_checked_after_fault_s": round(terminal_checked - fault_cleared, 3),
    }


def main():
    dc("up", "-d", "postgres", ENGINE, "mock", timeout=55)
    if not until(lambda: lab("init") or True, 35):
        raise SystemExit("application database unavailable")
    if not until(lambda: lab("engine-health", ENGINE) or True, 65):
        raise SystemExit(f"{ENGINE} API unavailable")
    dc("up", "-d", WORKER)
    for attempt in range(2):
        if attempt:
            dc("restart", WORKER)
        check = f"{ENGINE}-ready-{STAMP}-{attempt}"
        if until(lambda: submit(check), 45) and until(lambda: complete(check), 35):
            break
    else:
        raise SystemExit("engine baseline readiness job unavailable")
    failures = 0
    for scenario in selected_cases():
        try:
            result = case(scenario)
        except (AssertionError, subprocess.SubprocessError) as error:
            result = {"engine": ENGINE, "case": scenario, "passed": False, "error": type(error).__name__}
            if isinstance(error, AssertionError):
                result["reason"] = str(error)
        failures += int(not result["passed"])
        print(json.dumps(result), flush=True)
    dc("stop", WORKER)
    return int(bool(failures))


def selected_cases():
    selected = os.environ.get("RR_BENCH_CASE")
    if selected is None:
        return CASES
    if selected not in CASES:
        raise SystemExit(f"Unknown benchmark case {selected}")
    return (selected,)


if __name__ == "__main__":
    raise SystemExit(main())
