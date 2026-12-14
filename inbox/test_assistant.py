"""Synthetic UI-5 sessions on two topics, with historical reader reports."""
from contextlib import closing
from datetime import UTC, datetime
from html import unescape
from http.client import HTTPConnection
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from .__main__ import InboxServer
from .store import Store
from .test_today import fixture
from .test_zotero import run_server
from .weekly import generate, monday


ASK = "/assistant?topic=1&factor=Light&metric=yield"


def replay(body, view):
    return unescape(re.search(fr'href="([^"]+view={view})"', body)[1])


class AssistantTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a = fixture(Path(tmp.name) / "synthetic.db")
        self.b = self.a.for_topic(2)
        self.private, peer, self.shared = [self.a.work_id(str(900000000+i)) for i in (1, 2, 3)]
        self.a.decide(self.private, "included")
        self.b.decide(peer, "included")
        self.b.decide(self.shared, "included")
        self.b.add_note(self.shared, "摘要摘录｜B-only｜Light reduced yield.")
        with self.a.connection(write=True) as db:
            db.execute("UPDATE work SET title='Light increases yield.',date='2022' WHERE id=?", (self.shared,))
            db.execute("UPDATE work SET title='Light and yield?',date='' WHERE id=?", (self.private,))
        self.reader = InboxServer(0, Store(self.a.path, read_only=True), None, read_only_topic=1)
        self.addCleanup(run_server(self.reader))

    def get(self, path, server=None):
        with closing(HTTPConnection("127.0.0.1", (server or self.reader).server_port, timeout=5)) as client:
            client.request("GET", path)
            response = client.getresponse()
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            return response.status, response.read().decode()

    def test_current_inputs_and_replay(self):
        status, first = self.get(ASK)
        self.assertEqual(status, 200)
        self.assertIn("证据不足", first)
        self.assertIn("题名原文", first)
        self.assertNotIn("B-only", first)
        self.a.add_note(self.private, "摘要摘录｜A-only<script>｜Light raised yield.")
        self.assertEqual(self.get(replay(first, "trend"))[0], 404)
        self.assertIn("一致", self.get(ASK)[1])
        self.a.add_note(self.private, "全文摘录｜p.6｜Light decreased yield.")
        body = self.get(ASK)[1]
        self.assertIn("分歧", self.get(replay(body, "differences"))[1])
        self.assertIn("缺年 1 篇", self.get(replay(body, "trend"))[1])
        url = replay(body, self.private)
        self.assertNotIn("Light", url)
        proof = self.get(url)[1]
        for part in ("A-only&lt;script&gt;", "p.6", "人工转录", "Light decreased yield.", "第 1"):
            self.assertIn(part, proof)
        missing = self.get(ASK.replace("topic=1", "topic=2"))
        self.assertEqual(missing[0], 404)
        for bad in (url + "&view=trend", url + "&topic=2", url.replace("topic=1", "topic=2")):
            self.assertEqual(self.get(bad), missing)
        self.a.decide(self.private, "skipped")
        self.assertEqual(self.get(url), missing)
        self.assertNotIn("A-only", self.get(ASK)[1])

    def test_switch(self):
        server = InboxServer(0, self.a, None)
        self.addCleanup(run_server(server))
        url = replay(self.get(ASK, server)[1], self.shared)
        self.assertEqual(self.get(url.replace("topic=1", "topic=2"), server)[0], 404)
        self.assertEqual(self.get(url)[0], 404)
        peer = self.get(ASK.replace("topic=1", "topic=2"), server)[1]
        self.assertIn("B-only", self.get(replay(peer, self.shared), server)[1])
        self.assertNotIn("B-only", self.get(url, server)[1])

    def test_weekly_revocation(self):
        week = monday(datetime.now(UTC).date())
        generate(self.a, week)
        self.a.revise_triage(self.shared, 1, "priority", "synthetic")
        generate(self.a, week)
        query = f"&week={week}&revision=1"
        url = replay(self.get(ASK + query)[1], "compare")
        self.assertIn("周报", self.get(url)[1])
        with self.a.connection(write=True) as db:
            db.execute("UPDATE citation_path SET confirmed=0 WHERE work_id=?", (self.shared,))
        for path in (url, ASK + query, "/weekly?topic=1" + query):
            self.assertEqual(self.get(path), (404, "当前不可用。"))

    def test_resume(self):
        jobs = self.reader.comparisons
        with patch.object(jobs, "run", side_effect=lambda *args: type(jobs).run(jobs, *args, timeout=0)):
            url = replay(self.get(ASK)[1], "resume")
        self.assertIn("证据不足", self.get(url)[1])
        self.a.decide(self.private, "skipped")
        self.assertEqual(self.get(url)[0], 404)
