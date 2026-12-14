"""Synthetic subscription snapshots, independent of database and scheduler."""

import unittest

from .subscriptions_web import page
from .web import Navigation


def snapshot():
    one = {"label": "主题路径", "url": "/?topic=1&view=all#run-8"}
    two = {"label": "期刊路径", "url": "/monitoring/journal-window?day=2026-01-02"}
    a = dict(work_id=1, title="样例 A", sources=[one])
    b = dict(work_id=2, title="样例 B", sources=[one, two])
    c = dict(work_id=3, title="样例 C", sources=[two])
    success = dict(id=8, state="complete", finished_at="2026-01-02T10:00:00Z", url=one["url"])
    topic = dict(kind="topic", id=1, name="合成检索", topic_name="甲", topic_id=1, version=4,
                 enabled=True, status="failed", manage_url="/?topic=1#settings",
                 latest_attempt=dict(id=9, state="failed", started_at="2026-01-03T10:00:00Z"),
                 last_success=success, new_count=2, items=[a, dict(b, sources=[one])],
                 schedule=dict(interval_seconds=3600, next_due="2026-01-04", evidence=None))
    seed = dict(kind="seed", id=5, name="合成关键论文", topic_name="乙", topic_id=2,
                enabled=True, status="never_run", manage_url="/?topic=2#settings", new_count=None)
    done = dict(success, id=12, state="succeeded", url=two["url"])
    journal = dict(kind="journal", id="journal-1", name="合成期刊", issn="1234-5679",
                   enabled=True, revision=7, latest_attempt=done, last_success=done,
                   schedule=dict(interval_seconds=86400, next_due="2026-01-03", evidence="检查计划"),
                   status="success", new_count=2, items=[dict(b, sources=[two]), c])
    return dict(rows=[topic, seed, journal], new_count=3, items=[a, b, c])


class SubscriptionPageTests(unittest.TestCase):
    def setUp(self):
        self.model = snapshot()
        self.topic, self.seed, self.journal = self.model["rows"]
        self.nav = Navigation(False, True)

    def render(self, **kwargs):
        return page(self.model, self.nav, csrf="token", **kwargs)

    def test_paths_and_receipts(self):
        html = self.render()
        total = html.split("</section>")[0]
        self.assertIn("去重新增 3 篇", total)
        self.assertEqual(total.count("<li>"), 3)
        self.assertEqual(total.count("路径</a>"), 4)
        self.assertEqual(html.count("最近成功新增 2 篇"), 2)
        for text in ("甲 #1 · v4", "乙 #2", "全局 · ISSN 1234-5679", "未检查", "#9 · 失败",
                     "#8 · 成功", "2026-01-03T10:00:00Z", "2026-01-02T10:00:00Z",
                     "排期未知", "每 1 天", "下次 2026-01-03", "/?topic=1&amp;view=all#run-8"):
            self.assertIn(text, html)
        self.assertNotIn("2026-01-04", html)

    def test_coverage_and_recovery(self):
        self.model = dict(rows=[self.seed], new_count=None)
        self.seed.update(new_count=0)
        for status, label in (("partial", "部分覆盖"), ("unknown", "未知"), ("never_run", "未检查")):
            self.seed.update(status=status)
            html = self.render()
            self.assertIn(label, html)
            self.assertNotIn("新增 0 篇", html)
        done = dict(id=11, state="complete")
        self.seed.update(status="success", latest_attempt=done, last_success=done)
        self.model.update(new_count=0)
        self.assertIn("最近成功新增 0 篇", self.render())
        self.assertIn("去重新增 0 篇", self.render())

    def test_controls(self):
        html = self.render()
        self.assertIn('/?topic=1#settings', html)
        self.assertIn('/?topic=2#settings', html)
        self.assertEqual(html.count('method="post" action="/subscriptions/journal"'), 2)
        self.assertEqual(html.count('name="csrf" value="token"'), 2)
        for field in ('name="name"', 'name="issn"', 'name="start"', 'name="action" value="register"',
                      'name="action" value="pause"', 'name="expected_revision" value="0"',
                      'name="expected_revision" value="7"', 'name="source_id" value="journal-1"'):
            self.assertIn(field, html)
        self.journal.update(enabled=False)
        html = self.render()
        self.assertIn('name="action" value="resume"', html)
        self.assertNotIn("下次 2026-01-03", html)
        self.journal.update(revision=None)
        self.assertNotIn('name="source_id"', self.render())

    def test_read_only_and_no_token(self):
        model = dict(rows=[self.topic], items=self.topic["items"], new_count=2)
        for html in (page(model, Navigation(True, True), csrf="token"), page(model, self.nav)):
            self.assertIn("合成检索", html)
            for text in ("<form", "token", "#settings", "期刊订阅", "合成关键论文"):
                self.assertNotIn(text, html)

    def test_empty_and_feedback(self):
        self.model = dict(rows=[])
        self.assertIn("暂无可见订阅", self.render())
        self.assertIn('role="status"', self.render(message="已恢复"))
        html = self.render(message="版本已过期 <刷新>", error=True)
        self.assertIn('role="alert"', html)
        self.assertIn("版本已过期 &lt;刷新&gt;", html)

    def test_untrusted_text_and_urls(self):
        self.topic.update(name="<script>", manage_url="//example.invalid")
        self.topic["last_success"]["url"] = "javascript:bad"
        self.model["items"][0].update(title="<img>", sources=[
            dict(label="A&B", url="/\\example.invalid"), dict(label="B", url="javascript:bad")])
        html = self.render()
        for text in ("&lt;script&gt;", "&lt;img&gt;", "A&amp;B"):
            self.assertIn(text, html)
        for text in ("javascript:", "example.invalid", "<img>"):
            self.assertNotIn(text, html)
