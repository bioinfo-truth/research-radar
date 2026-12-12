import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from .__main__ import evaluate, trace


HERE = Path(__file__).parent


class EvaluationTest(unittest.TestCase):
    def setUp(self):
        self.freeze = json.loads((HERE / "freeze.json").read_bytes())
        self.runs = json.loads((HERE / "runs.json").read_bytes())
        self.old, self.new = self.freeze["versions"]

    def report(self, *topics):
        return evaluate(self.freeze, self.runs, set(topics))["topics"]

    def test_expected_paths(self):
        expected = {
            "A": {
                "shared": ("recommended", "recommended", None),
                "private-a": ("miss", "recommended", "search"),
                "split": ("merge_error", "recommended", "merge"),
                "thin": ("insufficient", "insufficient", None),
                "known": ("recommended", "recommended", "screen"),
            },
            "B": {
                "shared": ("recommended", "recommended", "screen"),
                "private-b": ("not_fetched", "recommended", "fetch"),
                "link": ("unlinked", "not_recommended", "topic"),
                "pending": ("not_recommended", "unknown", "screen"),
            },
        }
        for topic, data in self.report("A", "B").items():
            self.assertEqual(expected[topic], {
                p["id"]: (p[self.old]["status"], p[self.new]["status"], p["first_change"])
                for p in data["rows"]
            })

    def test_metrics(self):
        report = self.report("A", "B")
        for data in report.values():
            a, b = (data["metrics"][v] for v in (self.old, self.new))
            self.assertEqual(a["discovery"], dict(n=1, d=3, value=1/3))
            self.assertEqual(b["discovery"], dict(n=3, d=3, value=1))
            self.assertEqual(data["extra_reviews"], 2)
            self.assertEqual(b["pending"], 1)
        a, b = (report["B"]["metrics"][v] for v in (self.old, self.new))
        self.assertEqual(b["tiers"]["background"], dict(n=0, d=1, value=0, pending=0))
        self.assertEqual(b["unknown_tier"], 1)
        self.assertIsNone(a["reviews_per_include"]["value"])
        self.assertEqual(b["reviews_per_include"]["value"], 1.5)

    def test_scope_and_corrections(self):
        a = self.report("A")
        self.assertEqual(list(a), ["A"])
        shared = a["A"]["rows"][0][self.new]
        self.assertEqual((shared["tier"], shared["decision"]), ("priority", "include"))
        self.assertEqual(self.report("B")["B"]["rows"][0][self.new]["decision"], "exclude")
        self.runs[self.new]["B"]["papers"].clear()
        self.assertEqual(a, self.report("A"))
        with self.assertRaises(ValueError):
            self.report("C")

    def test_overlap(self):
        for group, items in self.freeze["excluded"].items():
            for item in ({"id":"shared", "raw":[]}, {"id":"x", "raw":["doi:https://doi.org/10.9999/MOCK"]}):
                items.append(item)
                with self.assertRaisesRegex(ValueError, group):
                    self.report("B")
                items.pop()

    def test_unknown_at_each_stage(self):
        sample = self.freeze["samples"][0]
        for field, stage in (("pmids", "search"), ("fetched", "fetch"), ("identifier", "merge"),
                             ("topic_work", "topic"), ("papers", "screen")):
            receipt = self.runs[self.old]["B"].copy()
            del receipt[field]
            row = trace(sample, receipt)
            self.assertEqual((row["status"], row["stage"]), ("unknown", stage))

    def test_false_merge(self):
        self.runs[self.new]["A"]["identifier"]["pmid:102"] = 1
        data = self.report("A")["A"]
        self.assertEqual(data["metrics"][self.new]["reviews_per_include"]["n"], 1)
        for pair in data["rows"][:2]:
            self.assertEqual(pair[self.new]["status"], "merge_error")
            self.assertNotIn("decision", pair[self.new])
            self.assertEqual(pair["first_change"], "merge" if pair["id"] == "shared" else "search")

    def test_interrupted_replay(self):
        original = copy.deepcopy(self.runs)
        expected = self.report("A", "B")
        partial = copy.deepcopy(self.runs)
        del partial[self.new]["A"]["fetched"]
        result = evaluate(self.freeze, partial, {"A"})["topics"]["A"]
        self.assertEqual(result["metrics"][self.new]["unknown_discovery"], 3)
        self.assertEqual(expected, self.report("A", "B"))
        self.assertEqual(original, self.runs)

    def test_digests(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("freeze.json", "runs.json", "hashes.json"):
                (Path(folder) / name).write_bytes((HERE / name).read_bytes())
            for name in ("freeze.json", "runs.json"):
                target = Path(folder) / name
                content = target.read_bytes()
                target.write_bytes(content + b" ")
                run = subprocess.run([sys.executable, "-m", "evaluation", "--topic", "A",
                                      "--directory", folder], capture_output=True)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn(b"digest mismatch", run.stderr)
                self.assertEqual(run.stdout, b"")
                target.write_bytes(content)

    def test_model_failure(self):
        report = self.report("A", "B")
        thin = report["A"]["rows"][3][self.new]
        self.assertEqual((thin["error"], thin["tier"]), ("model unavailable", "review"))
        pending = report["B"]["rows"][-1][self.new]
        self.assertEqual(pending["error"], "model timeout")
        self.assertNotIn("tier", pending)

    def test_cli(self):
        cmd = [sys.executable, "-m", "evaluation", "--topic", "B"]
        self.assertIn("不可计算", subprocess.check_output(cmd).decode())
        first = subprocess.check_output(cmd + ["--json"])
        self.assertEqual(json.loads(first)["topics"], self.report("B"))
        self.assertEqual(first, subprocess.check_output(cmd + ["--json"]))
