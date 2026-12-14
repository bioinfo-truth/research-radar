"""M14 loopback rehearsal. Restart to discard all edits and rotate CSRF."""
import argparse
import re
import secrets
from contextlib import contextmanager
from html import escape
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs

from inbox.__main__ import CSS, THEME, Handler
from inbox.evidence.issue139_trial import TrialHandler
from inbox.store import FIELDS, Store
from inbox.subscriptions import snapshot, update_journal
from inbox.subscriptions_web import _receipt, _results, page
from inbox.test_citations import FakeCitations
from inbox.test_inbox import Provider
from inbox.web import hidden
from inbox.worker import collect, collect_citations

HISTORY = Path(__file__).with_name("issue145_history.js").read_bytes()
QUERIES = ("fixture", "fixture AND comparison", "fixture OR review")
CENTER = "/subscriptions"
JOURNAL = CENTER + "/journal"


def fixture(path):
    store = Store(path)
    for tid, label in enumerate("AB", 1):
        topic = store.for_topic(tid)
        topic.save(dict(name=f"合成课题 {label}", query=QUERIES[0], scope="离线演练",
                        criteria="样例", start="2025-01-01", end="2025-01-02"))
        provider = Provider(2)
        provider.ids = ["900000003", f"90000000{tid}"]
        topic.enqueue("backfill")
        collect(topic, provider, topic.claim())

    # Only fake providers, including a completed zero-result tracking round.
    store.add_seed(dict(pmid="910000001", title="合成关键论文 A", direction="forward",
                        reason="演练", tracking=1, tracking_reason="离线示例"))
    fake = FakeCitations()
    fake.add("910000001", "europepmc", "forward", [])
    store.schedule_tracking(10, now=100)
    store.schedule_tracking(10, now=110)
    collect_citations(store, fake, store.claim_citation())
    failed = store.enqueue("backfill")
    store.claim()
    store.fail(failed, "合成失败")
    return store


class TrialNavigation:
    read_only = False

    @staticmethod
    def header(current):
        return """<header class="masthead"><div class="masthead-inner">
<a class="brand" href="/">Research Radar</a>
<nav aria-label="主导航"><a href="/subscriptions">订阅中心</a></nav>
<label hidden>主题<select id="theme"><option value="system">跟随系统</option>
<option value="light">浅色</option><option value="dark">深色</option></select></label>
</div></header><aside class="notice" role="note"><strong>M14 离线合成试用</strong> ·
仅用虚构数据。回执为模拟记录，保存不会采集或推送，重启即重置。</aside>"""


def document(title, body):
    return f"""<!doctype html><html lang="zh-Hans"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title><script src="/theme.js"></script><link rel="stylesheet" href="/style.css">
</head><body>{TrialNavigation.header(title)}<main class="shell subscriptions">
<h1>{title}</h1>{body}</main></body></html>"""


def settings(store, token):
    with store.connection() as db:
        topic = store.topic(db)
    version = topic["version"]
    common = hidden("csrf", token) + hidden("version", version)
    options = "".join(f'<option{" selected" if q == topic["query"] else ""}>{q}</option>'
                      for q in QUERIES)
    body = f"""<section><form method="post" action="/query/{store.topic_id}">{common}
<label>合成检索式<select name="query">{options}</select></label>
<p>保存不同检索式会创建新版本。新版本没有检查记录，重启可恢复原始样例。</p>
<button>保存检索</button></form></section>"""
    for seed in store.seeds(version):
        label = "暂停跟踪" if seed["tracking"] else "开启跟踪"
        body += f"""<section><h2>{escape(seed["title"])}</h2>
<form method="post" action="/tracking/{store.topic_id}">{common}
{hidden("seed", seed["id"])}{hidden("revision", seed["tracking_revision"])}
<button name="enabled" value="{1 - seed['tracking']}">{label}</button></form></section>"""
    return document(escape(topic["name"]), body + '<a href="/subscriptions">返回订阅中心</a>')


def change(store, path, form):
    if path == JOURNAL:
        update_journal(store, form)
        return
    target = store.for_topic(int(path[-1]))
    with target.connection() as db:
        topic = target.topic(db)
    if form.get("version") != str(topic["version"]):
        raise ValueError("课题版本已改变，请重新打开。")
    if path.startswith("/query/") and set(form) == {"version", "query"} and form["query"] in QUERIES:
        fields = {k: topic[k] for k in FIELDS}
        target.save(dict(fields, query=form["query"]), expected_version=topic["version"])
    elif (path.startswith("/tracking/") and set(form) == {"version", "seed", "revision", "enabled"}
          and form["enabled"] in ("0", "1")
          and all(re.fullmatch("[0-9]{1,18}", form[k]) for k in ("seed", "revision"))):
        target.set_tracking(int(form["seed"]), topic["version"], form["enabled"] == "1",
                            expected_revision=int(form["revision"]))
    else:
        raise ValueError("请使用页面提供的合成选项。")


def restricted_snapshot(server):
    model = snapshot(server.store)
    # Both aggregate and per-row sources must stay inside this snapshot.
    links = {}
    details = {}
    for row in model["rows"]:
        if row["manage_url"]:
            row["manage_url"] = f'/settings/{row["topic_id"]}'
        for key in ("latest_attempt", "last_success"):
            receipt = row[key]
            if not receipt:
                continue
            url = f'/receipt/{server.generation}/{row["kind"]}/{row["id"]}/{receipt["id"]}'
            links[receipt["url"]] = url
            receipt["url"] = url
            details[url] = (row, receipt, key == "last_success")
    for group in [model, *model["rows"]]:
        for item in group["items"]:
            for source in item["sources"]:
                source["url"] = links.get(source["url"])
    return model, details


