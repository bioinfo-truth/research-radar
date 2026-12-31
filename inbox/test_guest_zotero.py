"""Synthetic OAuth, E-utilities and Zotero transports. No external traffic."""
import io
import json
import tempfile
import threading
import time
import unittest
import uuid
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from . import guest_pubmed
from .guest_server import GuestServer
from .guest_zotero import GuestZotero, OAuth, SEARCH
from .guest_zotero_api import PersonalLibrary, ZoteroError
from .test_guest_pubmed import page, summaries

try:
    from cryptography.fernet import Fernet
    import oauthlib.oauth1
except ImportError:
    Fernet = None

ORIGIN = "https://guest.invalid"
TOPIC = "T123-456"


class Response(io.BytesIO):
    length = 0

    def __init__(self, body, status=200, **headers):
        super().__init__(body.encode() if isinstance(body, str) else json.dumps(body).encode())
        self.status, self.headers = status, headers


class Provider:
    def __init__(self):
        self.user = "11"
        self.tokens = {}
        self.libraries = {}
        self.revoked = set()
        self.writes = []
        self.fail = {}
        self.requests = []

    def open(self, request, **kwargs):
        url = urlsplit(request.full_url)
        self.requests.append(request)
        if url.hostname == "www.zotero.org":
            assert request.method == "POST" and "oauth_signature=" in request.headers["Authorization"]
            if url.path == "/oauth/request":
                token = uuid.uuid4().hex
                self.tokens[token] = self.user
                return Response(f"oauth_token={token}&oauth_token_secret=temp&oauth_callback_confirmed=true")
            assert url.path == "/oauth/access"
            token, = [t for t in self.tokens if t in request.headers["Authorization"]]
            user = self.tokens[token]
            return Response(f"oauth_token=unused&oauth_token_secret=synthetic-{user}&userID={user}")
        assert url.hostname == "api.zotero.org"
        user = request.headers["Zotero-api-key"].removeprefix("synthetic-")
        if user in self.revoked:
            return Response({}, 403)
        if url.path == "/keys/current":
            return Response(dict(userID=int(user), username="Visitor" + user,
                                 access=dict(user=dict(library=True, write=True))))
        assert url.path.startswith("/users/" + user + "/")
        lib = self.libraries.setdefault(user, dict(collections=[], items=[], version=1))
        kind = url.path.split("/")[3]
        rows = lib[kind]
        if request.method == "GET":
            assert parse_qs(url.query)["includeTrashed"] == ["1"]
            if request.headers.get("If-modified-since-version") == str(lib["version"]):
                return Response("", 304)
            return Response(rows, **{"Last-Modified-Version": lib["version"], "Total-Results": len(rows)})
        data = json.loads(request.data)
        self.writes.append((user, kind, data))
        version = int(request.headers["If-unmodified-since-version"])
        if request.method == "PATCH":
            row, = [r for r in rows if r["key"] == url.path.split("/")[-1]]
            assert version == row["version"] and set(data) == {"collections"}
            row["data"].update(data)
            lib["version"] += 1
            row["version"] = lib["version"]
            return Response("", 204)
        assert request.method == "POST"
        if kind == "items" and "key" in data[0]:
            # Alternative preconditions, never assume both. Model a server
            # that prefers an explicit object version and replaces all data.
            change, = data
            row, = [r for r in rows if r["key"] == change["key"]]
            if "version" in change:
                if row["version"] != change["version"]:
                    return Response({"failed": {"0": {"code": 412}}})
            elif version != lib["version"]:
                return Response({}, 412)
            row["data"] = {k: v for k, v in change.items() if k not in ("key", "version")}
            lib["version"] += 1
            row["version"] = lib["version"]
            return Response({"successful": {"0": row}})
        assert version == lib["version"]
        fault = self.fail.pop(data[0].get("title"), None)
        if fault == "before":
            return Response({"failed": {"0": {"code": 503}}})
        lib["version"] += 1
        letters = "ABCDEFGHIJKLMNPQRSTUVWXYZ"
        prefix, suffix = divmod(len(rows), len(letters))
        row = dict(key="AAAAAA" + letters[prefix] + letters[suffix], data=data[0], version=lib["version"])
        rows.append(row)
        if fault == "after":
            raise TimeoutError
        return Response({"successful": {"0": row}})


