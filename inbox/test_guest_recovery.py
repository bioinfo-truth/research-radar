"""HTTP replay tests with a PubMed response barrier and synthetic private libraries."""
import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.client import HTTPConnection
from urllib.parse import urlsplit
from unittest.mock import Mock

from . import test_guest_zotero as fixture
from .guest_zotero import Denied, SEARCH, TTL
from .test_guest_pubmed import page, summaries

IDS = ["900111001", "900111002"]
CASES = ("A1", "A2", "A3", "A4", "A5", "A6-disable", "A6-change", "A7", "A8",
         "A9-visitor", "A9-disconnect", "A9-library", "A9-expire")


def log(**data):
    print(json.dumps(dict(utc=datetime.now(timezone.utc).isoformat(), **data)), flush=True)


class Trial:
    def __init__(self, client, case):
        self.client, self.case = client, case
        self.service = client.service
        self.provider = client.provider
        client.login()
        self.fields = client.prepare()
        self.rid = self.fields["request_id"]
        self.sid = self.service.digest(client.cookies["a"].split("=", 1)[1])
        self.epoch = client.bindings["a"]
        self.service.schedule = Mock(wraps=self.service.schedule)
        self.service.workers.submit = Mock(wraps=self.service.workers.submit)
        self.snapshots = {}
        self.attempts = []
        self.auth_status = []
        original = self.provider.open

        def transport(request, **kwargs):
            url = urlsplit(request.full_url)
            if url.hostname == "api.zotero.org" and request.method != "GET":
                self.attempts.append((request.method, url.path, json.loads(request.data)))
            response = original(request, **kwargs)
            if url.path == "/keys/current":
                self.auth_status.append(response.status)
            return response

        self.provider.open = transport

    def snapshot(self, step, **data):
        service = self.service
        try:
            with service.session(self.sid, self.epoch) as session:
                batches = session["batches"]
                batch = batches.get(self.rid, {})
                target = session["topics"][fixture.TOPIC]
                local = dict(ids=list(batches), original_id=self.rid, stored="response" in batch,
                             same_revision=batch.get("revision") == target["revision"],
                             enabled=target["enabled"], target=target["name"],
                             results=batch.get("results"))
        except Denied:
            local = None
        calls = [urlsplit(c.args[0].full_url).path for c in self.client.pubmed.call_args_list]
        auth = sum(r.method == "GET" and urlsplit(r.full_url).path == "/keys/current"
                   for r in self.provider.requests)
        effects = dict(pubmed=calls, schedule=service.schedule.call_count,
                       submit=service.workers.submit.call_count, attempts=self.attempts,
                       libraries=self.provider.libraries, provider_writes=self.provider.writes)
        # Freeze mutable provider rows before another operation can change them.
        entry = dict(local=local, effects=json.loads(json.dumps(effects)), auth_get=auth,
                     auth_since_preview=self.auth_status.copy(), **data)
        self.snapshots[step] = entry
        log(case=self.case, request_id=self.rid, step=step, **entry)

    def post(self, step, endpoint, visitor="a", **body):
        conn = HTTPConnection(self.client.server.host, timeout=10)
        try:
            path = SEARCH if endpoint == SEARCH else "/api/zotero/" + endpoint
            conn.request("POST", path, json.dumps(body),
                         {"Cookie": self.client.cookies[visitor], "Origin": fixture.ORIGIN,
                          "Content-Type": "application/json"})
            with conn.getresponse() as response:
                raw = json.loads(response.read() or "{}")
                code = response.status
        finally:
            conn.close()
        deadline = time.monotonic() + 5
        while True:
            with self.service.lock:
                if not self.service.running:
                    break
            if time.monotonic() > deadline:
                raise TimeoutError("worker did not settle")
            time.sleep(.005)
        self.snapshot(step, visitor=visitor, endpoint=endpoint, keys=sorted(body),
                      http=code, body=raw)

    def settings(self, enabled, alias="候选"):
        self.client.call("settings", topic_id=fixture.TOPIC, enabled=enabled, alias=alias)

    def observe(self):
        case, client = self.case, self.client
        retry = dict(request_id=self.rid)
        recover = dict(retry, recover=True)
        entered, release = threading.Event(), threading.Event()
        if case.startswith("A6"):
            self.provider.fail["甲"] = "before"

        def upstream(request, **kwargs):
            if request.full_url.split("?")[0].endswith("esearch.fcgi"):
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("response barrier timed out")
                log(case=case, upstream="TimeoutError" if case == "A8" else "esearch return")
                if case == "A8":
                    raise TimeoutError
                return page(IDS)
            return summaries(IDS[:1] if case == "A7" else IDS)

        client.pubmed.side_effect = upstream
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.post, "discarded", SEARCH, **self.fields)
            try:
                if not entered.wait(5):
                    raise RuntimeError("no ESearch")
                self.snapshot("reserved")
                if case == "A2":
                    self.settings(False)
                if case == "A3":
                    self.settings(True, "New")
                self.snapshot("before_release")
            finally:
                release.set()
            future.result()

        # Only the observer retains the first body. Recovery uses no response data.
        visitor = "a"
        if case == "A4":
            self.provider.revoked.add("11")
            log(case=case, event="revoke user 11")
            self.post("duplicate", SEARCH, **self.fields)
        elif case == "A5":
            self.post("duplicate", SEARCH, **self.fields)
            self.post("mismatch", SEARCH, **dict(self.fields, query="different"))
        elif case.startswith("A6"):
            self.settings(case.endswith("change"), "New")
        elif case == "A9-visitor":
            visitor = "b"
            client.login(visitor, "22")
        elif case == "A9-disconnect":
            client.call("disconnect")
        elif case == "A9-library":
            client.login(user="22")
        elif case == "A9-expire":
            client.now += TTL + 1
        self.snapshot("before_reads")
        for step in ("read1", "read2"):
            self.post(step, "status", visitor, **recover)
        if case in ("A2", "A3", "A4") or case.startswith(("A6", "A9")):
            self.post("retry", "retry", visitor, **retry)
        if case in ("A2", "A3") or case.startswith("A6"):
            self.settings(True)
            self.post("reenabled_retry", "retry", **retry)
            self.post("reenabled_read", "status", **recover)
        return self.snapshots


