"""Synthetic E-utilities transport tests. No external requests."""

import io
import json
import threading
import time
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs

from . import guest_pubmed as guest

A, B, C = "900111001", "900111002", "900111003"


def body(query="synthetic", start="", end="", **extra):
    return json.dumps(dict(query=query, start=start, end=end, **extra)).encode()


class Reply(io.BytesIO):
    status = 200

    def __init__(self, payload):
        super().__init__(payload if isinstance(payload, bytes) else json.dumps(payload).encode())
        self.headers = {}


def page(ids, count=None, **extra):
    return Reply(dict(esearchresult=dict(count=str(len(ids) if count is None else count),
                                         idlist=ids, retstart="0", **extra)))


def summaries(ids, **rows):
    result = {i: dict(uid=i, title={A: "甲", B: "乙", C: "丙"}.get(i, "Synthetic")) for i in ids}
    result.update(rows)
    return Reply(dict(result=dict(result, uids=ids)))


class GuestPubMedTest(unittest.TestCase):
    def setUp(self):
        fake = patch.object(guest, "build_opener")
        self.build = fake.start()
        self.addCleanup(fake.stop)
        self.open = self.build.return_value.open
        for key, value in (("INTERVAL", 0), ("_next_start", 0)):
            setting = patch.object(guest, key, value)
            setting.start()
            self.addCleanup(setting.stop)

    def test_two_rounds(self):
        self.open.side_effect = [
            page([A, B]), summaries([B, A], **{A: dict(
                uid=A, title="甲", source="Journal", pubdate="2025 Jan",
                authors=[dict(name="One"), dict(name="Two")],
                articleids=[dict(idtype="doi", value="10.0000/sample")])}),
            page([B, C]), summaries([B, C])]
        with patch.dict("os.environ", RR_EUTILS_CONTACT_EMAIL="synthetic@example.invalid"):
            status, first = guest.handle_search(body("  甲 & B  ", "2024-02-29", "2024-02-29"))
            self.assertEqual(status, 200)
            status, second = guest.handle_search(body())
        self.assertEqual(status, 200)
        for result in (first, second):
            self.assertEqual((result["source"], result["state"], result["hit_count"],
                              result["fetched_count"], result["limit"]), ("PubMed", "complete", 2, 2, 50))
        self.assertEqual(first["items"][0], dict(pmid=A, title="甲", authors="One, Two",
                                                 journal="Journal", year="2025", doi="10.0000/sample"))
        self.assertEqual(first["items"][1], second["items"][0])
        self.assertEqual(second["items"][1], dict(pmid=C, title="丙", authors="", journal="", year="", doi=""))
        self.assertEqual(self.open.call_count, 4)
        for index, call in enumerate(self.open.call_args_list):
            request = call.args[0]
            endpoint = "esummary.fcgi" if index % 2 else "esearch.fcgi"
            self.assertEqual(request.full_url, guest.BASE + endpoint)
            self.assertEqual(request.get_method(), "POST")
            self.assertLessEqual(call.kwargs["timeout"], guest.TIMEOUT)
            args = parse_qs(request.data.decode())
            shared = dict(db=["pubmed"], retmode=["json"], tool=["ResearchRadarInbox"])
            if index % 2:
                self.assertEqual(args, dict(shared, version=["2.0"], id=[",".join([A, B] if index == 1 else [B, C])]))
            else:
                shared.update(retmax=["50"], retstart=["0"], term=["synthetic"])
                if index == 0:
                    shared.update(term=["甲 & B"], datetype=["crdt"], mindate=["2024/02/29"], maxdate=["2024/02/29"])
                self.assertEqual(args, shared)
        proxy, redirects = self.build.call_args.args
        self.assertEqual(proxy.proxies, {})
        self.assertIsNone(redirects.redirect_request())

    def test_inputs(self):
        for raw in [b"", b"{}", b"[]", b"\xff", body(query=None), body(query=[]), body(" "),
                    body("x" * 301), body("\ud800"), body("a\x00b"), body(url="x"),
                    body(start="2024-01-01"), body(end="2024-01-01"),
                    body("a", "2023-02-29", "2024-01-01"), body("a", "20240101", "2024-01-01"),
                    body("a", "2024-02-01", "2024-01-01"), body() + b" " * guest.MAX_BODY,
                    b'{"query":"a","query":"b","start":"","end":""}']:
            with self.subTest(raw=raw):
                status, result = guest.handle_search(raw)
                self.assertEqual((status, result["reason"]), (400, "invalid_input"))
        self.open.assert_not_called()

    def test_zero(self):
        self.open.return_value = page([], warninglist={"outputmessages": ["No items found."]})
        status, result = guest.handle_search(body("中" * 300))
        self.assertEqual((status, result["state"], result["hit_count"], result["items"]), (200, "complete", 0, []))
        self.open.assert_called_once()

    def test_first_page_only(self):
        ids = [str(900111001 + i) for i in range(50)]
        for count, state in [(50, "complete"), (50000, "truncated")]:
            self.open.side_effect = [page(ids, count), summaries(ids)]
            status, r = guest.handle_search(body())
            self.assertEqual((status, r["hit_count"], r["fetched_count"], r["state"]), (200, count, 50, state))
        self.assertEqual(self.open.call_count, 4)

    def test_partial(self):
        for search, summary in [
                (page([A, A]), summaries([A])), (page([A, "../"]), summaries([A])),
                (page([A], 2), summaries([A])), (page([A, B]), summaries([A, C])),
                (page([A, B]), summaries([A, B], **{B: dict(uid=C, title="丙")})),
                (page([A, B]), summaries([A, B], **{B: dict(uid=B, title=" ")}))]:
            self.open.side_effect = [search, summary]
            status, r = guest.handle_search(body())
            self.assertEqual((status, r["state"], r["hit_count"], r["fetched_count"]), (200, "partial", 2, 1))
            self.assertEqual(r["items"][0]["pmid"], A)

    def test_missing_and_invalid(self):
        for reply in [Reply({}), Reply(b""), Reply(b"{"), Reply(b" " * guest.MAX_RESPONSE + b"{}"),
                      page([], -1), page([A], 0), page([], errorlist={"fieldsnotfound": ["x"]}),
                      page([], warninglist={"outputmessages": ["No items found."], "unknown": []}),
                      page([], warninglist={"phrasesignored": ["x"]}), page([], ERROR="x"),
                      Reply({"esearchresult": {"count": "0"}})]:
            self.open.return_value = reply
            status, r = guest.handle_search(body())
            self.assertEqual((status, r["state"], r["hit_count"]), (502, "failed", None))
        for replies in [[page([], 2)], [page([A]), Reply({})], [page([A]), summaries([B])]]:
            self.open.side_effect = replies
            status, r = guest.handle_search(body())
            self.assertEqual((status, r["reason"], r["items"]), (502, "missing_response", []))
            self.assertGreater(r["hit_count"], 0)

    def test_response_bounds_and_lost_summary(self):
        raw = page([]).getvalue()
        short = Reply(raw)
        short.headers["Content-Length"] = str(len(raw) + 1)
        for reply in (short, Reply(raw.ljust(guest.MAX_RESPONSE + 1))):
            self.open.side_effect = [reply]
            status, result = guest.handle_search(body())
            self.assertEqual((status, result["hit_count"]), (502, None))
        self.open.side_effect = [page([A]), TimeoutError()]
        status, result = guest.handle_search(body())
        self.assertEqual((status, result["hit_count"], result["fetched_count"]), (504, 1, 0))

    def test_errors_are_safe_and_never_retried(self):
        for error, expected in [(TimeoutError(), 504), (URLError(TimeoutError()), 504),
                                (RuntimeError("private"), 502)] + [
                (HTTPError("private", code, "private", {}, None), status)
                for code, status in [(302, 502), (429, 429), (503, 502), (504, 504)]]:
            self.open.side_effect = error
            with redirect_stderr(io.StringIO()) as log:
                status, result = guest.handle_search(body("private"))
            self.assertEqual(status, expected)
            self.assertNotIn("private", json.dumps(result) + log.getvalue())
            self.open.assert_called_once()
            self.open.reset_mock()

    def test_summary_deadline_preserves_count_and_ignores_late_items(self):
        release = threading.Event()

        def respond(request, timeout):
            if request.full_url.endswith("esearch.fcgi"):
                return page([A, B])
            release.wait(2)
            return summaries([A, B])

        self.open.side_effect = respond
        try:
            with patch.object(guest, "TIMEOUT", 0.1):
                status, result = guest.handle_search(body())
            self.assertEqual((status, result["state"], result["reason"]), (504, "failed", "timeout"))
            self.assertEqual(guest.handle_search(body())[0], 429)
        finally:
            release.set()
            self.assertTrue(guest._slot.acquire(timeout=2))
            guest._slot.release()
        self.assertEqual((result["hit_count"], result["fetched_count"], result["items"]), (2, 0, []))

    def test_deadline_and_concurrent_rejection(self):
        release = threading.Event()

        def stalled(*args, **kwargs):
            release.wait(2)
            return page([A])
        self.open.side_effect = stalled
        try:
            with patch.object(guest, "TIMEOUT", 0.05):
                status, result = guest.handle_search(body())
                self.assertEqual(status, 504)
                self.assertIsNone(result["hit_count"])
            self.assertEqual(guest.handle_search(body())[0], 429)
        finally:
            release.set()
            self.assertTrue(guest._slot.acquire(timeout=2))
            guest._slot.release()
        self.open.assert_called_once()

    def test_global_spacing(self):
        starts = []

        def empty(*args, **kwargs):
            starts.append(time.monotonic())
            return page([])
        self.open.side_effect = empty
        with patch.object(guest, "INTERVAL", 0.04):
            for _ in range(2):
                self.assertEqual(guest.handle_search(body())[0], 200)
        self.assertGreaterEqual(starts[1] - starts[0], 0.035)
