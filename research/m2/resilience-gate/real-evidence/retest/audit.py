"""Independently adjudicate saved retest receipts using the frozen oracle. No service access."""
import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROTOCOL = json.loads((HERE / "protocol.json").read_text())
TRUTH = json.loads((HERE / "expected.json").read_text())
SOURCES = ("europe_pmc", "pubmed")
BOOTSTRAP = {"m1-ready-1", "m2-history-seed"}
BUSINESS = ("windows", "clock", "cursors", "runs", "canonical_ids", "outbox_count", "projection")
COMPLETED = ("workflow_execution_started", "timer_started", "timer_fired", "activity_task_scheduled",
             "activity_task_completed", "workflow_execution_completed")


def load(path):
    return json.loads(path.read_text())


def sha(data):
    return hashlib.sha256(data).hexdigest()


def utc(value):
    return datetime.fromisoformat(value).timestamp()


def by_key(rows, key):
    return {row[key]: row for row in rows}


def cursor_rows(expected):
    rows = [{"lane": row["lane"], "source": source, "covered_until": row["end"], "generation": row["generation"]}
            for row in expected for source in SOURCES]
    return sorted(rows, key=lambda row: (row["lane"], row["source"]))


def succeeded(row):
    return row is not None and row["status"] == "COMPLETED" and any(
        event["type"] == "workflow_execution_completed" for event in row["events"]
    )


def started(row):
    return row is not None and any(event["type"] == "workflow_execution_started" for event in row["events"])


def dispatch_observed(snapshot, row):
    return (any(r["event"] == "claimed" and r["subject"] == row["end"] for r in snapshot["trace"])
            and started(by_key(snapshot["workflows"], "id").get(row["workflow_id"])))


def drain_observed(snapshot, rows):
    actual = by_key(snapshot["windows"], "due_day")
    temporal = by_key(snapshot["workflows"], "id")
    return (all(actual.get(row["end"], {}).get("status") == "complete"
                and succeeded(temporal.get(row["workflow_id"])) for row in rows[1:])
            and snapshot["cursors"] == cursor_rows((rows[0], rows[-1])))


def upper_bound(samples, predicate, origin, limit):
    observed = next((sample["after"] - origin for sample in samples if predicate(sample["snapshot"])), None)
    if observed is not None:
        status = "passed" if observed <= limit else "failed"
    else:
        status = "failed" if samples and samples[-1]["after"] - origin > limit else "missing"
    return {"status": status, "observed_upper_s": observed, "limit_s": limit}


