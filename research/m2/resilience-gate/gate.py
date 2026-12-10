import asyncio
import json
import sys
import time
from http.client import HTTPConnection

from common import PROTOCOL_SHA, events, require
from export import cursor_snapshot, export_results
from notification import dispatch_round, init_outbox, serve, snapshot, verify_final, verify_first
from pilot import sql_guards, validate_export
from pubmed import verify_pubmed
from scheduler import (SCHEDULE, advance_clock, boot_count, business_snapshot, schedule_rows,
                       scheduler_loop, seed_history, wait_for_eligible_rows)
from store import ROOT, VERSION, canonical_json, digest


def wait_for(check, seconds=65):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.25)
    raise TimeoutError("gate checkpoint not reached")


def check_interruption():
    wait_for(lambda: wait_for_eligible_rows({SCHEDULE["first_due"]: ("complete", 1), SCHEDULE["interrupted"]: ("retry", 1)}))
    rows = cursor_snapshot("incremental", SCHEDULE["interrupted"])
    europe = next(row for row in rows if row["source"] == "europe_pmc")
    require(europe["next_marker"] == "p:2" and europe["pages"] == [0]
            and europe["covered_until"] == SCHEDULE["first_due"], "the interrupted page advanced its source cursor")
    return {"windows": schedule_rows(), "cursors": rows}


def check_outage():
    advance_clock(SCHEDULE["restart_clock"])
    time.sleep(1)
    rows = schedule_rows()
    dates = [row["due_day"] for row in rows]
    require(dates == [SCHEDULE["first_due"], SCHEDULE["interrupted"]], "outage window was somehow already materialized")
    missing = SCHEDULE["expected_unmaterialized_while_stopped"]
    require(all(day not in dates for day in missing), "expected calendar gaps not present")
    require(len(export_results(VERSION)["windows"]) == 2, "partial window became visible during outage")
    return {"clock": SCHEDULE["restart_clock"], "persisted_before_restart": rows, "absent_due_days": missing}


def check_recovery():
    expected = {day: ("complete", attempts) for day, attempts in SCHEDULE["expected_attempts"].items()}
    wait_for(lambda: wait_for_eligible_rows(expected))
    final = business_snapshot()
    history = json.loads((ROOT / "expected.json").read_text())["windows"]
    history.extend([
        {"lane":"incremental","start":"2025-01-05","end":"2025-01-07","pubmed":["900000008","900000009"],
         "europe_pmc":["900000008","900000010"],"new":[]},
        {"lane":"incremental","start":"2025-01-06","end":"2025-01-08","pubmed":[],"europe_pmc":[],"new":[]},
    ])
    validate_export(final["projection"], history)
    last = cursor_snapshot("incremental", SCHEDULE["restart_clock"])
    require(all(row["status"] == "complete" and row["covered_until"] == SCHEDULE["restart_clock"] for row in last),
            "recovered sources did not reach the expected watermark")
    resumed = next(row for row in final["windows"] if row["due_day"] == SCHEDULE["interrupted"])["result"]["sources"]
    require(resumed["europe_pmc"] == {"committed_pages": 1, "duplicate_pages": 0, "resumed_at": 1}
            and resumed["pubmed"]["committed_pages"] == 0, "recovery did not resume exactly the interrupted source page")
    journal = events("scheduler")
    actual_dates = [row["subject"] for row in journal if row["event"] == "discovered"]
    require(actual_dates == list(expected), "independent schedule discovery did not cover each due date once")
    restarted = [row["subject"] for row in journal if row["event"] == "discovered" and row["details"]["through"] == SCHEDULE["restart_clock"]]
    require(restarted == SCHEDULE["expected_unmaterialized_while_stopped"], "restart did not discover missing dates")
    projection_windows = [{"lane": window["lane"], "start": window["start"], "end": window["end"], "new": window["new"],
                           "ids": {source: [item["pmid"] for item in detail["observations"]]
                                   for source, detail in window["sources"].items()}}
                          for window in final["projection"]["windows"]]
    return {"rows": final["windows"], "last_cursors": last,
            "projection_windows": projection_windows,
            "projection_sha256": digest(canonical_json(final["projection"])),
            "stable_snapshot_sha256": digest(canonical_json(final)), "audit": journal}


def check_restarts(boots, baseline):
    wait_for(lambda: boot_count() == boots)
    observed = digest(canonical_json(business_snapshot()))
    require(observed == baseline, "actual scheduler restart changed settled business state")
    return {"purpose": "post-recovery idempotence", "boot_count": boots, "same_snapshot": True, "sha256": observed}


def notice_health():
    connection = HTTPConnection("notification", 8080, timeout=2)
    try:
        connection.request("GET", "/health")
        response = connection.getresponse()
        require(response.status == 200, "fixture notification service not ready")
        response.read()
    finally:
        connection.close()


def notice_first():
    init_outbox()
    dispatch_round()
    observed = snapshot()
    verify_first(observed)
    return observed


def notice_final():
    dispatch_round()
    observed = snapshot()
    journal = verify_final(observed)
    dispatch_round()
    require(snapshot() == observed and events("sender") == journal, "duplicate dispatch changed a settled or uncertain notification")
    return {"cases": observed, "sender_audit": journal, "duplicate_tick_unchanged": True}


def main(action, args):
    if action == "scheduler":
        asyncio.run(scheduler_loop())
        return
    if action == "receiver":
        serve()
        return
    if action == "notice-health":
        notice_health()
        return
    operations = {
        "history": lambda: asyncio.run(seed_history()),
        "first-window": lambda: wait_for(lambda: wait_for_eligible_rows({SCHEDULE["first_due"]: ("complete", 1)})),
        "interrupt-clock": lambda: advance_clock(SCHEDULE["interrupted"]),
        "interrupted": check_interruption,
        "outage": check_outage,
        "recover": check_recovery,
        "restart-check": lambda: check_restarts(int(args[0]), args[1]),
        "pubmed": verify_pubmed,
        "notice-first": notice_first,
        "notice-final": notice_final,
        "guards": sql_guards,
    }
    result = operations[action]()
    if result is not None:
        print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
