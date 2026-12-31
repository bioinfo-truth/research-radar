"""M14 rehearsal boundaries, including replay and legacy isolation."""
import unittest
from http.client import HTTPConnection
from unittest.mock import patch
from urllib.parse import urlencode

from inbox.evidence.issue139_trial import trial as reading
from inbox.evidence.issue145_trial import JOURNAL, restricted_snapshot, trial
from inbox.test_zotero import run_server


def request(server, path, body=None, **headers):
    conn = HTTPConnection(server.authority, timeout=3)
    try:
        conn.request("GET" if body is None else "POST", path, body, headers)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def dump(server):
    with server.store.connection() as db:
        return list(db.iterdump())


class SubscriptionTrialTest(unittest.TestCase):
    def start(self, factory=trial):
        server = self.enterContext(factory())
        self.addCleanup(run_server(server))
        self.headers = {"Origin": "http://" + server.authority,
                        "Content-Type": "application/x-www-form-urlencoded"}
        return server

    def test_scoped_links_and_reset(self):
        with patch("socket.socket.connect", side_effect=AssertionError("outbound connection")):
            with trial() as old:
                path = old.store.path
                old_receipt = next(iter(restricted_snapshot(old)[1]))
                old.store.set_tracking(1, 1, False)
        self.assertFalse(path.parent.exists())
        server = self.start()
        self.assertEqual(server.server_address[0], "127.0.0.1")
        self.assertNotEqual(server.token, old.token)
        before = dump(server)
        self.assertEqual(request(server, old_receipt)[0], 404)
        self.assertEqual(request(server, "/trial-history.js")[0], 200)
        self.assertEqual(request(server, "/trial-history.js", Host="invalid.example")[0], 403)
        model, details = restricted_snapshot(server)
        self.assertEqual(model["new_count"], 3)
        self.assertEqual([len(item["sources"]) for item in model["items"]], [1, 2, 1])
        first, seed, second = model["rows"]
        self.assertEqual((first["status"], first["new_count"], second["new_count"]), ("failed", 2, 2))
        self.assertTrue(seed["enabled"])
        self.assertEqual((seed["status"], seed["new_count"]), ("success", 0))
        for group in [model, *model["rows"]]:
            for item in group["items"]:
                for source in item["sources"]:
                    self.assertIn(source["url"], details)
        for url in ["/", "/subscriptions", "/settings/1", "/settings/2", *details]:
            code, body = request(server, url)
            self.assertEqual(code, 200)
            self.assertIn("离线合成试用".encode(), body)
            self.assertIn(b'<script defer src="/trial-history.js">', body)
            self.assertIn(b'<template id="trial-snapshot"><main ', body)
            self.assertIn(b'</main></template>', body)
            self.assertNotIn(b"/monitoring", body)
            self.assertNotIn(b"/?topic", body)
        self.assertEqual(before, dump(server))

    def test_reject_without_writes(self):
        server = self.start()
        before = dump(server)
        form = dict(csrf=server.token, version=1, query="fixture OR review")
        body = urlencode(form)
        for url in ("/monitoring", "/catalog", "/today", "/receipt/topic/2/1",
                    "/?topic=1", "/subscriptions?db=fixture", "/settings/3", "/assistant"):
            self.assertEqual(request(server, url)[0], 404, url)
        for url in ("/topic", "/seed", "/seed-tracking", "/backfill", "/zotero-sync",
                    "/query/3", "/query/1?db=x", "/decision", "/reset"):
            self.assertEqual(request(server, url, body, **self.headers)[0], 403, url)
        for override in ({"Host": "invalid.example"}, {"Origin": "null"},
                         {"Sec-Fetch-Site": "same-site"}, {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(request(server, "/", **override)[0], 403)
            self.assertEqual(request(server, "/query/1", body, **(self.headers | override))[0], 403)
        self.assertEqual(request(server, "/query/1", body)[0], 403)
        self.assertEqual(request(server, "/query/1", body, Origin=self.headers["Origin"])[0], 415)
        for extra in ("&version=1", "&csrf=x", "&db=x", "&token=x", "&bad=%ZZ", "&bad=%ff"):
            self.assertEqual(request(server, "/query/1", body + extra, **self.headers)[0], 400)
        for change, code in ((dict(csrf=""), 403), (dict(query="custom"), 400), (dict(version=2), 400)):
            self.assertEqual(request(server, "/query/1", urlencode(form | change), **self.headers)[0], code)
        self.assertEqual(before, dump(server))

    def test_replay(self):
        server = self.start()

        def submit(path, **fields):
            return request(server, path, urlencode(dict(fields, csrf=server.token)), **self.headers)[0]

        self.assertEqual(submit(JOURNAL, action="register", name="Fixture", issn="12345679",
                                expected_revision=0, start="2025-01-01"), 303)
        for path, fields in (
                (JOURNAL, dict(action="pause", source_id="journal-12345679", expected_revision=1)),
                ("/tracking/1", dict(version=1, seed=1, revision=0, enabled=0)),
                ("/query/1", dict(version=1, query="fixture OR review"))):
            self.assertEqual(submit(path, **fields), 303)
            before = dump(server)
            self.assertEqual(submit(path, **fields), 400)
            self.assertEqual(before, dump(server))

    def test_legacy_denies_subscriptions(self):
        server = self.start(reading)
        before = dump(server)
        self.assertEqual(request(server, "/subscriptions")[0], 404)
        for path in (JOURNAL, "/query/1", "/tracking/1", "/topic", "/seed-tracking"):
            self.assertEqual(request(server, path, urlencode(dict(csrf=server.token)), **self.headers)[0], 403)
        self.assertEqual(before, dump(server))
