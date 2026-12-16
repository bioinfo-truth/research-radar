"""Synthetic responses for boundary checks. No live model or bibliography needed."""
import json
import threading
import unittest
from unittest.mock import patch

from . import guest_agent as agent


def row(source, english, synonym="", role="core"):
    return dict(source=source, english=english, synonym=synonym, role=role)


def draft(topic, *rows):
    return agent._draft(topic, {"concepts": list(rows)})


class PlanTests(unittest.TestCase):
    def test_terms_roles_and_alternatives(self):
        result = draft("FMT 与溃疡性结肠炎复发率，不限研究类型",
                       row("FMT", "FMT"), row("溃疡性结肠炎", "colitis"),
                       row("复发率", "recurring"), row("研究类型", "study design"))
        self.assertEqual(result["state"], "ready")
        self.assertEqual([c["role"] for c in result["concepts"]],
                         ["core", "core", "optional", "excluded"])
        wide, narrow = result["candidates"]
        for candidate in (wide, narrow):
            query = candidate["query"]
            self.assertIn("fecal microbiota transplantation", query)
            self.assertIn("faecal microbiota transplantation", query)
            self.assertIn("ulcerative colitis", query)
            self.assertNotIn("study design", query)
            self.assertEqual(query.count("("), query.count(")"))
            self.assertLessEqual(len(query), 300)
        self.assertNotIn("recurrence", wide["query"])
        self.assertIn("recurrence", narrow["query"])

    def test_novel_terms_and_synonyms(self):
        result = draft("甲与乙", row("甲", "alpha", "ALPHA"), row("乙", "beta", "second"),
                       row("丙", "third"))
        wide, narrow = result["candidates"]
        self.assertEqual(wide["query"].lower(),
                         '"alpha"[tiab] and ("beta"[tiab] or "second"[tiab])')
        self.assertIn("[ti]", narrow["query"])
        self.assertTrue(result["unresolved"])
        self.assertNotIn("丙", str(result))

    def test_translated_label_and_mixed_scope(self):
        result = draft("溃疡性结肠炎", row("ulcerative colitis", "colitis"))
        self.assertEqual(result["concepts"][0]["source"], "溃疡性结肠炎")
        self.assertIn("ulcerative colitis", result["candidates"][0]["query"])
        result = draft("甲，排除乙，关注丙", row("甲", "alpha"), row("丙", "gamma"))
        self.assertEqual(result["state"], "clarify")

    def test_negative_overrides_positive_model(self):
        for prefix in ("排除", "不包括", "去除", "without ", "excluding ", "non-"):
            result = draft("炎症性肠病与 quality of life，" + prefix + "儿童",
                           row("炎症性肠病", "IBD"), row("quality of life", "quality of life"),
                           row("儿童", "children"))
            self.assertEqual(result["state"], "ready")
            self.assertEqual(result["concepts"][-1]["role"], "excluded")
            self.assertNotIn("child", str(result["candidates"]))
        self.assertEqual(draft("sleep without sleep", row("sleep", "sleep"))["state"], "clarify")

    def test_affixes_inside_grounded_terms(self):
        for source, english in [("非小细胞肺癌", "non-small cell lung cancer"),
                                ("不孕症", "infertility"), ("睡眠不足", "insufficient sleep"),
                                ("无症状感染", "asymptomatic infection"),
                                ("non-invasive ventilation", "non-invasive ventilation")]:
            with self.subTest(source=source):
                result = draft("noise and " + source + "，排除儿童",
                               row("noise", "noise"), row(source, english))
                self.assertEqual(result["state"], "ready")
                for candidate in result["candidates"]:
                    self.assertIn(english, candidate["query"])
                    self.assertIn("noise", candidate["query"])
                    self.assertNotIn("child", candidate["query"])

    def test_partial_or_missing_negated_term_never_drops_the_tail(self):
        for topic in ("运动与不孕症", "运动与非小细胞肺癌", "运动与 non-invasive ventilation",
                      "运动，排除儿童与睡眠不足", "运动，不限年龄和病种"):
            result = draft(topic, row("运动", "exercise"))
            self.assertEqual(result["state"], "clarify")
            self.assertFalse(result["candidates"])

    def test_recovered_object_scope(self):
        rows = [row("运动", "exercise"), row("高血压", "hypertension")]
        for clause in ("儿童不纳入", "儿童未纳入", "儿童不纳入研究", "children not included",
                       "children excluded", "children omitted from analysis"):
            result = draft("运动与高血压，" + clause, *rows)
            self.assertEqual(result["state"], "clarify")
            self.assertFalse(result["candidates"])
        for clause in ("不纳入儿童", "排除儿童", "without children"):
            result = draft("运动与高血压，" + clause, *rows)
            self.assertEqual(result["state"], "ready")
            self.assertEqual(result["concepts"][-1]["role"], "excluded")
            self.assertNotIn("child", str(result["candidates"]))

    def test_postposed_negation_needs_clarification(self):
        for topic in ("sleep and children excluded", "sleep and children excluded from studies",
                      "sleep 与儿童排除"):
            result = draft(topic, row("sleep", "sleep"), row("children", "children"))
            self.assertEqual(result["state"], "clarify")
            self.assertEqual(result["candidates"], [])

    def test_clarify_never_truncate(self):
        for result in (draft("MS", row("MS", "multiple sclerosis")),
                       draft("甲与乙", row("甲", "alpha")),
                       draft("甲与乙", row("甲", "a"*80, "b"*80), row("乙", "c"*80, "d"*80)),
                       draft("儿童", row("other", "unrelated"))):
            self.assertEqual(result["state"], "clarify")
            self.assertEqual(result["candidates"], [])
            self.assertTrue(result["unresolved"])


