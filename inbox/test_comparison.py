"""Synthetic current-scope evidence and interruption checks."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from html import unescape
from http.client import HTTPConnection
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from .__main__ import InboxServer
from .comparison import Comparisons, inspect_work, question
from .store import Store
from .test_analysis import A_PENDING, A_PRIVATE, B_PRIVATE, SHARED, search, seed_fixture
from .test_zotero import run_server


class ComparisonTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "synthetic.sqlite3"
        self.a, self.legacy = seed_fixture(self.path)
        self.b = self.a.for_topic(2)
        self.shared = self.a.work_id(SHARED)
        self.private = self.a.work_id(A_PRIVATE)
        self.b.decide(self.shared, "included")
        self.b.add_note(self.shared, "全文摘录｜B-only｜Light reduced yield.")
        self.a.add_note(self.shared, "普通笔记 Light reduced yield.")
        with self.a.connection(write=True) as db:
            db.execute("UPDATE work SET title='Light increases yield.',date='2024' WHERE id=?", (self.shared,))
            db.execute("UPDATE work SET title='Light increases yield?',date='2020' WHERE id=?", (self.private,))
        self.jobs = Comparisons()
        self.terms = question("Light", "yield")

    def test_verdict_answer_and_positions(self):
        result = self.jobs.run(self.a, None, self.terms)[2]
        self.assertEqual(result["verdict"], "证据不足")
        self.assertIn("无法", result["answer"])
        self.assertEqual(result["references"], {"提高": [self.shared]})
        self.assertEqual([item["year"] for item in result["timeline"]], [2020, 2024])
        self.assertIsNone(result["timeline"][0]["excerpts"][0]["direction"])
        self.a.add_note(self.private, "摘要摘录｜第2句｜Methods. Light increased yield.")
        result = self.jobs.run(self.a, None, self.terms)[2]
        self.assertEqual(result["verdict"], "一致")
        self.assertIn("指向提高", result["answer"])
        self.assertEqual(result["references"], {"提高": sorted([self.shared, self.private])})
        self.a.add_note(self.private, "全文摘录｜p.5｜Light did not increase yield.")
        result = self.jobs.run(self.a, None, self.terms)[2]
        self.assertEqual(result["verdict"], "分歧")
        self.assertIn("不同", result["answer"])
        self.assertEqual(result["references"]["不提高"], [self.private])
        self.assertNotIn("B-only", str(result))
        for item in result["timeline"]:
            for part in item["excerpts"]:
                self.assertEqual(part["text"][part["start"]:part["end"]], part["quote"])
        self.assertEqual(self.jobs.run(self.a, None, question("no", "data"))[2]["timeline"], [])

    def test_live_scope_and_links(self):
        self.a.add_note(self.private, "摘要摘录｜A-only<script>｜Light decreased yield.")
        self.a.add_note(self.legacy, "摘要摘录｜legacy｜Light decreased yield.")
        self.b.add_note(self.b.work_id(B_PRIVATE), "摘要摘录｜peer｜Light reduced yield.")
        servers = {}
        for topic in (1, 2):
            reader = Store(self.path, read_only=True).for_topic(topic)
            server = InboxServer(0, reader, None, read_only_topic=topic)
            self.addCleanup(run_server(server))
            servers[topic] = server

        def get(topic, url):
            with closing(HTTPConnection("127.0.0.1", servers[topic].server_port, timeout=5)) as client:
                client.request("GET", url)
                response = client.getresponse()
                return response.status, response.read().decode()

        path = "/analysis?topic=1&factor=Light&metric=yield"
        status, body = get(1, path)
        self.assertEqual(status, 200)
        self.assertIn("分歧", body)
        self.assertIn("A-only&lt;script&gt;", body)
        self.assertNotIn("B-only", body)
        self.assertNotIn("legacy", body)
        link = unescape(re.search(r'href="([^"]+)#proof-', body)[1])
        self.assertEqual(get(1, link), (status, body))
        missing = get(1, "/analysis?topic=99")
        self.assertEqual(missing[0], 404)
        self.assertEqual(get(2, link), missing)
        self.assertEqual(get(2, link.replace("topic=1", "topic=2")), missing)
        peer = get(2, path.replace("topic=1", "topic=2"))[1]
        self.assertIn("B-only", peer)
        self.assertIn("peer", peer)
        self.assertNotIn("A-only", peer)
        self.a.decide(self.private, "skipped")
        self.assertEqual(get(1, link), missing)
        self.assertNotIn("A-only", get(1, path)[1])

    def test_timeout_replay_and_concurrent_collection(self):
        expected = self.jobs.run(self.a, None, self.terms)
        started, resume = Event(), Event()

        def pause(*args):
            started.set()
            self.assertTrue(resume.wait(10))
            return inspect_work(*args)

        with ThreadPoolExecutor(1) as pool, patch("inbox.comparison.inspect_work", pause):
            future = pool.submit(self.jobs.run, self.a, None, self.terms, timeout=0)
            self.assertTrue(started.wait(5))
            try:
                search(self.a, [A_PENDING])
                self.a.decide(self.a.work_id(A_PENDING), "skipped")
            finally:
                resume.set()
            key, document, result = future.result()
        self.assertIsNone(result)
        self.assertIsNone(document)
        self.assertEqual(len(self.jobs.pending[key]), 1)
        with patch("inbox.comparison.inspect_work", wraps=inspect_work) as step:
            self.assertEqual(self.jobs.run(self.a, None, self.terms, key), expected)
            self.assertEqual(step.call_count, len(expected[1]["works"]) - 1)
        self.assertEqual(self.jobs.run(self.a, None, self.terms, key), expected)
        with self.a.connection() as db:
            decisions = dict(db.execute("SELECT work_id,decision FROM topic_work WHERE topic_id=1"))
            self.assertEqual(db.execute("SELECT state FROM run ORDER BY id DESC LIMIT 1").fetchone()[0], "complete")
        self.assertEqual(decisions[self.a.work_id(A_PENDING)], "skipped")
        self.assertEqual(decisions[self.shared], "included")
        self.jobs.run(self.a, None, self.terms, timeout=0)
        self.a.decide(self.shared, "skipped")
        with self.assertRaises(LookupError):
            self.jobs.run(self.a, None, self.terms, key)

    def test_title_only_and_revocation_during_analysis(self):
        with self.a.connection(write=True) as db:
            db.execute("UPDATE work SET title='光照提高产量。' WHERE id=?", (self.shared,))
            db.execute("UPDATE work SET title='光照降低产量。' WHERE id=?", (self.private,))
        terms = question("光照", "产量")
        result = self.jobs.run(self.a, None, terms)[2]
        self.assertEqual(result["verdict"], "分歧")
        self.assertEqual(result["references"], {"提高": [self.shared], "降低": [self.private]})
        for item in result["timeline"]:
            self.assertEqual(item["excerpts"][0]["level"], "题名原文")

        def revoke(*args):
            self.a.decide(self.shared, "pending")
            return inspect_work(*args)

        with patch("inbox.comparison.inspect_work", revoke), self.assertRaises(LookupError):
            self.jobs.run(self.a, None, terms)

    def test_wrapped_qualifiers_in_read_only_evidence(self):
        reader = Store(self.path, read_only=True).for_topic(1)
        server = InboxServer(0, reader, None, read_only_topic=1)
        self.addCleanup(run_server(server))
        with self.a.connection(write=True) as db:
            db.execute("UPDATE work SET title='Synthetic paper'")
        for factor, metric, prefix, space, claim in (
            ("光照", "产量", "目前没有证据表明", "", "光照提高产量。"),
            ("light", "yield", "There is no evidence that", " ", "light increases yield."),
        ):
            self.a.add_note(self.shared, "摘要摘录｜第1句｜" + claim)
            terms = question(factor, metric)
            path = "/analysis?" + urlencode(dict(topic=1, factor=factor, metric=metric))
            for separator in (space, "\n", "\r\n"):
                with self.subTest(factor=factor, separator=separator):
                    quote = prefix + separator + claim
                    text = "背景。" + quote + " End."
                    self.a.add_note(self.private, "全文摘录｜第5页｜" + text)
                    result = self.jobs.run(reader, None, terms)[2]
                    self.assertEqual(result["verdict"], "证据不足")
                    self.assertEqual(result["references"], {"提高": [self.shared]})
                    rows = {row["work_id"]: row["excerpts"] for row in result["timeline"]}
                    self.assertEqual(rows[self.shared][0]["direction"], "提高")
                    part = rows[self.private][-1]
                    self.assertIsNone(part["direction"])
                    self.assertEqual(part["quote"], quote)
                    self.assertEqual(text[part["start"]:part["end"]], quote)
                    with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as client:
                        client.request("GET", path)
                        response = client.getresponse()
                        self.assertEqual(response.status, 200)
                        body = response.read().decode()
                    self.assertIn("证据不足", body)
                    self.assertIn(f"<blockquote>{quote}</blockquote>", body)
                    self.assertEqual(re.findall(r'#proof-(\d+)"', body), [str(self.shared)])
