"""Exercise the application boundary without contacting PubMed."""
import io
import threading
import unittest
from contextlib import redirect_stderr
from http.client import HTTPConnection
from unittest.mock import patch

from .guest_server import GuestServer
from .test_guest_pubmed import body, page


class GuestServerTest(unittest.TestCase):
    def setUp(self):
        server = GuestServer()
        self.server = server
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.host = server.host
        fake = patch("inbox.guest_pubmed.build_opener")
        self.open = fake.start().return_value.open
        self.addCleanup(fake.stop)

    def request(self, path="/api/pubmed/search", method="POST", data=None, **headers):
        conn = HTTPConnection(self.host, timeout=3)
        try:
            if method == "POST":
                headers.setdefault("Origin", "http://" + self.host)
                headers.setdefault("Content-Type", "application/json")
                if data is None:
                    data = body()
            conn.request(method, path, data, headers)
            with conn.getresponse() as response:
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                self.assertIsNone(response.getheader("Set-Cookie"))
                return response.status, response.read()
        finally:
            conn.close()

    def test_assets(self):
        for path in ("/", "/index.html", "/guest.js", "/theme.js", "/style.css"):
            code, data = self.request(path, "GET")
            self.assertEqual(code, 200)
            self.assertTrue(data)
            self.assertNotIn(b"900111001", data)
        for path in ("/../README.md", "/guest.py", "/api/pubmed/search", "/index.html?q=test"):
            self.assertEqual(self.request(path, "GET")[0], 404)
        self.open.assert_not_called()

    def test_default_server_has_no_zotero_routes(self):
        self.assertNotIn(b'data-zotero="1"', self.request("/", "GET")[1])
        for path in ("/api/zotero/connect", "/api/zotero/preview", "/api/pubmed/search-sync"):
            self.assertEqual(self.request(path)[0], 404)
        self.open.assert_not_called()

    def test_reject_before_transport(self):
        for headers in ({"Host": "other.invalid"}, {"Origin": "null"},
                        {"Origin": "https://other.invalid"}, {"Content-Type": "text/plain"},
                        {"Content-Encoding": "gzip"}, {"Content-Length": "4097"}):
            self.assertIn(self.request(**headers)[0], (400, 403))
        self.assertEqual(self.request(data=body(token="synthetic"))[0], 400)
        self.open.assert_not_called()

    def test_no_echo_or_log(self):
        self.open.return_value = page([])
        with redirect_stderr(io.StringIO()) as log:
            code, raw = self.request(data=body("test-marker"))
            self.assertEqual(code, 200)
            self.assertNotIn(b"test-marker", raw)
            code, raw = self.request("/api/pubmed/search?query=test-marker")
            self.assertEqual(code, 404)
            self.assertNotIn(b"test-marker", raw)
        self.assertEqual(log.getvalue(), "")
        self.open.assert_called_once()

    def test_suggest_is_separate_and_same_origin(self):
        path = "/api/pubmed/suggest"
        data = b'{"topic":"synthetic"}'
        self.assertEqual(self.request(path, "GET")[0], 404)
        self.assertEqual(self.request(path, data=data), (503, b"{}"))
        with patch("inbox.guest_agent._infer") as infer:
            for headers, expected in [({"Origin": "null"}, 403), ({"Host": "other"}, 403),
                                      ({"Content-Type": "text/plain"}, 400),
                                      ({"Content-Length": "4097"}, 400)]:
                self.assertEqual(self.request(path, data=data, **headers)[0], expected)
            self.assertEqual(self.request(path, data=body())[0], 400)
            infer.assert_not_called()
        self.open.assert_not_called()

    def test_suggest_only_current_topic(self):
        self.server.model_port = 12345
        with patch("inbox.guest_agent._infer") as infer, redirect_stderr(io.StringIO()) as log:
            infer.return_value = {"concepts": [
                dict(source="sleep", english="sleep", synonym="", role="core")]}
            code, raw = self.request("/api/pubmed/suggest", data=b'{"topic":" sleep "}')
            self.assertEqual(code, 200)
            self.assertIn(b'"ready"', raw)
            self.assertEqual(infer.call_args.args[:2], ("sleep", 12345))
            infer.side_effect = ValueError("private marker")
            self.assertEqual(self.request("/api/pubmed/suggest", data=b'{"topic":"marker"}'),
                             (502, b"{}"))
        self.assertEqual(log.getvalue(), "")
        self.open.assert_not_called()
