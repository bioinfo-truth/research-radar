"""Synthetic A/B fixture shared with the browser checks."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener

from .__main__ import InboxServer
from .citation_graph import snapshot
from .demo import DEMO
from .store import Store
from .test_citations import FakeCitations, record
from .worker import collect_citations

S = "91001000"
R, C, D, B = "91001001", "91001002", "91001003", "91001004"
TITLES = {R: "Reference amber", C: "Citing cobalt", D: "Later jade", B: "Exclusive violet"}


def fixture(path):
    store = Store(path)
    for topic in (1, 2):
        target = store.for_topic(topic)
        target.save(dict(DEMO, name=f"Fixture {topic}"))
        target.add_seed(dict(title="Seed S", pmid=S, direction="Synthetic", reason="Graph test"))
        for day in ([1, 2, 3] if topic == 1 else [4]):
            client = FakeCitations()
            for source, direction, ids in [
                ("openalex", "backward", [R] if topic == 1 else []),
                ("openalex", "forward", [C]),
                ("europepmc", "forward", [C, B] if topic == 2 else [C, D] if day == 3 else [C]),
            ]:
                records = [record(source, f"fixture:{i}", pmid=i, title=TITLES[i],
                                  date="2025-03-01" if i == D else "2020-02-01") for i in ids]
                client.add(S, source, direction, [dict(records=records, total=len(ids))])
            run = target.enqueue_citation()
            collect_citations(target, client, target.claim_citation(topic_id=topic))
            with target.connection(write=True) as db:
                db.execute("UPDATE citation_task SET finished_at=? WHERE run_id=?", (stamp(day), run))
    return store


def stamp(day):
    return f"2026-05-0{day} 12:00:00"


class GraphTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = fixture(Path(directory.name) / "graph.db")
        self.seed = self.store.seeds()[0]
        self.c = self.store.work_id(C)

    def graph(self, direction="all", year="all", at="latest"):
        with self.store.connection() as db:
            return snapshot(db, 1, self.seed, direction, year, at)

    def test_replay(self):
        for _ in range(2):
            edges, years, _, rows = self.graph(at=stamp(1))
            self.assertEqual(len(edges), 2)
            self.assertEqual(years, ["2020"])
            self.assertEqual(len(rows), 1)
            self.assertEqual({e["paper"]["title"]: len(e["paths"]) for e in edges},
                             {"Reference amber": 1, "Citing cobalt": 2})
        edges, _, _, rows = self.graph()
        self.assertEqual(len(edges), 3)
        self.assertEqual(rows[-1].growth, 1)
        self.assertEqual(rows[-1].terms["jade"], 1)
        self.assertFalse(rows[1].terms)
        self.assertEqual(len(self.graph("backward", "2025")[0]), 0)
        self.assertEqual(len(self.graph("forward", "2025")[0]), 1)

    def test_pending_and_conflicts(self):
        with self.store.connection(write=True) as db:
            db.execute("UPDATE citation_path SET confirmed=0 WHERE work_id=?", (self.c,))
            db.execute("UPDATE work SET identity='review' WHERE title='Later jade'")
        edges, _, gaps, _ = self.graph()
        self.assertEqual([e["paper"]["title"] for e in edges], ["Reference amber"])
        self.assertIn("部分路径不可核实", gaps)

    def test_finalizing_run_cannot_confirm_zero(self):
        client = FakeCitations()
        source = "europepmc"
        records = [record(source, f"fixture:{C}", pmid=C),
                   record(source, "pending-a", pmid="91001005", doi="10.1000/test"),
                   record(source, "pending-b", pmid="91001006", doi="10.1000/test")]
        client.add(S, source, "forward", [dict(records=records, total=len(records))])
        run = self.store.enqueue_citation()
        with patch.object(self.store, "finish_citation"):
            collect_citations(self.store, client, self.store.claim_citation(topic_id=1))
        # Even the fully visible backward tasks still await run finalization.
        self.assertIsNone(self.graph("backward")[3][-1].growth)
        for finished in (False, True):
            if finished:
                self.store.finish_citation(run)
            edges, _, gaps, rows = self.graph("forward")
            self.assertEqual({e["paper"]["title"] for e in edges}, {TITLES[C], TITLES[D]})
            self.assertIn("部分路径不可核实", gaps)
            self.assertEqual(rows[-1].run, run)
            self.assertIsNone(rows[-1].growth)
        self.assertEqual(self.graph("backward")[3][-1].growth, 0)

    def serve(self, scope):
        target = Store(self.store.path, read_only=True) if scope else self.store
        server = InboxServer(0, target, None, read_only_topic=scope)
        thread = Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        root = f"http://127.0.0.1:{server.server_port}"
        opener = build_opener(ProxyHandler({}))

        def get(path):
            with opener.open(root + path) as response:
                return response.read().decode()
        return get

    def denied(self, get, url):
        with self.assertRaises(HTTPError) as caught:
            get(url)
        self.assertEqual(caught.exception.code, 404)
        caught.exception.close()

    def test_reader_and_revocation(self):
        get = self.serve(1)
        self.assertIn("/graph?topic=1", get("/"))
        url = f'/graph?topic=1&seed=1&edge=forward-{self.c}'
        html = get(url)
        for expected in ("新增 0 条", "新增 1 条", "首次入题", "OpenAlex", "Europe PMC", "6 条出处"):
            self.assertIn(expected, html)
        for private in ("violet", "Fixture 2", "运行 #4", "切换至"):
            self.assertNotIn(private, html)
        for path in ("/graph?topic=2&seed=2", "/graph?seed=2", url + "&topic=2", url + "&year=2025",
                     url + "&direction=backward", url + "&edge=forward-1"):
            self.denied(get, path)
        old = get(url + "&" + urlencode(dict(at=stamp(1))))
        for future in ("jade", "运行 #3", "2025-03", "新增 0 条"):
            self.assertNotIn(future, old)
        with self.store.connection(write=True) as db:
            db.execute("DELETE FROM topic_work WHERE topic_id=1 AND work_id=?", (self.c,))
        self.denied(get, url)
        self.assertNotIn("cobalt", get("/graph?seed=1"))

    def test_owner_switch(self):
        get = self.serve(None)
        self.assertIn("切换至课题 #2", get("/graph?topic=1&seed=1"))
        html = get("/graph?topic=2&seed=2")
        self.assertIn("violet", html)
        self.assertNotIn("jade", html)
        self.denied(get, "/graph?topic=2&seed=1")

    def test_incomplete_run_does_not_erase_prior_zero(self):
        with self.store.connection(write=True) as db:
            db.execute("UPDATE citation_task SET state='truncated' WHERE run_id=3 AND source='openalex'")
        _, _, gaps, rows = self.graph("forward", "2020")
        self.assertIn("部分覆盖", gaps)
        self.assertEqual([r.growth for r in rows], [None, 0, None])

    def test_same_paper_on_both_sides_and_no_writes(self):
        with self.store.connection(write=True) as db:
            db.execute("UPDATE citation_path SET work_id=? WHERE direction='backward'", (self.c,))
            db.execute("UPDATE work SET title='<script>injection</script>' WHERE id=?", (self.c,))
        get = self.serve(None)
        with self.store.connection() as db:
            before = list(db.iterdump())
        html = get("/graph?topic=1&seed=1")
        self.assertIn("3 个节点 · 3 条有向边", html)
        self.assertIn("↔", html)
        self.assertNotIn("<script>injection", html)
        self.assertEqual(self.graph()[3][0].terms["injection"], 1)
        with self.store.connection() as db:
            self.assertEqual(before, list(db.iterdump()))

    def test_unknown_year_and_undated_paths(self):
        with self.store.connection(write=True) as db:
            db.execute("UPDATE work SET date='' WHERE title='Later jade'")
            db.execute("UPDATE citation_task SET finished_at=NULL WHERE run_id=3")
        self.assertEqual(len(self.graph(year="unknown")[0]), 1)
        self.assertFalse(self.graph(year="unknown", at=stamp(2))[0])
        self.assertIn("部分发表年未知", self.graph()[2])
        self.denied(self.serve(1), "/graph?seed=1&at=invalid")

    def test_gaps(self):
        with self.store.connection(write=True) as db:
            db.execute("UPDATE citation_task SET finished_at=NULL WHERE run_id=1")
            db.execute("UPDATE citation_task SET state='truncated' WHERE run_id=2")
            db.execute("UPDATE citation_task SET state='failed' WHERE run_id=3 AND direction='backward'")
        html = self.serve(1)("/graph?seed=1")
        for gap in ("时间未知", "截断", "失败", "部分覆盖", "新增未知"):
            self.assertIn(gap, html)
        self.assertNotIn("新增 0 条", html)


class GrowthTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / "growth.db")
        self.store.save(DEMO)
        self.store.add_seed(dict(title="Seed S", pmid=S, direction="Synthetic", reason="Growth test"))
        self.client = FakeCitations()

    def observe(self, records, *, degraded=False):
        self.client.add(S, "europepmc", "forward",
                        [dict(records=records, total=len(records), degraded=degraded)])
        self.store.enqueue_citation()
        collect_citations(self.store, self.client, self.store.claim_citation(topic_id=1))

    def forward(self):
        seed = self.store.seeds()[0]
        with self.store.connection() as db:
            return snapshot(db, 1, seed, "forward", "all", "latest")

    def test_late_merge_keeps_verified_zero(self):
        doi = "10.1000/test"
        pair = [record("europepmc", "x", pmid=C), record("europepmc", "y", doi=doi)]
        self.observe(pair)
        self.observe(pair)
        self.assertEqual(len(self.forward()[0]), 2)
        bridge = record("openalex", "z", pmid=C, doi=doi)
        self.client.add(S, "openalex", "forward", [dict(records=[bridge], total=1)])
        self.observe(pair)
        edges, _, gaps, rows = self.forward()
        self.assertEqual(len(edges), 1)
        self.assertEqual(len(edges[0]["paths"]), 4)
        self.assertNotIn("部分路径不可核实", gaps)
        self.assertEqual([row.growth for row in rows], [None, 0, 0])

    def test_known_repeat_after_incomplete_first_observation(self):
        hits = [record("europepmc", "x", pmid=C)]
        self.observe(hits, degraded=True)
        self.observe([])
        self.observe(hits)
        edges, _, gaps, rows = self.forward()
        self.assertEqual(edges[0]["relation"]["kind"], "unknown")
        self.assertIn("部分覆盖", gaps)
        self.assertEqual([row.growth for row in rows], [None, None, 0])