class TransportTests(unittest.TestCase):
    body = b'{"topic":"sleep"}'

    def test_reject_before_inference(self):
        with patch.object(agent, "_infer") as infer:
            for body in (b"", b"[]", b"\xff", b'{"topic":0}', b'{"topic":" "}',
                         b'{"topic":"x","topic":"y"}', b'{"topic":"x","port":1}',
                         b'{"topic":"x","model":"y"}', b'{"topic":"<script>"}',
                         b'{"topic":"' + b"a"*301 + b'"}', self.body + b" "*4096,
                         b"["*1500 + b"]"*1500):
                self.assertEqual(agent.handle_suggest(body, 12345), (400, {}))
            for port in (None, True, "12345", 0, 65536):
                self.assertEqual(agent.handle_suggest(self.body, port), (503, {}))
            infer.assert_not_called()

    def test_untrusted_plan(self):
        with patch.object(agent, "_infer") as infer:
            for invalid in ([], {}, {"concepts": []}, {"concepts": [row("sleep", "sleep")]*9},
                            {"concepts": [row("sleep", "sleep")], "url": "extra"},
                            {"concepts": [row("sleep", 'a") OR ("b')]},
                            {"concepts": [row("sleep", "sleep", role="unknown")]}):
                infer.return_value = invalid
                self.assertEqual(agent.handle_suggest(self.body, 12345), (502, {}))
            for exc, code in [(ConnectionError, 503), (TimeoutError, 504)]:
                infer.side_effect = exc
                self.assertEqual(agent.handle_suggest(self.body, 12345), (code, {}))

    def test_fixed_endpoint_and_identity(self):
        with patch.object(agent, "HTTPConnection") as connect:
            client = connect.return_value
            response = client.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.getheader.return_value = None
            content = json.dumps({"concepts": [row("sleep", "sleep")]})

            def request(model=agent.MODEL, finish="stop", text=content):
                choice = dict(finish_reason=finish, message=dict(content=text))
                data = json.dumps(dict(model=model, choices=[choice])).encode()
                response.read1.side_effect = [data, b""]
                return agent.handle_suggest(self.body, 12345)[0]

            self.assertEqual(request(), 200)
            self.assertEqual(connect.call_args.args, ("127.0.0.1", 12345))
            method, path, raw, headers = client.request.call_args.args
            self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
            self.assertEqual(headers, {"Content-Type": "application/json"})
            payload = json.loads(raw)
            self.assertEqual(payload["model"], agent.MODEL)
            self.assertNotIn("tools", payload)
            self.assertEqual(payload["messages"][1:], [dict(role="user", content="sleep")])
            self.assertEqual(request(model="wrong"), 502)
            self.assertEqual(request(finish="length"), 502)
            self.assertEqual(request(text="x"*agent.MAX_RESPONSE), 502)
            self.assertEqual(request(text='{"concepts":[],"concepts":[]}'), 502)
            response.status = 302
            self.assertEqual(request(), 503)
            self.assertEqual(client.request.call_count, 6)

    def test_late_worker_holds_slot(self):
        release = threading.Event()

        def slow(*args):
            release.wait(2)
            return {"concepts": [row("sleep", "sleep")]}

        with patch.object(agent, "TIMEOUT", .05), patch.object(agent, "_infer", slow):
            try:
                self.assertEqual(agent.handle_suggest(self.body, 12345), (504, {}))
                self.assertEqual(agent.handle_suggest(b'{"topic":"other"}', 12345), (429, {}))
            finally:
                release.set()
                self.assertTrue(agent._slot.acquire(timeout=2))
                agent._slot.release()
