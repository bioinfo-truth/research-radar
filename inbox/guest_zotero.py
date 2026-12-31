"""Opt-in guest OAuth and bounded, encrypted batch recovery for one GuestServer.

Provide a dedicated private SQLite path, a stable Fernet key from a secret
manager, OAuth(consumer, secret), and the exact HTTPS origin terminated by
a trusted proxy. Preserve Origin, cookies and callback query, rewrite Host to
the loopback server, disable request logging/caching and use a dedicated host.
No site library key. Disconnect erases local access; revoke also at Zotero.
"""
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from urllib.parse import parse_qsl

from . import guest_pubmed
from .guest_zotero_api import IdentityReview, OAuth, PersonalLibrary, TargetChanged, ZoteroError, normalize_doi

CALLBACK = "/api/zotero/callback"
SEARCH = "/api/pubmed/search-sync"
ROUTES = {SEARCH} | {"/api/zotero/" + name for name in (
    "connect", "disconnect", "connection", "settings", "preview", "status", "retry")}
TTL = 86400


class Denied(Exception):
    pass


def check(value):
    if not value:
        raise Denied


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def opaque():
    return secrets.token_urlsafe(32)


def receipt(batch, running):
    outcomes = batch["results"]
    counts = {k: outcomes.count(k) for k in ("created", "reused", "review", "failed")}
    if not running:
        counts["failed"] += outcomes.count("pending")
    if not outcomes:
        state = "skipped"
    elif running and "pending" in outcomes:
        state = "pending"
    elif counts["failed"] == len(outcomes):
        state = "failed"
    elif counts["failed"] or counts["review"]:
        state = "partial"
    else:
        state = "complete"
    return dict(state=state, retryable=counts["failed"], **counts)