class MembershipResponseTest(unittest.TestCase):
    def test_single_object_result(self):
        key = "CCCCCCCC"
        target = "BBBBBBBB"
        data = dict(itemType="journalArticle", key=key, version=1, title="Curated",
                    extra="PMID: 101", collections=["DDDDDDDD"], creators=[{"name": "Team"}])
        item = dict(key=key, version=1, data=data)
        updated = dict(data, version=5, collections=["DDDDDDDD", target])
        row = dict(key=key, version=5, data=updated)
        ok = {"0": row}
        failed = {"0": {"code": 412}}
        paper = dict(pmid="101", doi="", title="Candidate")
        for reply in ({"successful": ok}, {"failed": failed}, {"unchanged": {"0": key}},
                      {"successful": ok, "failed": failed}, {"successful": {"1": row}},
                      {"successful": ok, "failed": None}, {"successful": {"0": row, "1": row}},
                      {"successful": {"0": dict(row, key="EEEEEEEE")}},
                      {"successful": {"0": dict(row, data=dict(updated, title=""))}},
                      {"successful": {"0": dict(row, data=dict(updated, collections=[target]))}}):
            with self.subTest(reply=reply):
                api = PersonalLibrary("11", "synthetic")
                api.target_version = 4
                with patch.object(api, "top", return_value=(4, [item])), \
                        patch.object(api, "collections", return_value=(5, {target: "Wait"})), \
                        patch.object(api, "_request", return_value=(200, {}, json.dumps(reply))) as send:
                    if reply == {"successful": ok}:
                        self.assertEqual(api.sync_one(paper, target, "Wait", lambda: None), "reused")
                    else:
                        with self.assertRaises(ZoteroError):
                            api.sync_one(paper, target, "Wait", lambda: None)
                    self.assertEqual(send.call_count, 1)
                    self.assertEqual(send.call_args.kwargs["headers"]["If-Unmodified-Since-Version"], "4")
                    self.assertEqual(json.loads(send.call_args.kwargs["data"]),
                                     [{k: v for k, v in updated.items() if k != "version"}])