@unittest.skipUnless(fixture.Fernet, "Optional guest OAuth dependencies required")
class RecoveryTest(unittest.TestCase):
    def test_recovery(self):
        observations = {}
        for case in CASES:
            client = fixture.GuestTest()
            try:
                client.setUp()
                observations[case] = Trial(client, case).observe()
            finally:
                client.doCleanups()
        for case, steps in observations.items():
            with self.subTest(case=case):
                checks = evaluate(case, steps)
                failures = [label for label, ok in checks.items() if not ok]
                log(case=case, checks=checks, failures=failures)
                self.assertEqual(failures, [])


def evaluate(case, steps):
    first = steps["discarded"]
    payload = first["body"].copy()
    sync = payload.pop("sync", {})
    effects = first["effects"]
    stale = case in ("A2", "A3")
    failed = case.startswith("A6")
    denied = case == "A4" or case.startswith("A9")
    count = {"A7": 1, "A8": 0}.get(case, 2)
    state, reason = {"A7": ("partial", "missing_records"), "A8": ("failed", "timeout")}.get(
        case, ("complete", ""))
    writes = 0 if stale or not count else count + 1
    reserved = steps["reserved"]["local"]
    barrier = steps["before_release"]["local"]
    ids = reserved["ids"]
    lib = effects["libraries"]["11"]
    checks = {
        "reservation": ids == [reserved["original_id"]] and reserved["same_revision"] and not reserved["stored"],
        "barrier": barrier["ids"] == ids and not barrier["stored"]
        and barrier["same_revision"] == (not stale) and barrier["enabled"] == (case != "A2")
        and (barrier["target"] != reserved["target"]) == (case == "A3"),
        "original": first["http"] == (504 if case == "A8" else 200)
        and (payload.get("state"), payload.get("reason")) == (state, reason)
        and payload.get("hit_count", -1) == (None if case == "A8" else 2)
        and payload.get("fetched_count") == count
        and [item["pmid"] for item in payload["items"]] == IDS[:count],
        "stored": first["local"]["stored"] and first["local"]["ids"] == ids,
        "upstream": [p.split("/")[-1] for p in effects["pubmed"]] ==
        ["esearch.fcgi", "esummary.fcgi"][:1 if not count else 2],
        "schedule": effects["schedule"] == effects["submit"] == int(bool(writes)),
        "attempts": len(effects["attempts"]) == len(effects["provider_writes"]) == writes,
        "actual": len(lib["collections"]) == int(bool(writes))
        and [row["data"]["extra"] for row in lib["items"]] ==
        ["PMID: " + i for i in (IDS[1:] if failed else IDS[:count] if writes else [])],
        "initial_receipt": sync.get("retryable") == 0,
    }
    base = steps["before_reads"]
    previous = base
    for name in ("read1", "read2", "reenabled_read"):
        if name not in steps:
            continue
        row = steps[name]
        body = row["body"]
        receipt = body.get("sync", {})
        if denied:
            checks[name] = row["http"] == 403 and body == {}
        else:
            checks[name] = (row["http"] == 200 and body.get("status") == first["http"]
                            and body.get("response") == payload)
            checks[name + "_auth"] = row["auth_get"] == previous["auth_get"] + 1
            checks[name + "_receipt"] = (receipt.get("retryable") == 0
                                          and receipt.get("created") == (0 if stale else count - int(failed))
                                          and receipt.get("failed") == (count if stale else int(failed)))
            checks[name + "_batch"] = row["local"] == previous["local"]
        previous = steps["reenabled_retry"] if name == "read2" and "reenabled_retry" in steps else row
    for name in ("retry", "reenabled_retry", "mismatch"):
        if name in steps:
            checks[name] = steps[name]["http"] == 403 and steps[name]["body"] == {}
    if "duplicate" in steps:
        dup = steps["duplicate"]
        checks["duplicate_auth"] = dup["auth_get"] == first["auth_get"] + 1
        checks["duplicate"] = ((dup["http"], dup["body"]) == (403, {}) if denied else
                               dup["http"] == 200 and dup["body"] ==
                               dict(payload, sync=steps["read1"]["body"].get("sync")))
    if case == "A4":
        checks["revocation"] = steps["duplicate"]["auth_since_preview"][-1:] == [403]
    if failed:
        checks["fault"] = first["local"]["results"] == ["failed", "created"]
    if stale or failed:
        checks["revision"] = (not base["local"]["same_revision"]
                              and steps["reenabled_read"]["local"]["enabled"]
                              and not steps["reenabled_read"]["local"]["same_revision"])
    for name, row in steps.items():
        if name in ("reserved", "before_release", "discarded"):
            continue
        # Logging into another library creates an empty mock library for user 22.
        after = row["effects"]
        checks[name + "_stable"] = (dict(after, libraries=effects["libraries"]) == effects
                                    and after["libraries"]["11"] == lib
                                    and not any(v["items"] or v["collections"]
                                                for k, v in after["libraries"].items() if k != "11")
                                    and (not row["local"] or row["local"]["ids"] == ids))
    return checks
