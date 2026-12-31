"""Local request boundaries and disposable database lifecycle."""
import unittest
from http.client import HTTPConnection
from urllib.parse import urlencode

from inbox.evidence.issue139_trial import trial
from inbox.test_zotero import run_server


class TrialTest(unittest.TestCase):
    def test_reset(self):
        with trial() as server:
            old = server.store.path
            shared = server.store.work_id("900000003")
            server.store.decide(shared, "skipped")
            self.assertTrue(old.exists())
        self.assertFalse(old.parent.exists())
        with trial() as server:
            self.assertNotEqual(old, server.store.path)
            with server.store.connection() as db:
                self.assertEqual(dict(db.execute("SELECT topic_id,decision FROM topic_work WHERE work_id=?",
                                                 (server.store.work_id("900000003"),))),
                                 {1: "included", 2: "skipped"})

    def test_routes(self):
        server = self.enterContext(trial())
        self.addCleanup(run_server(server))
        self.assertEqual(server.server_address[0], "127.0.0.1")
        self.assertTrue(server.worker.offline)
        self.assertIsNone(server.zotero)

        def request(path, headers=None, body=None):
            conn = HTTPConnection(server.authority, timeout=3)
            try:
                conn.request("GET" if body is None else "POST", path, body, headers or {})
                response = conn.getresponse()
                return response.status, response.read()
            finally:
                conn.close()

        for path in ("/today", "/"):
            self.assertIn("离线评测".encode(), request(path)[1])
            self.assertEqual(request(path, {"Host": "invalid.example"})[0], 403)
        for path in ("/monitoring", "/catalog", "/recommendations"):
            self.assertEqual(request(path)[0], 404)
        headers = {"Content-Type": "application/x-www-form-urlencoded", "Origin": "http://" + server.authority}
        body = urlencode(dict(csrf=server.token, topic=1, action=1))
        for path in ("/topic", "/demo", "/backfill", "/zotero-sync", "/note", "/seed"):
            self.assertEqual(request(path, headers, body)[0], 403)
        for override in ({"Origin": "null"}, {"Origin": "https://invalid.example"},
                         {"Sec-Fetch-Site": "cross-site"}, {"Host": "invalid.example"}):
            self.assertEqual(request("/undo", headers | override, body)[0], 403)
        self.assertEqual(request("/undo", headers, "topic=1&action=1")[0], 403)