@unittest.skipUnless(Fernet, "Optional guest OAuth dependencies required")
class GuestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "state"
        self.key = Fernet.generate_key()
        self.now = 1000
        self.provider = Provider()
        self.cookies = {}
        self.bindings = {}
        for target, value in (("inbox.guest_zotero_api.build_opener", lambda *a: self.provider),
                              ("inbox.guest_pubmed.INTERVAL", 0), ("inbox.guest_pubmed._next_start", 0)):
            mock = patch(target, value)
            mock.start()
            self.addCleanup(mock.stop)
        fake = patch.object(guest_pubmed, "build_opener")
        self.pubmed = fake.start().return_value.open
        self.addCleanup(fake.stop)
        self.start()
        self.addCleanup(self.stop)

    def start(self):
        self.service = GuestZotero(self.path, self.key, ORIGIN, OAuth("app", "synthetic"),
                                   clock=lambda: self.now)
        self.server = GuestServer(zotero=self.service)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.01,))
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def call(self, action, visitor="a", status=200, origin=ORIGIN, **fields):
        if action in ("settings", "disconnect"):
            fields.setdefault("connection_id", self.bindings[visitor])
        conn = HTTPConnection(self.server.host, timeout=5)
        path = action if action.startswith("/") else "/api/zotero/" + action
        get = path == "/" or "callback?" in path
        conn.request("GET" if get else "POST", path, None if get else json.dumps(fields),
                     {"Origin": origin, "Cookie": self.cookies.get(visitor, ""),
                      "Content-Type": "application/json"})
        with conn.getresponse() as response:
            raw = response.read()
            self.assertEqual(response.status, status, raw)
            cookie = response.getheader("Set-Cookie")
            if cookie:
                self.assertIn("Secure; HttpOnly; SameSite=Lax", cookie)
                self.cookies[visitor] = cookie.split(";")[0]
            self.assertNotIn(b"synthetic-", raw)
            result = (raw if path == "/" else response.getheader("Location")) if get else json.loads(raw or "{}")
        conn.close()
        return result

    def begin(self, visitor):
        url = self.call("connect", visitor)["authorize_url"]
        self.assertEqual(urlsplit(url).hostname, "www.zotero.org")
        return "/api/zotero/callback?oauth_token=" + parse_qs(urlsplit(url).query)["oauth_token"][0]

    def login(self, visitor="a", user="11"):
        self.provider.user = user
        callback = self.begin(visitor) + "&oauth_verifier=ok"
        self.assertEqual(self.call(callback, visitor, 303), "/#zotero-connected")
        self.assertEqual(self.call(callback, visitor, 303), "/#zotero-error")
        info = self.call("connection", visitor, topic_id=TOPIC)
        self.bindings[visitor] = info["connection_id"]
        self.assertFalse(info["enabled"])
        self.call("settings", visitor, topic_id=TOPIC, enabled=True, alias="候选")

    def prepare(self, visitor="a", topic=TOPIC):
        preview = self.call("preview", visitor, topic_id=topic)
        return dict(topic_id=topic, request_id=str(uuid.uuid4()), preview_id=preview["preview_id"],
                    query="private-test", start="2024-12-16", end="2026-12-16")

    def upstream(self, ids):
        rows = {i: dict(uid=i, title="Paper " + i, source="Journal",
                        articleids=[dict(idtype="doi", value="10.0000/" + i)]) for i in ids}
        self.pubmed.side_effect = [page(ids), summaries(ids, **rows)]

    def wait(self, fields, visitor="a"):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = self.call("status", visitor, request_id=fields["request_id"])["sync"]
            if result["state"] != "pending":
                return result
            time.sleep(.005)
        self.fail("worker did not finish")

    def test_two_rounds_and_overlap(self):
        self.assertIn(b'data-zotero="1"', self.call("/"))
        self.login()
        ids = [str(i) for i in range(100, 117)]
        batches = []
        for outcome in ("created", "reused"):
            fields = self.prepare()
            batches.append(fields)
            self.upstream(ids)
            self.assertEqual(self.call(SEARCH, **fields)["fetched_count"], 17)
            self.assertEqual(self.wait(fields)[outcome], 17)
            self.assertEqual(self.call(SEARCH, **fields)["sync"][outcome], 17)
        self.assertEqual(self.pubmed.call_count, 4)
        self.assertEqual(len(self.provider.writes), 18)
        self.assertEqual(self.wait(batches[0])["created"], 17)
        self.call("settings", topic_id="T2", enabled=True, alias="候选")
        fields = self.prepare(topic="T2")
        self.upstream(["101", "120"])
        self.call(SEARCH, **fields)
        self.assertEqual(self.wait(fields)["reused"], 1)
        lib = self.provider.libraries["11"]
        self.assertEqual(len(lib["items"]), 18)
        self.assertEqual(len(lib["items"][1]["data"]["collections"]), 2)
        self.assertEqual(len(lib["collections"]), 2)
        self.assertNotIn("private-test", str(self.provider.writes))
        self.assertNotIn(TOPIC, str(self.provider.writes))
        for marker in (b"synthetic-11", b"private-test", b"Paper 101"):
            self.assertNotIn(marker, self.path.read_bytes())

    def test_timeout_partial_restart(self):
        self.login()
        self.provider.fail = {"Paper 1": "after", "Paper 2": "before"}
        self.upstream(["1", "2", "3"])
        fields = self.prepare()
        self.call(SEARCH, **fields)
        result = self.wait(fields)
        self.assertEqual((result["state"], result["created"], result["retryable"]), ("partial", 1, 2))
        self.stop()
        self.start()
        self.assertEqual(self.wait(fields), result)
        self.call("retry", request_id=fields["request_id"])
        result = self.wait(fields)
        self.assertEqual((result["created"], result["reused"], result["failed"]), (2, 1, 0))
        self.assertEqual(len(self.provider.libraries["11"]["items"]), 3)
        self.assertEqual(self.pubmed.call_count, 2)

    def test_isolation(self):
        self.call("connect", origin="https://wrong.invalid", status=403)
        cancel = self.begin("a")
        self.assertEqual(self.call(cancel, status=303), "/#zotero-error")
        self.assertEqual(self.call(cancel + "&oauth_verifier=x", status=303), "/#zotero-error")
        self.login()
        self.login("b", "22")
        fields = self.prepare()
        self.call(SEARCH, "b", 403, **fields)
        for extra in ("items", "user", "key", "upstream"):
            self.call(SEARCH, status=403, **fields, **{extra: "no"})
        self.pubmed.assert_not_called()
        self.upstream(["1"])
        self.call(SEARCH, **fields)
        self.assertEqual(self.wait(fields)["created"], 1)
        ref = self.call("connection", topic_id=TOPIC)["collections"][0]["ref"]
        self.call("settings", "b", 403, topic_id=TOPIC, enabled=True, collection_ref=ref)
        self.call("retry", "b", 403, request_id=fields["request_id"])
        self.call("status", "b", 403, request_id=fields["request_id"])
        self.call("status", "b", 403, request_id=fields["request_id"], recover=True)
        self.call("retry", status=403, request_id=fields["request_id"], recover=True)
        recovered = self.call("status", request_id=fields["request_id"], recover=True)
        self.assertEqual(recovered["response"]["items"][0]["pmid"], "1")
        self.assertEqual(self.pubmed.call_count, 2)
        self.call("settings", topic_id=TOPIC, enabled=False)
        self.call("retry", status=403, request_id=fields["request_id"])
        old = self.bindings["a"]
        self.call("disconnect")
        self.login(user="33")
        self.call("settings", status=403, topic_id=TOPIC, enabled=True, connection_id=old)
        self.call("disconnect", status=403, connection_id=old)
        self.call("status", status=403, request_id=fields["request_id"])
        b = self.prepare("b")
        self.upstream(["1"])
        self.call(SEARCH, "b", **b)
        self.assertEqual(self.wait(b, "b")["created"], 1)
        self.provider.revoked.add("22")
        self.call("retry", "b", 403, request_id=b["request_id"])
        self.assertFalse(self.call("connection", "b", topic_id=TOPIC)["connected"])
        self.now += 86401
        self.assertFalse(self.call("connection", topic_id=TOPIC)["connected"])
        self.assertEqual([w[0] for w in self.provider.writes], ["11", "11", "22", "22"])

    def test_conflicts_trash_and_preservation(self):
        self.login()
        lib = self.provider.libraries["11"]
        lib["collections"].append(dict(key="BBBBBBBB", data=dict(name="Existing")))
        lib["version"] = 4  # The approved snapshot is newer than the matched item.
        original = dict(itemType="journalArticle", DOI="https://doi.org/10.0000/1",
                        title="Curated", tags=["screened"], collections=["CCCCCCCC"],
                        extra="Human decision", relations={"x": "y"})
        for i, data in enumerate([
                original.copy(), dict(original, DOI="10.0000/2", deleted=True),
                dict(original, DOI="10.0000/3", extra="PMID: 333"),
                dict(original, DOI="10.0000/4"), dict(original, DOI="", extra="PMID: 4"),
                dict(itemType="attachment", title="File"), dict(itemType="note", note="Keep")]):
            lib["items"].append(dict(key="DEFGHJK"[i] * 8, data=data, version=1))
        choice = self.call("connection", topic_id=TOPIC)["collections"][0]
        self.call("settings", topic_id=TOPIC, enabled=True, collection_ref=choice["ref"])
        self.upstream(["1", "2", "3", "4"])
        fields = self.prepare()
        self.call(SEARCH, **fields)
        result = self.wait(fields)
        self.assertEqual((result["reused"], result["review"], result["failed"]), (1, 3, 0))
        self.assertEqual(lib["items"][0]["data"], dict(original, collections=["CCCCCCCC", "BBBBBBBB"]))
        # The item was read at v1 but the write must use only the library
        # version. Check the full wire object, including the original fields.
        self.assertEqual(self.provider.writes, [("11", "items", [
            dict(original, key="DDDDDDDD", collections=["CCCCCCCC", "BBBBBBBB"])])])

    def test_simultaneous_confirmations_and_disable(self):
        from concurrent.futures import ThreadPoolExecutor

        self.login()
        first, second = self.prepare(), self.prepare()
        self.upstream(["1"])
        self.pubmed.side_effect = list(self.pubmed.side_effect) + [page(["1"]), summaries(["1"])]
        entered, release = threading.Event(), threading.Event()
        original = self.provider.open

        def slow(request, **kwargs):
            if request.full_url.endswith("/items"):
                entered.set()
                release.wait(4)
            return original(request, **kwargs)

        self.provider.open = slow
        with ThreadPoolExecutor(2) as pool:
            duplicate = [pool.submit(self.call, SEARCH, **first) for _ in range(2)]
            try:
                self.assertTrue(entered.wait(3))
                self.call(SEARCH, **second)
            finally:
                release.set()
            for future in duplicate:
                self.assertEqual(future.result()["fetched_count"], 1)
        self.assertEqual(self.wait(first)["created"], 1)
        self.assertEqual(self.wait(second)["reused"], 1)
        self.assertEqual(len(self.provider.libraries["11"]["items"]), 1)
        self.assertEqual(self.pubmed.call_count, 4)
        fields = self.prepare()
        self.call("settings", topic_id=TOPIC, enabled=False)
        self.call(SEARCH, status=403, **fields)
        self.assertEqual(self.pubmed.call_count, 4)

    def test_only_actual_records_in_truncated_and_partial_batches(self):
        self.login()
        ids = [str(1000 + i) for i in range(50)]
        rows = {i: dict(uid=i, title="Paper " + i) for i in ids}
        self.pubmed.side_effect = [page(ids, 51), summaries(ids, **rows),
                                  page(["1000", "1050"]), summaries(["1000"], **rows)]
        for state, count, outcome in (("truncated", 50, "created"), ("partial", 1, "reused")):
            fields = self.prepare()
            response = self.call(SEARCH, **fields)
            self.assertEqual((response["state"], response["fetched_count"]), (state, count))
            self.assertEqual(self.wait(fields)[outcome], count)
        self.assertEqual(self.pubmed.call_count, 4)
        self.assertEqual(len(self.provider.writes), 51)
        self.assertEqual({row["data"]["extra"] for row in self.provider.libraries["11"]["items"]},
                         {"PMID: " + i for i in ids})

    def test_reject_wrong_owner_and_permissions(self):
        original = self.provider.open
        for uid, access in [(22, dict(library=True, write=True)), (11, dict(library=True)),
                            (11, dict(library=True, write=True, notes=True))]:
            def mismatch(request, **kwargs):
                if request.full_url.endswith("/keys/current"):
                    return Response(dict(userID=uid, username="Visitor", access=dict(user=access)))
                return original(request, **kwargs)

            with patch.object(self.provider, "open", mismatch):
                path = self.begin("a") + "&oauth_verifier=ok"
                self.assertEqual(self.call(path, status=303), "/#zotero-error")
                self.assertFalse(self.call("connection", topic_id=TOPIC)["connected"])
        self.assertFalse(self.provider.writes)

    def test_rename_between_items_stops_creates_and_membership_updates(self):
        self.login()
        lib = self.provider.libraries["11"]
        collection = dict(key="BBBBBBBB", data=dict(name="Wait"))
        lib["collections"].append(collection)
        lib["items"].append(dict(key="CCCCCCCC", version=1, data=dict(
            itemType="journalArticle", extra="PMID: 102", collections=[])))
        ref = self.call("connection", topic_id=TOPIC)["collections"][0]["ref"]
        self.call("settings", topic_id=TOPIC, enabled=True, collection_ref=ref)
        fields, stale = self.prepare(), self.prepare()
        self.upstream(["101", "102", "103"])
        original = self.provider.open

        def rename(request, **kwargs):
            response = original(request, **kwargs)
            if request.method == "POST" and request.full_url.endswith("/items"):
                collection["data"]["name"] = "Archived"
                lib["version"] += 1
            return response

        self.provider.open = rename
        self.call(SEARCH, **fields)
        self.assertEqual(self.wait(fields), dict(state="partial", created=1, reused=0,
                                                 failed=2, retryable=0, review=0))
        self.assertEqual(len(self.provider.writes), 1)
        self.assertEqual(lib["items"][0]["data"]["collections"], [])
        self.assertFalse(self.call("preview", topic_id=TOPIC)["enabled"])
        self.call("retry", status=403, request_id=fields["request_id"])
        self.call(SEARCH, status=403, **stale)
        self.assertEqual(self.pubmed.call_count, 2)

    def test_rename_at_membership_write(self):
        for ids in (["101", "102"], ["101"]):
            with self.subTest(ids=ids):
                self.login()
                lib = self.provider.libraries["11"]
                target = dict(key="BBBBBBBB", data=dict(name="Wait"))
                item = dict(key="CCCCCCCC", version=1, data=dict(
                    itemType="journalArticle", extra="PMID: 101", collections=["DDDDDDDD"]))
                lib.update(collections=[target], items=[item], version=4)
                ref = self.call("connection", topic_id=TOPIC)["collections"][0]["ref"]
                self.call("settings", topic_id=TOPIC, enabled=True, collection_ref=ref)
                fields, stale = self.prepare(), self.prepare()
                self.upstream(ids)
                original = self.provider.open
                attempts = []

                def rename(request, **kwargs):
                    if request.method == "GET":
                        return original(request, **kwargs)
                    # After the last read, before the provider checks the write.
                    if not attempts:
                        target["data"]["name"] = "Archived"
                        lib["version"] += 1
                    response = original(request, **kwargs)
                    attempts.append((request.method, request.headers["If-unmodified-since-version"],
                                     response.status))
                    return response

                with patch.object(self.provider, "open", rename):
                    self.call(SEARCH, **fields)
                    result = self.wait(fields)
                    # Restore the name to distinguish persisted invalidation from
                    # a temporary preview mismatch, even on the very last item.
                    target["data"]["name"] = "Wait"
                    lib["version"] += 1
                    enabled = self.call("preview", topic_id=TOPIC)["enabled"]
                    self.assertEqual((item["data"]["collections"], item["version"], attempts, enabled, result),
                                     (["DDDDDDDD"], 1, [("POST", "4", 412)], False,
                                      dict(state="failed", failed=len(ids), created=0, reused=0,
                                           retryable=0, review=0)))
                    self.call("retry", status=403, request_id=fields["request_id"])
                    self.call(SEARCH, status=403, **stale)
                    self.assertEqual(len(attempts), 1)
                    self.assertEqual(self.pubmed.call_count, 2)
                    self.pubmed.reset_mock()

    def test_last_create_conflict(self):
        for failure, timeout in [(None, False), ("http", False), ("object", False),
                                 ("http", True), ("object", True)]:
            with self.subTest(failure=failure, timeout=timeout):
                self.login()
                lib = self.provider.libraries["11"]
                target = dict(key="BBBBBBBB", data=dict(name="Wait"))
                lib.update(collections=[target], items=[], version=4)
                ref = self.call("connection", topic_id=TOPIC)["collections"][0]["ref"]
                self.call("settings", topic_id=TOPIC, enabled=True, collection_ref=ref)
                fields, stale = self.prepare(), self.prepare()
                calls = self.pubmed.call_count
                self.upstream(["101"])
                original = self.provider.open
                attempts, checks = [], []

                def intercept(request, **kwargs):
                    if request.method != "GET":
                        attempts.append(request)
                        # Rename after the final snapshot, at the create boundary.
                        if failure and len(attempts) == 1:
                            target["data"]["name"] = "Archived"
                            lib["version"] += 1
                            if failure == "http":
                                return Response({}, 412)
                            return Response({"failed": {"0": {"code": 412}}})
                    elif failure and attempts and "/collections?" in request.full_url and not checks:
                        checks.append(target["data"]["name"])
                        if timeout:
                            raise TimeoutError
                    return original(request, **kwargs)

                with patch.object(self.provider, "open", intercept):
                    response = self.call(SEARCH, **fields)
                    result = self.wait(fields)
                    self.assertEqual(len(attempts), 1)
                    request = attempts[0]
                    self.assertEqual((request.method, urlsplit(request.full_url).path,
                                      request.headers["If-unmodified-since-version"]),
                                     ("POST", "/users/11/items", "4"))
                    change, = json.loads(request.data)
                    self.assertNotIn("key", change)
                    self.assertEqual(change["extra"], "PMID: 101")
                    self.assertEqual(change["collections"], ["BBBBBBBB"])
                    if not failure:
                        self.assertEqual(result["created"], 1)
                        self.assertEqual([row["data"] for row in lib["items"]], [change])
                        self.assertTrue(self.call("preview", topic_id=TOPIC)["enabled"])
                        continue

                    self.assertEqual(checks, ["Archived"])
                    target["data"]["name"] = "Wait"
                    lib["version"] += 1
                    # Reopen the same store to rule out a transient UI-only disable.
                    self.stop()
                    self.start()
                    self.assertFalse(self.call("preview", topic_id=TOPIC)["enabled"])
                    rid = fields["request_id"]
                    self.call("retry", status=403, request_id=rid)
                    self.call(SEARCH, status=403, **stale)
                    recovered = self.call("status", request_id=rid, recover=True)
                    self.assertEqual(recovered["status"], 200)
                    self.assertEqual(recovered["response"], {k: v for k, v in response.items() if k != "sync"})
                    self.assertEqual(recovered["sync"], result)
                    self.assertEqual(result, dict(state="failed", failed=1, created=0, reused=0,
                                                  retryable=0, review=0))
                    self.assertEqual(lib["items"], [])
                    self.assertEqual(len(attempts), 1)
                    self.assertEqual(self.pubmed.call_count - calls, 2)

    def test_last_membership_conflict_then_target_timeout(self):
        for per_object in (False, True):
            with self.subTest(per_object=per_object):
                self.login()
                lib = self.provider.libraries["11"]
                target = dict(key="BBBBBBBB", data=dict(name="Wait"))
                item = dict(key="CCCCCCCC", version=1, data=dict(
                    itemType="journalArticle", extra="PMID: 101", collections=["DDDDDDDD"]))
                lib.update(collections=[target], items=[item], version=4)
                ref = self.call("connection", topic_id=TOPIC)["collections"][0]["ref"]
                self.call("settings", topic_id=TOPIC, enabled=True, collection_ref=ref)
                fields, stale = self.prepare(), self.prepare()
                self.upstream(["101"])
                original = self.provider.open
                events = []

                def conflict(request, **kwargs):
                    if request.method != "GET":
                        if not events:
                            target["data"]["name"] = "Archived"
                            lib["version"] += 1
                            events.append("conflict")
                            if per_object:
                                return Response({"failed": {"0": {"code": 412}}})
                            return Response({}, 412)
                        events.append("extra write")
                    elif events == ["conflict"] and "/collections?" in request.full_url:
                        events.append("timeout")
                        raise TimeoutError
                    return original(request, **kwargs)

                with patch.object(self.provider, "open", conflict):
                    response = self.call(SEARCH, **fields)
                    result = self.wait(fields)
                    self.assertEqual(events, ["conflict", "timeout"])
                    target["data"]["name"] = "Wait"
                    lib["version"] += 1
                    rid = fields["request_id"]
                    recovered = self.call("status", request_id=rid, recover=True)
                    self.assertEqual(recovered["status"], 200)
                    self.assertEqual(recovered["response"], {k: v for k, v in response.items() if k != "sync"})
                    self.assertEqual(recovered["sync"], result)
                    self.assertEqual(result, dict(state="failed", failed=1, created=0, reused=0,
                                                  retryable=0, review=0))
                    self.assertFalse(self.call("preview", topic_id=TOPIC)["enabled"])
                    self.call("retry", status=403, request_id=rid)
                    self.call(SEARCH, status=403, **stale)
                    self.assertEqual(events, ["conflict", "timeout"])
                    self.assertEqual(item["data"]["collections"], ["DDDDDDDD"])
                    self.assertEqual(item["version"], 1)
                    self.assertEqual(self.pubmed.call_count, 2)
                    self.pubmed.reset_mock()

    def test_no_writes_and_dates(self):
        self.login()
        for start, end in [("2024-12-16", "2026-12-16"), ("2022-02-28", "2024-02-29"), ("", "")]:
            fields = dict(self.prepare(), start=start, end=end)
            self.upstream([])
            self.assertEqual(self.call(SEARCH, **fields)["sync"]["state"], "skipped")
            params = parse_qs(self.pubmed.call_args.args[0].data.decode())
            if start:
                self.assertEqual((params["datetype"], params["mindate"], params["maxdate"]),
                                 (["crdt"], [start.replace("-", "/")], [end.replace("-", "/")]))
            else:
                self.assertNotIn("datetype", params)
        self.call(SEARCH, status=400, **dict(self.prepare(), start="2022-02-29"))
        self.pubmed.side_effect = [TimeoutError()]
        self.call(SEARCH, status=504, **self.prepare())
        self.assertFalse(self.provider.writes)

    def test_lost_worker_recovery(self):
        self.login()
        fields = self.prepare()
        self.upstream(["1"])
        with patch.object(self.service.workers, "submit"):
            self.assertEqual(self.call(SEARCH, **fields)["sync"]["state"], "pending")
        self.stop()
        self.start()
        self.assertEqual(self.wait(fields)["retryable"], 1)
        self.assertFalse(self.provider.writes)
        self.call("retry", request_id=fields["request_id"])
        self.assertEqual(self.wait(fields)["created"], 1)
        self.assertEqual(self.pubmed.call_count, 2)

    def test_disable_during_lookup_and_revocation_before_write(self):
        self.login()
        self.upstream(["1"])
        fields = self.prepare()
        original = self.provider.open
        entered, release = threading.Event(), threading.Event()

        def hold(request, **kwargs):
            if "/collections?" in request.full_url:
                entered.set()
                release.wait(4)
            return original(request, **kwargs)

        self.provider.open = hold
        try:
            self.assertEqual(self.call(SEARCH, **fields)["fetched_count"], 1)
            self.assertTrue(entered.wait(3))
            self.call("settings", topic_id=TOPIC, enabled=False)
        finally:
            release.set()
        self.assertEqual(self.wait(fields)["retryable"], 0)
        self.call("retry", status=403, request_id=fields["request_id"])
        self.call("settings", topic_id=TOPIC, enabled=True)
        fields = self.prepare()
        self.provider.revoked.add("11")
        self.upstream(["2"])
        result = self.call(SEARCH, **fields)
        self.assertEqual(result["items"][0]["pmid"], "2")
        self.service.workers.shutdown()
        self.assertFalse(self.call("connection", topic_id=TOPIC)["connected"])
        self.assertFalse(self.provider.writes)

    def test_expired_preview_cross_callback_and_ambiguous_doi(self):
        token = self.begin("a") + "&oauth_verifier=x"
        self.begin("b")
        self.assertEqual(self.call(token, "b", 303), "/#zotero-error")
        self.now += 601
        self.assertEqual(self.call(token, "a", 303), "/#zotero-error")
        self.login()
        fields = self.prepare()
        self.now += 601
        self.call(SEARCH, status=403, **fields)
        self.pubmed.assert_not_called()
        fields = self.prepare()
        rows = {p: dict(uid=p, title=p, articleids=[dict(idtype="doi", value=doi)])
                for p, doi in [("1", "10.0000/ABC"), ("2", "https://doi.org/10.0000/abc")]}
        self.pubmed.side_effect = [page(list(rows)), summaries(list(rows), **rows)]
        self.assertEqual(self.call(SEARCH, **fields)["sync"]["review"], 2)
        self.assertFalse(self.provider.writes)