class SubscriptionTrial(TrialHandler):
    # Reuse exact Host and referrer policy, never dispatch to inbox routes.
    def html(self, body, status=200):
        # Only known GET routes or the center can be retry destinations.
        target = self.path if self.command == "GET" and status == 200 else CENTER
        guard = f"""<script defer src="/trial-history.js"></script>
<p class="notice" role="status" id="trial-retry"><span>正在加载试用页面，请启用 JavaScript。</span>
<a href="{target}">重试</a> · <a href="/subscriptions">订阅中心首页</a></p>
<div id="trial-content"></div><template id="trial-snapshot">"""
        start, main, rest = body.partition("<main ")
        content, end, tail = rest.partition("</main>")
        if not main or not end:
            self.send_error(500)
            return
        body = start + guard + main + content + end + "</template>" + tail
        Handler.send_content(self, body.encode(), "text/html; charset=utf-8", status)

    def permitted(self):
        if not self.allowed_host():
            return False
        origin = ["http://" + self.server.authority]
        if (self.headers.get_all("Sec-Fetch-Site", ["same-origin"]) not in (["same-origin"], ["none"])
                or self.headers.get_all("Origin", origin) != origin):
            self.send_error(403)
            return False
        return True

    def do_GET(self):
        if not self.permitted():
            return
        if self.path == "/style.css":
            self.send_content(CSS, "text/css")
        elif self.path == "/trial-history.js":
            self.send_content(HISTORY, "text/javascript")
        elif self.path == "/theme.js":
            self.send_content(THEME, "text/javascript")
        elif self.path == "/":
            self.html(document("文献订阅试用", """<section><h2>从两组课题开始</h2>
<p>两组各有两篇论文，其中一篇共享。展开来源，比较最近失败和成功但零新增的回执。</p>
<a href="/subscriptions">进入订阅中心</a></section>"""))
        elif self.path in ("/settings/1", "/settings/2"):
            self.html(settings(self.server.store.for_topic(int(self.path[-1])), self.server.token))
        elif self.path == CENTER or self.path.startswith("/receipt/"):
            model, details = restricted_snapshot(self.server)
            if self.path == CENTER:
                self.html(page(model, TrialNavigation, csrf=self.server.token))
            elif self.path in details:
                row, receipt, success = details[self.path]
                results = _results(row) if success else "此次未成功，无法确定新增。"
                self.html(document("合成回执", f"""<section><h2>{escape(row['name'])}</h2>
{_receipt(dict(receipt, url=None))}<br>{results}</section>
<a href="/subscriptions">返回订阅中心</a>"""))
            else:
                self.html(document("回执已失效", '<a href="/subscriptions">返回订阅中心</a>'), 404)
        else:
            self.send_error(404)

    def do_POST(self):
        if not self.permitted():
            return
        if (self.path not in (JOURNAL, "/query/1", "/query/2", "/tracking/1", "/tracking/2")
                or self.headers.get_all("Origin") != ["http://" + self.server.authority]
                or self.headers.get_all("Sec-Fetch-Site", ["same-origin"]) != ["same-origin"]):
            self.send_error(403)
            return
        if (len(self.headers.get_all("Content-Type", [])) != 1
                or self.headers.get_content_type() != "application/x-www-form-urlencoded"):
            self.send_error(415)
            return
        try:
            size, = self.headers.get_all("Content-Length", [])
            if "Transfer-Encoding" in self.headers or not re.fullmatch("[0-9]{1,4}", size):
                raise ValueError
            raw = self.rfile.read(int(size))
            if len(raw) != int(size) or re.search(rb"%(?![0-9a-fA-F]{2})", raw):
                raise ValueError
            values = parse_qs(raw.decode(), strict_parsing=True, keep_blank_values=True,
                              max_num_fields=8, errors="strict")
            if any(len(v) != 1 for v in values.values()):
                raise ValueError
            form = {k: v[0] for k, v in values.items()}
        except ValueError:
            self.send_error(400)
            return
        if not secrets.compare_digest(form.pop("csrf", "").encode(), self.server.token.encode()):
            self.send_error(403)
            return
        try:
            change(self.server.store, self.path, form)
        except ValueError as error:
            model, _ = restricted_snapshot(self.server)
            self.html(page(model, TrialNavigation, csrf=self.server.token, message=str(error), error=True), 400)
            return
        self.send_response(303)
        self.send_header("Location", CENTER)
        self.end_headers()


@contextmanager
def trial(port=0):
    with TemporaryDirectory(prefix="m14-") as tmp:
        with ThreadingHTTPServer(("127.0.0.1", port), SubscriptionTrial) as server:
            server.daemon_threads = False
            server.authority = f"127.0.0.1:{server.server_port}"
            # Public namespace prevents reused SQLite IDs reviving links after reset.
            server.generation = secrets.token_hex(12)
            server.token = secrets.token_urlsafe(32)
            server.store = fixture(Path(tmp) / "trial.sqlite3")
            yield server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0)
    with trial(parser.parse_args().port) as server:
        print(f"离线合成试用 http://{server.authority}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