def verify_projection(projection, expected, check, label):
    rows = projection["windows"]
    check(projection["read_only"] == "on" and projection["config_version"] == 1, f"{label}: projection")
    check(len(rows) == len(expected), f"{label}: public window count")
    union = set()
    for actual, truth in zip(rows, expected):
        check(all(actual[key] == truth[key] for key in ("lane", "start", "end", "new")), f"{label}: window facts")
        check(set(actual["sources"]) == set(SOURCES), f"{label}: published without both sources")
        for source, observations in actual["sources"].items():
            pages = observations["pages"]
            expected_pages = truth["pages"][source]
            prefix = f"{label}/{truth['end']}/{source}"
            check([row["ordinal"] for row in pages] == list(range(expected_pages)), f"{prefix}: page ordinals")
            check([row["is_final"] for row in pages] == [False] * (expected_pages - 1) + [True],
                  f"{prefix}: terminal page")
            evidence = observations["observations"]
            check([row["pmid"] for row in evidence] == truth[source], f"{prefix}: exact source IDs")
            for page in pages:
                payload = json.dumps(page["payload"], ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
                check(sha(payload) == page["sha256"], f"{prefix}: body hash")
            for index, record in enumerate(evidence):
                ordinal = record["ordinal"]
                check(ordinal == index // 2 and 0 <= ordinal < len(pages), f"{prefix}: record page")
                if 0 <= ordinal < len(pages):
                    check(all(record[key] == pages[ordinal][key] for key in ("run_id", "epoch", "sha256")),
                          f"{prefix}: provenance")
                native = record["pmid"] if source == "pubmed" else "MED:" + record["pmid"]
                check(record["native_id"] == native, f"{prefix}: native identity")
            union.update(truth[source])
    check(projection["unique_ids"] == sorted(union), f"{label}: exact canonical union")


def verify_state(snapshot, truth, check, label):
    verified = truth[1:]
    check(snapshot["read_only"] == "on", f"{label}: observation transaction")
    check([(r["due_day"], r["status"], r["attempts"], r["retry_on"]) for r in snapshot["windows"]]
          == [(row["end"], "complete", 1, None) for row in verified], f"{label}: exact windows and attempts")
    check(snapshot["clock"] == {"through_day": truth[-1]["end"]}, f"{label}: scheduler calendar watermark")
    check(snapshot["cursors"] == cursor_rows((truth[0], truth[-1])), f"{label}: exact source checkpoints")
    expected_runs = [(row["lane"], source, row["start"], row["end"], "complete",
                      row["generation"] - 1, row["pages"][source], 0, None)
                     for row in truth for source in SOURCES]
    fields = ("lane", "source", "window_start", "window_end", "status",
              "expected_generation", "next_page", "scan_epoch", "continuation_hint")
    check([tuple(actual[key] for key in fields) for actual in snapshot["runs"]] == expected_runs,
          f"{label}: exact source runs and generation history")
    check(snapshot["outbox_count"] == 0, f"{label}: no notifications")
    check(snapshot["canonical_ids"] == sorted({value for row in truth for value in row["new"]}),
          f"{label}: canonical DB set")
    verify_projection(snapshot["projection"], truth, check, label)


def verify_history(path, truth, check, label):
    rows = load(path)
    expected_ids = BOOTSTRAP | {row["workflow_id"] for row in truth[1:]}
    check(len(rows) == len(expected_ids) and {row["id"] for row in rows} == expected_ids,
          f"{label}: workflow census, run duplicates or omissions")
    by_id = by_key(rows, "id")
    previous_finish = None
    for expected in truth[1:]:
        identifier = expected["workflow_id"]
        if not (run := by_id.get(identifier)):
            continue
        check(bool(run["run_id"]) and succeeded(run), f"{label}: workflow {identifier} terminal success")
        events = run["events"]
        check(tuple(row["type"] for row in events) == COMPLETED, f"{label}: workflow {identifier} event sequence")
        if events:
            ordered = [row["seq"] for row in events]
            check(ordered == sorted(set(ordered)), f"{label}: workflow {identifier} event IDs")
            start, finish = utc(events[0]["at"]), utc(events[-1]["at"])
            check(start <= finish and (previous_finish is None or previous_finish <= start),
                  f"{label}: workflow {identifier} overlapped the previous window")
            previous_finish = finish
        raw = run["history"]
        relevant = {("EVENT_TYPE_" + name.upper()): name for name in COMPLETED}
        raw_events = [{"type": relevant[row["eventType"]], "seq": int(row["eventId"]), "at": row["eventTime"]}
                      for row in raw if row.get("eventType") in relevant]
        check(raw_events == events, f"{label}: raw history linkage")
    for identifier in BOOTSTRAP & by_id.keys():
        check(succeeded(by_id[identifier]), f"{label}: bootstrap {identifier}")
    return rows


def audit(output):
    run = load(output / "run.json")
    cleanup = load(output / "cleanup.json")
    result = {"frozen_commit": run["frozen_commit"], "case": run["case"], "repeat": run["repeat"],
              "execution": run["status"], "correctness": "missing", "timing": "missing",
              "cleanup": cleanup, "failures": []}
    if not (output / "trace.jsonl").is_file():
        return result
    case = PROTOCOL["cases"][run["case"]]
    truth = TRUTH[:len(case["due_offsets_s"]) + 1]
    logs = [json.loads(line) for line in (output / "trace.jsonl").read_text().splitlines()]
    grouped = {}
    for record in logs:
        if record["kind"] == "sample":
            grouped.setdefault(record["label"], []).append(record)
    recovery = grouped.get("recovery", [])
    verdicts = []
    observation_errors = []

    def check(condition, detail):
        if not condition:
            verdicts.append(detail)

    def observed(condition, detail):
        if not condition:
            observation_errors.append(detail)

    for name, digest in run["input_sha256"].items():
        observed(sha((HERE / name).read_bytes()) == digest, f"frozen input hash: {name}")
    if not recovery:
        if run.get("deadline_exceeded_with_healthy_dependencies"):
            result["correctness"] = "failed"
        return result | {"observation_errors": observation_errors}

    calendar = load(output / "calendar.json")
    planned = [(row["end"], offset) for row, offset in zip(truth[1:], case["due_offsets_s"], strict=True)]
    clock = next(record for record in logs if record["kind"] == "clock")
    stamp = utc(clock["utc"])
    observed(sha((output / "calendar.json").read_bytes()) == run["calendar_sha256"]
             and [(row["due_day"], utc(row["due_at"]) - stamp) for row in calendar] == planned,
             "frozen calendar")
    due = {row["due_day"]: utc(row["due_at"]) for row in calendar}
    origin = next(record["t0"] for record in logs if record["kind"] == "controller_restart")
    earliest_offset = stamp - clock["after"]
    latest_offset = stamp - clock["before"]
    restart = stamp + case["restart_offset_s"]
    observed(restart - earliest_offset <= origin <= restart - latest_offset + PROTOCOL["max_restart_lateness_s"],
             "bounded restart instant")
    for label, samples in grouped.items():
        observed(all(b["after"] - a["after"] <= PROTOCOL["max_sample_gap_s"] for a, b in zip(samples, samples[1:])),
                 f"{label}: observation gap")
        for sample in samples:
            snapshot = sample["snapshot"]
            offset = utc(snapshot["db_utc"])
            observed(max(earliest_offset - (offset - sample["before"]),
                         (offset - sample["after"]) - latest_offset) <= PROTOCOL["wall_offset_tolerance_s"],
                     f"{label}: clock mapping drift")
            check(snapshot["calendar"] == calendar, f"{label}: persisted calendar")
            published = snapshot["projection"]["windows"]
            acted = snapshot["windows"]
            check(all(row["due_day"] in due and due[row["due_day"]] <= utc(snapshot["db_utc"]) for row in acted),
                  f"{label}: a window materialized before its due date or outside calendar")
            verify_projection(snapshot["projection"], truth[:len(published)], check, label)
            execution_by_id = by_key(snapshot["workflows"], "id")
            for row in truth[1:]:
                if sample["after"] < due[row["end"]] - latest_offset:
                    check(not started(execution_by_id.get(row["workflow_id"])),
                          f"{label}: Temporal started {row['end']} before its due instant")

    measurements = {
        "first_dispatch": upper_bound(recovery, lambda s: dispatch_observed(s, truth[2]), origin,
                                      PROTOCOL["first_dispatch_s"]),
        "backlog_drain": upper_bound(recovery, lambda s: drain_observed(s, truth[:-1]), origin, case["drain_s"]),
        "new_dispatch": upper_bound(recovery, lambda s: dispatch_observed(s, truth[-1]),
                                    due[truth[-1]["end"]] - latest_offset, PROTOCOL["new_dispatch_s"]),
        "new_complete": upper_bound(recovery, lambda s: drain_observed(s, truth),
                                    due[truth[-1]["end"]] - latest_offset, PROTOCOL["new_complete_s"]),
    }
    result["measurements"] = measurements
    boot = next((sample["after"] - origin for sample in recovery
                 if sum(event["event"] == "boot" for event in sample["snapshot"]["trace"]) >= 2), None)
    first = measurements["first_dispatch"]["observed_upper_s"]
    drained = measurements["backlog_drain"]["observed_upper_s"]
    stopped = next(event["monotonic"] for event in logs if event["kind"] == "stop_confirmed")
    result["supporting_intervals_s"] = {
        "stop_confirmation_to_restart_request": origin - stopped,
        "restart_to_boot_observation_upper": boot,
        "drain_observation_minus_first_dispatch_observation": None if first is None or drained is None else drained - first,
    }
    result["timing"] = ("missing" if observation_errors else "failed" if any(m["status"] == "failed" for m in measurements.values())
                        else "passed" if all(m["status"] == "passed" for m in measurements.values()) else "missing")

    outage = grouped["outage"][-1]["snapshot"]
    check(stopped <= stamp + PROTOCOL["stop_by_offset_s"] - latest_offset, "stop confirmation after deadline")
    check(utc(outage["db_utc"]) >= due[truth[-2]["end"]], "outage snapshot earlier than last backlog due")
    verify_state(outage, truth[:2], check, "outage")
    check([run["id"] for run in outage["workflows"]] == [truth[1]["workflow_id"]], "outage Temporal windows")
    final = recovery[-1]["snapshot"]
    if run["status"] == "observed":
        verify_state(final, truth, check, "recovered")
        replayed = grouped["replay"][-1]["snapshot"]
        check(all(final[key] == replayed[key] for key in BUSINESS), "post-restart business replay changed state")
        observed(grouped["replay"][-1]["after"] - grouped["replay_boot"][-1]["after"]
                 >= PROTOCOL["replay_observation_s"], "post-recovery observation elapsed")
        trace = replayed["trace"]
        check(sum(e["event"] == "boot" for e in trace) == 3 and sum(e["event"] == "graceful_exit" for e in trace) == 2,
              "exact scheduler boots and graceful exits")
        subjects = [e["subject"] for e in trace if e["event"] in ("discovered", "claimed", "complete")]
        check(set(subjects) == set(due), "scheduler audit subjects differ from calendar")
        previous_complete = 0
        recovery_boot = [row["seq"] for row in trace if row["event"] == "boot"]
        for window in truth[1:]:
            day = window["end"]
            rows = [event for event in trace if event["subject"] == day]
            check([event["event"] for event in rows] == ["discovered", "claimed", "complete"], f"{day}: one lifecycle")
            if len(rows) == 3:
                check(due[day] <= utc(rows[0]["at"]) <= utc(rows[1]["at"]) <= utc(rows[2]["at"]),
                      f"{day}: durable event order")
                check(previous_complete < rows[1]["seq"], f"{day}: dispatcher processed windows serially")
                if len(recovery_boot) == 3 and window != truth[1]:
                    check(recovery_boot[1] < rows[0]["seq"], f"{day}: materialized before recovery process")
                previous_complete = rows[2]["seq"]
        verify_history(output / "outage-histories.json", truth[:2], check, "outage")
        runs = verify_history(output / "recovered-histories.json", truth, check, "recovered")
        reruns = verify_history(output / "replayed-histories.json", truth, check, "replayed")
        check(runs == reruns, "Temporal census or immutable workflow history changed on replay")
        isolation = [entry for entry in logs if entry["kind"] == "isolation"]
        check([entry["stopped"] for entry in isolation] == [False, True, False, True, False]
              and all(entry["internal_network"] and entry["published_ports"] == 0 for entry in isolation),
              "isolation and normal process stops")
        check(all(len({entry["services"][name]["started_at"] for entry in isolation}) == 1
                  for name in ("postgres", "temporal", "driver", "worker")), "dependency process restarted")
        check(cleanup.get("cleaned") is True and not any(cleanup["leftovers"].values()), "isolated cleanup")
        result["correctness"] = "missing" if observation_errors else "failed" if verdicts else "passed"
    elif verdicts or (run.get("deadline_exceeded_with_healthy_dependencies") and not observation_errors):
        result["correctness"] = "failed"
    result["failures"] = sorted(set(verdicts))
    result["observation_errors"] = sorted(set(observation_errors))
    if observation_errors:
        result["timing"] = "missing"
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    verdict = audit(args.evidence)
    print(json.dumps(verdict, indent=2, sort_keys=True))
    raise SystemExit(0 if verdict["correctness"] == verdict["timing"] == "passed" else 1)