class GuestZotero:
    def __init__(self, path, key, origin, oauth, *, library=PersonalLibrary, clock=time.time):
        from cryptography.fernet import Fernet

        if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?", origin):
            raise ValueError("Dedicated HTTPS origin required")
        self.origin, self.oauth, self.library, self.clock = origin, oauth, library, clock
        self.cipher = Fernet(key)
        self.salt = hmac.digest(key, b"guest-zotero-v1", "sha256")
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.execute("CREATE TABLE IF NOT EXISTS sessions (sid TEXT PRIMARY KEY, expires REAL, data BLOB)")
        self.running = set()
        self.workers = ThreadPoolExecutor(max_workers=4)
        self.confirmations = [threading.Lock() for _ in range(64)]
        self.writers = [threading.Lock() for _ in range(32)]
        self.purge()

    def purge(self):
        with self.lock, self.db:
            self.db.execute("DELETE FROM sessions WHERE expires<=?", (self.clock(),))

    def close(self):
        self.workers.shutdown()
        self.purge()
        self.db.close()

    def digest(self, *parts):
        return hmac.new(self.salt, encode(parts), hashlib.sha256).hexdigest()

    @contextmanager
    def session(self, sid, epoch=None):
        with self.lock, self.db:
            row = self.db.execute("SELECT data FROM sessions WHERE sid=? AND expires>?",
                                  (sid, self.clock())).fetchone()
            check(row)
            session = json.loads(self.cipher.decrypt(row[0]))
            check(session["sid"] == sid and session["expires"] > self.clock())
            if epoch:
                check(session.get("epoch") == epoch)
            before = encode(session)
            yield session
            after = encode(session)
            if before != after:
                self.db.execute("UPDATE sessions SET data=? WHERE sid=?",
                                (self.cipher.encrypt(after), sid))

    def forget(self, sid):
        with self.lock, self.db:
            self.db.execute("DELETE FROM sessions WHERE sid=?", (sid,))

    def connect(self, sid):
        self.forget(sid)
        url, token, secret = self.oauth.begin(self.origin + CALLBACK)
        cookie = opaque()
        sid = self.digest(cookie)
        self.purge()
        with self.lock, self.db:
            check(self.db.execute("SELECT count(*) FROM sessions").fetchone()[0] < 1024)
            expires = self.clock() + 600
            data = dict(sid=sid, expires=expires, token=token, secret=secret)
            self.db.execute("INSERT INTO sessions VALUES (?,?,?)",
                            (sid, expires, self.cipher.encrypt(encode(data))))
        return dict(authorize_url=url), cookie

    def callback(self, cookie, query):
        sid = self.digest(cookie)
        params = guest_pubmed._unique(parse_qsl(query, strict_parsing=True, max_num_fields=4))
        with self.session(sid) as session:
            check("token" in session and params.get("oauth_token") == session["token"])
            token, secret = session.pop("token"), session.pop("secret")
        check(params.get("oauth_verifier"))
        user, key = self.oauth.finish(token, secret, params["oauth_verifier"])
        self.library(user, key).verify()
        new_cookie = opaque()
        new_sid = self.digest(new_cookie)
        expires = self.clock() + TTL
        data = dict(sid=new_sid, expires=expires, epoch=opaque(), user=user, key=key,
                    topics={}, batches={}, previews={})
        with self.lock, self.db:
            check(self.db.execute("DELETE FROM sessions WHERE sid=? AND expires>?",
                                  (sid, self.clock())).rowcount)
            self.db.execute("INSERT INTO sessions VALUES (?,?,?)",
                            (new_sid, expires, self.cipher.encrypt(encode(data))))
        return new_cookie

    def verified(self, sid, epoch):
        with self.session(sid, epoch) as s:
            api = self.library(s["user"], s["key"])
        try:
            username = api.verify()
        except ZoteroError as error:
            if error.status in (401, 403):
                self.forget(sid)
                raise Denied from None
            raise
        return api, username

    def configure(self, action, sid, epoch, fields):
        topic = fields.get("topic_id", "unconfigured" if action == "connection" else "")
        check(isinstance(topic, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,96}", topic))
        allowed = {"topic_id"}
        if action == "settings":
            allowed.update(("enabled", "collection_ref", "alias"))
            check(type(fields.get("enabled")) is bool)
        check(fields.keys() <= allowed)
        if action == "settings" and not fields["enabled"]:
            with self.session(sid, epoch) as s:
                if topic in s["topics"]:
                    s["topics"][topic].update(enabled=False, revision=opaque())
            return dict(connected=True, enabled=False)
        try:
            api, username = self.verified(sid, epoch)
        except Denied:
            if action in ("connection", "preview"):
                return dict(connected=False, enabled=False, collection="", preview_id="")
            raise
        _, names = api.collections()
        refs = {self.digest(epoch, k, name): k for k, name in names.items()}
        with self.session(sid, epoch) as s:
            topics = s["topics"]
            target = topics.get(topic, {}) if "topic_id" in fields else {}
            if action == "settings":
                ref, alias = fields.get("collection_ref", ""), fields.get("alias", "") or "待筛"
                check(isinstance(ref, str) and isinstance(alias, str)
                      and re.fullmatch(r"[\w -]{1,32}", alias) and alias.strip())
                check(not ref or ref in refs)
                key = refs.get(ref)
                suffix = self.digest("collection", s["user"], topic)[:16]
                name = names[key] if key else alias.strip() + " · " + suffix
                check(not any(t != topic and v["name"] == name for t, v in topics.items()))
                check(topic in topics or len(topics) < 64)
                target = topics[topic] = dict(enabled=True, key=key, name=name, revision=opaque())
            key = target.get("key")
            enabled = bool(target.get("enabled") and (not key or names.get(key) == target["name"]))
            result = dict(connection_id=epoch, enabled=enabled, collection=target.get("name", ""))
            if action == "preview":
                previews = s["previews"]
                preview = ""
                if enabled:
                    if len(previews) >= 32:
                        del previews[min(previews, key=lambda p: previews[p]["expires"])]
                    preview = opaque()
                    previews[preview] = dict(topic=topic, revision=target["revision"],
                                             expires=self.clock() + 600)
                return dict(result, preview_id=preview)
            return dict(result, connected=True, account=username,
                        collections=[dict(ref=r, name=names[k]) for r, k in refs.items()],
                        collection_ref=next((r for r, k in refs.items() if k == key), ""))

    def post(self, path, cookie, body):
        self.purge()
        fields = json.loads(body.decode(), object_pairs_hook=guest_pubmed._unique)
        check(isinstance(fields, dict) and path in ROUTES)
        action = path.rsplit("/", 1)[1]
        sid = self.digest(cookie)
        if action == "connect":
            check(not fields)
            result, cookie = self.connect(sid)
            return 200, result, cookie
        try:
            with self.session(sid) as s:
                epoch = s.get("epoch")
                check(epoch)
        except Denied:
            if action in ("connection", "preview"):
                return 200, dict(connected=False, enabled=False, collection="", preview_id=""), None
            raise
        if action in ("settings", "disconnect"):
            check(fields.pop("connection_id", None) == epoch)
        if action == "disconnect":
            check(not fields)
            self.forget(sid)
            return 200, dict(connected=False, enabled=False), ""
        if action in ("settings", "connection", "preview"):
            return 200, self.configure(action, sid, epoch, fields), None
        rid = fields.get("request_id")
        check(isinstance(rid, str) and str(uuid.UUID(rid)) == rid)
        if path == SEARCH:
            # A simultaneous duplicate awaits the first response. A crash
            # before receiving PubMed data leaves a consumed confirmation.
            with self.confirmations[int(self.digest(sid, rid)[:4], 16) % len(self.confirmations)]:
                status, result = self.search(sid, epoch, rid, fields)
            return status, result, None
        recover = action == "status" and fields.get("recover") is True
        check(fields.keys() == ({"request_id", "recover"} if recover else {"request_id"}))
        with self.session(sid, epoch) as s:
            check(rid in s["batches"] and "response" in s["batches"][rid])
        self.verified(sid, epoch)
        with self.session(sid, epoch) as s:
            batch = s["batches"][rid]
            if action == "retry":
                self.current(s, batch)
                self.schedule(sid, epoch, rid, batch)
            sync = receipt(batch, (sid, rid) in self.running)
            if not self.writable(s, batch):
                sync["retryable"] = 0
            result = dict(sync=sync)
            if recover:
                result.update(response=batch["response"], status=batch["status"])
            return 200, result, None

    @staticmethod
    def writable(s, batch):
        target = s["topics"][batch["topic"]]
        return target["enabled"] and target["revision"] == batch["revision"]

    def current(self, s, batch):
        check(self.writable(s, batch))
        return s["topics"][batch["topic"]]

    def search(self, sid, epoch, rid, fields):
        check(fields.keys() == {"query", "start", "end", "request_id", "topic_id", "preview_id"})
        body = json.dumps({k: fields[k] for k in ("query", "start", "end")}, ensure_ascii=False).encode()
        guest_pubmed._parameters(body)
        fingerprint = self.digest(fields)
        with self.session(sid, epoch) as s:
            batches = s["batches"]
            duplicate = rid in batches
            if duplicate:
                batch = batches[rid]
                check(batch["fingerprint"] == fingerprint and "response" in batch)
                self.current(s, batch)
            else:
                preview = s["previews"].pop(fields["preview_id"], None)
                check(preview and preview["expires"] > self.clock() and preview["topic"] == fields["topic_id"])
                self.current(s, preview)
                check(len(batches) < 32)
                batches[rid] = dict(preview, fingerprint=fingerprint)
        if duplicate:
            # Verify outside the session lock, then recheck the binding and
            # revision in case the connection or settings changed during I/O.
            self.verified(sid, epoch)
            with self.session(sid, epoch) as s:
                batch = s["batches"][rid]
                self.current(s, batch)
                sync = receipt(batch, (sid, rid) in self.running)
                return batch["status"], dict(batch["response"], sync=sync)

        status, response = guest_pubmed.handle_search(body)
        count = len(response["items"]) if status == 200 else 0
        sync = receipt(dict(results=["failed"] * count), False)
        try:
            with self.session(sid, epoch) as s:
                batch = s["batches"][rid]
                # Two different returned PMIDs claiming the same DOI need review
                # before either is sent. PubMed already deduplicated by PMID.
                dois = [normalize_doi(row["doi"]) for row in response["items"][:count]]
                occurrences = Counter(dois)
                results = ["review" if d and occurrences[d] > 1 else "pending" for d in dois]
                batch.update(status=status, response=response, results=results)
                # A settings change invalidates writes, not the session's
                # response. Raising here would roll back the batch update.
                writable = self.writable(s, batch)
                if writable and "pending" in results:
                    self.schedule(sid, epoch, rid, batch)
                sync = receipt(batch, (sid, rid) in self.running)
                if not writable:
                    sync["retryable"] = 0
        except Exception:
            # Losing authorization or recovery storage cannot discard PubMed results.
            sync["retryable"] = 0
        return status, dict(response, sync=sync)

    def schedule(self, sid, epoch, rid, batch):
        if (sid, rid) in self.running or not {"failed", "pending"}.intersection(batch["results"]):
            return
        batch["results"] = ["pending" if x == "failed" else x for x in batch["results"]]
        self.running.add((sid, rid))
        try:
            self.workers.submit(self.run, sid, epoch, rid)
        except RuntimeError:
            self.running.discard((sid, rid))

    def run(self, sid, epoch, rid):
        def guard():
            with self.session(sid, epoch) as s:
                self.current(s, s["batches"][rid])

        try:
            with self.session(sid, epoch) as s:
                writer = self.writers[int(s["user"]) % len(self.writers)]
            with writer:
                api, _ = self.verified(sid, epoch)
                with self.session(sid, epoch) as s:
                    batch = s["batches"][rid]
                    target = self.current(s, batch)
                key = api.target(target["name"], target["key"], guard)
                with self.session(sid, epoch) as s:
                    self.current(s, s["batches"][rid])["key"] = key
                for index, paper in enumerate(batch["response"]["items"]):
                    if batch["results"][index] != "pending":
                        continue
                    guard()
                    try:
                        outcome = api.sync_one(paper, key, target["name"], guard)
                    except IdentityReview:
                        outcome = "review"
                    except (Denied, TargetChanged):
                        raise
                    except Exception:
                        # Never replay a write without a fresh library snapshot.
                        api.cached_top = None
                        outcome = "failed"
                    with self.session(sid, epoch) as s:
                        s["batches"][rid]["results"][index] = outcome
        except TargetChanged:
            # Invalidate outstanding previews and retries for this revision
            # only. The receipt counts unfinished rows as failed on exit.
            with self.session(sid, epoch) as s:
                self.current(s, s["batches"][rid]).update(enabled=False, revision=opaque())
        finally:
            # A process exit also clears this volatile claim. Unfinished rows
            # become retryable on status, never auto-written on restart/refresh.
            with self.lock:
                self.running.discard((sid, rid))
