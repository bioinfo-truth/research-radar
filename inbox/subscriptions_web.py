"""Render an already authorized subscription snapshot without fetching data."""

from html import escape

from .monitor_sources import public_url
from .web import hidden

KINDS = {"topic": "主题检索", "seed": "关键论文跟踪", "journal": "期刊订阅"}
STATES = {
    "never_run": "未检查", "success": "成功", "complete": "成功", "succeeded": "成功",
    "failed": "失败", "partial": "部分覆盖", "queued": "排队中", "running": "检查中",
    "incomplete": "未完成", "truncated": "结果截断", "superseded": "已失效",
    "read_failed": "读取失败", "missing_fields": "记录不全",
}


def _link(url, label, *, source=False):
    text = escape(str(label))
    if not url or "\\" in url or any(ord(c) < 32 for c in url):
        return text
    if not url.startswith(("/", "#")) or url.startswith("//"):
        if not source:
            return text
        try:
            public_url(url)
        except ValueError:
            return text
    return f'<a href="{escape(url)}" referrerpolicy="no-referrer">{text}</a>'


def _schedule(row):
    if row.get("enabled") is False:
        return "已暂停"
    plan = row.get("schedule") or {}
    evidence = plan.get("evidence")
    if isinstance(evidence, str):
        evidence = evidence.strip()
    if not row.get("enabled") or not evidence or evidence in ("unknown", "none", "missing_evidence"):
        return "排期未知"
    parts = []
    seconds = plan.get("interval_seconds")
    if seconds and seconds > 0:
        for unit, label in ((86400, "天"), (3600, "小时"), (60, "分钟"), (1, "秒")):
            if seconds % unit == 0:
                parts.append(f"每 {seconds // unit} {label}")
                break
    if plan.get("next_due"):
        parts.append("下次 " + escape(plan["next_due"]))
    if not parts:
        return "排期未知"
    if isinstance(evidence, str):
        parts.append("依据 " + escape(evidence))
    return " · ".join(parts)


def _receipt(record):
    if not record:
        return "无记录"
    state = STATES.get(record.get("state"), "未知")
    label = f'#{record["id"]} · {state}' if record.get("id") is not None else state
    times = [prefix + escape(record[key]) for key, prefix in
             (("started_at", "开始 "), ("finished_at", "结束 ")) if record.get(key)]
    return _link(record.get("url"), label) + "<br>" + "<br>".join(times or ["时间未知"])


def _results(data, *, total=False):
    # Counts and canonical works come from the same snapshot. Never sum the rows.
    items = data.get("items") or []
    count = data.get("new_count")
    title = "去重新增" if total else "最近成功新增"
    records = data["rows"] if total else [data]
    complete = all(r.get("last_success") and r.get("status") not in ("partial", "unknown")
                   for r in records)
    if count is None or (count == 0 and (items or not complete)):
        summary = f"{title}未知"
    else:
        summary = f"{title} {count} 篇"
    if not items:
        return f'<strong>{summary}</strong>'
    entries = []
    for item in items:
        paths = [_link(s.get("url"), s.get("label") or "来源", source=True)
                 for s in item.get("sources") or []]
        name = escape(item.get("title") or "题名未知")
        work = escape(str(item["work_id"]))
        entries.append(f'<li>{name} <span class="muted">#{work}</span><br>'
                       f'来源 · {" / ".join(paths) or "未知"}</li>')
    return (f'<details><summary>{summary} · 查看明细与来源</summary>'
            f'<ol>{"".join(entries)}</ol></details>')


def _journal_form(csrf, row=None):
    if row is None:
        action, revision = "register", 0
        fields = """<label>期刊名称<input name="name" required maxlength="200"></label>
<label>ISSN（如 1234-5679）<input name="issn" required maxlength="9"
 pattern="[0-9]{4}-?[0-9]{3}[0-9Xx]" title="八位编号，末位可为 X，连字符可省略"></label>
<label>起始日期（UTC）<input type="date" name="start" required></label>
<button class="primary" type="submit">登记期刊</button>"""
    else:
        revision = row.get("revision")
        if revision is None or not row.get("id") or row.get("enabled") is None:
            return ""
        action, label = ("pause", "暂停") if row["enabled"] else ("resume", "恢复")
        fields = hidden("source_id", row["id"])
        fields += f'<button type="submit" aria-label="{label} {escape(row["name"])}">{label}</button>'
    return (f'<form method="post" action="/subscriptions/journal">{hidden("csrf", csrf)}'
            f'{hidden("action", action)}{hidden("expected_revision", revision)}{fields}</form>')


def _row(row, csrf):
    kind = row["kind"]
    enabled = {True: "已开启", False: "已暂停"}.get(row.get("enabled"), "开关未知")
    scope = "全局" if kind == "journal" else escape(row.get("topic_name") or "课题未知")
    if row.get("topic_id") is not None:
        scope += " #" + escape(str(row["topic_id"]))
    if row.get("version") is not None:
        scope += " · v" + escape(str(row["version"]))
    if row.get("issn"):
        scope += " · ISSN " + escape(row["issn"])
    control = ""
    if csrf:
        if kind == "journal":
            control = _journal_form(csrf, row)
        elif row.get("manage_url"):
            control = _link(row["manage_url"], "调整检索" if kind == "topic" else "管理跟踪")
    state = row.get("status")
    tone = "error" if state == "failed" else "muted"
    return f"""<article aria-label="{escape(row["name"])}">
<div class="panel-heading"><div><p class="muted">{scope}</p>
<h3>{escape(row["name"])}</h3></div>{control}</div>
<dl><div><dt>订阅</dt><dd>{enabled}</dd></div>
<div><dt>自动检查</dt><dd>{_schedule(row)}</dd></div>
<div><dt>最近尝试 <strong class="{tone}">{STATES.get(state, "未知")}</strong></dt>
<dd>{_receipt(row.get("latest_attempt"))}</dd></div>
<div><dt>最近成功</dt><dd>{_receipt(row.get("last_success"))}</dd></div></dl>
{_results(row)}</article>"""


def page(model, navigation, *, csrf=None, message="", error=False):
    if navigation.read_only:
        csrf = None
    sections = []
    if message:
        role = "alert" if error else "status"
        sections.append(f'<p role="{role}" class="notice {"error" if error else ""}">{escape(message)}</p>')
    rows = model["rows"]
    if rows:
        sections.append(f'<section><h2>各订阅最近成功的结果</h2>{_results(model, total=True)}</section>')
    else:
        sections.append('<p class="notice">暂无可见订阅。</p>')
    if csrf:
        if not any(row.get("manage_url") for row in rows if row["kind"] == "topic"):
            sections.append('<p><a href="/#settings">设置主题检索与关键论文跟踪</a></p>')
        sections.append(f"""<section><details{" open" if error else ""}><summary>登记期刊</summary>
<p>暂停会保留历史和筛选决定，恢复后从上次成功位置接续。</p>
{_journal_form(csrf)}</details></section>""")
    for kind, label in KINDS.items():
        cards = [_row(row, csrf) for row in rows if row["kind"] == kind]
        if cards:
            sections.append(f'<section><h2>{label} · {len(cards)}</h2>{"".join(cards)}</section>')
    return f"""<!doctype html>
<html lang="zh-Hans"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Research Radar · 订阅中心</title><script src="/theme.js"></script>
<link rel="stylesheet" href="/style.css"></head>
<body>{navigation.header("订阅中心")}<main class="shell subscriptions">
<h1>订阅中心</h1><p class="muted">开启订阅不代表已安排自动检查。时间均为 UTC。</p>
{"".join(sections)}</main></body></html>"""
