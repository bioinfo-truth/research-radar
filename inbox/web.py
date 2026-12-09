"""HTML for the local, single-user inbox."""

import json
from datetime import date
from html import escape
from urllib.parse import urlencode

from .pubmed import ONE_DAY

LABELS = {"pending": "待筛", "included": "收录", "skipped": "略过"}
STATES = {"queued": "排队", "running": "采集中", "complete": "完成", "failed": "失败"}
KINDS = {"backfill": "回溯", "incremental": "定时更新"}


def inbox_url(decision="all", *, history=False, notice=None):
    params = {"filter": decision}
    if history:
        params["scope"] = "history"
    if notice:
        params["notice"] = notice
    return "/?" + urlencode(params)


def hidden(name, value):
    return f'<input type="hidden" name="{escape(name)}" value="{escape(str(value))}">'


def window(row):
    return f'{row["start"]} 至 {date.fromisoformat(row["end"]) - ONE_DAY}'


def topic_form(topic, token):
    fields = dict(topic) if topic else dict.fromkeys(("name", "scope", "criteria", "query", "start", "end"), "")
    fields = {key: escape(value) for key, value in fields.items() if key != "version"}
    version = topic["version"] if topic else 0
    return f"""
    <form class="topic-form" action="/topic" method="post">
      {token}{hidden("version", version)}
      <label>主题名称<input name="name" value="{fields['name']}" required maxlength="120"></label>
      <label>主题范围<textarea name="scope" rows="2" maxlength="1500">{fields['scope']}</textarea></label>
      <label>纳排偏好<textarea name="criteria" rows="2" maxlength="1500">{fields['criteria']}</textarea></label>
      <label>PubMed 检索式<textarea name="query" class="query" rows="5" required maxlength="2000">{fields['query']}</textarea></label>
      <div class="dates">
        <label>回溯起日<input type="date" name="start" value="{fields['start']}" required></label>
        <label>回溯止日<input type="date" name="end" value="{fields['end']}" required></label>
      </div>
      <button class="quiet" type="submit">保存主题</button>
    </form>
    """


def run_history(runs, token):
    entries = []
    for run in runs:
        version = run["version"]
        status = STATES[run["state"]]
        count = len(json.loads(run["pmids"])) if run["pmids"] is not None else None
        receipt = ""
        if run["state"] == "complete":
            receipt = f'命中 {count} · 新增 {run["new_count"]} · 书目更新 {run["changed_count"]}'
        elif count is not None:
            receipt = f'已取回 {run["next_offset"]} / {count} 篇'
        retry = ""
        if run["state"] == "failed":
            retry = f"""
              <form method="post" action="/retry">
                {token}{hidden("run_id", run["id"])}
                <button class="quiet compact" type="submit">继续任务</button>
              </form>
            """
        error = f'<p class="error">{escape(run["error"])}</p>' if run["error"] else ""
        entries.append(f"""
          <li>
            <div class="run-line"><strong>{KINDS[run["kind"]]} · v{version}</strong>
              <span class="run-state {run["state"]}">{status}</span></div>
            <div>{window(run)} · #{run["id"]}</div>
            <div>{escape(run["created_at"])} UTC</div>
            <div>{receipt}</div>{error}{retry}
          </li>
        """)
    return '<ol class="runs">' + "".join(entries) + "</ol>" if entries else '<p class="muted">暂无采集记录。</p>'


def article(paper, paths, selected, token, history):
    pmid = escape(paper["pmid"])
    status = paper["decision"]
    date_text = escape(paper["date"] or "日期未提供")
    journal = f' · {escape(paper["journal"])}' if paper["journal"] else ""
    buttons = []
    for choice, label in LABELS.items():
        if choice != status:
            text = "恢复待筛" if choice == "pending" else label
            buttons.append(f'<button class="quiet compact" name="decision" value="{choice}">{text}</button>')
    trail = [
        f'PubMed 检索 · {KINDS[row["kind"]]} · v{row["version"]} · {window(row)}'
        for row in paths
    ]
    other = ""
    if len(trail) > 1:
        items = "".join(f"<li>{value}</li>" for value in trail[1:])
        other = f'<details><summary>另有 {len(trail) - 1} 条发现路径</summary><ul>{items}</ul></details>'
    return f"""
      <li class="paper">
        <div class="paper-copy">
          <h3><a href="https://pubmed.ncbi.nlm.nih.gov/{pmid}/">{escape(paper["title"])}</a></h3>
          <p class="metadata">{date_text}{journal} · PMID {pmid}</p>
          <p class="path">{trail[0]}</p>
          {other}
        </div>
        <div class="triage">
          <span class="decision {status}">{LABELS[status]}</span>
          <form action="/decision" method="post">
            {token}{hidden("pmid", pmid)}{hidden("filter", selected)}
            {hidden("scope", "history" if history else "current")}
            {"".join(buttons)}
          </form>
        </div>
      </li>
    """


def page(store, selected, csrf, message="", error=False, interval=0, *, history=False):
    topic, counts, papers, runs, paths, collected = store.view(selected, history=history)
    token = hidden("csrf", csrf)
    revision = f'v{topic["version"]}' if topic else ""
    version = f'<span class="version">{revision}</span>' if topic and not history else ""
    name = "单主题文献收件箱"
    if history:
        name = "历史累计文献"
    elif topic:
        name = escape(topic["name"])
    active = any(run["state"] in ("queued", "running") for run in runs)
    start = ""
    if topic and not history:
        disabled = "disabled" if active else ""
        start = f"""
          <form action="/backfill" method="post">
            {token}{hidden("version", topic["version"])}
            <button class="primary" type="submit" {disabled}>按已保存窗口回溯</button>
          </form>
        """
    alert = ""
    if message:
        alert = f'<p role="status" class="notice {"error" if error else ""}">{escape(message)}</p>'
    filters = []
    for key, label in {"all": "全部", **LABELS}.items():
        number = sum(counts.values()) if key == "all" else counts.get(key, 0)
        current = 'aria-current="page"' if selected == key else ""
        href = escape(inbox_url(key, history=history))
        filters.append(f'<a href="{href}" {current}>{label} <span>{number}</span></a>')
    scopes = []
    for cumulative, label in ((False, f"当前版本 {revision}".strip()), (True, "历史累计")):
        current = 'aria-current="page"' if history == cumulative else ""
        href = escape(inbox_url(history=cumulative))
        scopes.append(f'<a href="{href}" {current}>{label}</a>')
    rows = "".join(article(p, paths[p["pmid"]], selected, token, history) for p in papers)
    if rows:
        inbox = f'<ul class="paper-list">{rows}</ul>'
    else:
        if counts:
            action = "此筛选下暂无文献。"
        elif history:
            action = "各版本累计暂无文献。"
        elif not topic:
            action = "保存主题并发起回溯后，PubMed 书目会出现在这里。"
        elif not collected:
            action = f"{revision} 尚未完成回溯。完成后将显示该版本命中的文献。"
        else:
            action = f"{revision} 已完成采集，暂无命中文献。"
        inbox = f'<p class="empty">{action}</p>'
    hint = '<p class="scope-hint">汇总各版本命中。发现路径标明检索版本，筛选决定按 PMID 保留。</p>' if history else ""
    heading = "历次命中" if history else "当前版本命中"
    refresh = escape(inbox_url(selected, history=history))
    schedule = f"定时更新每 {interval:,} 秒检查一次，首次回溯完成后启用。" if interval else "定时更新未启用。"
    demo = ""
    if not topic:
        demo = f'<form action="/demo" method="post">{token}<button class="quiet">载入公开示例</button></form>'
    return f"""<!doctype html>
<html lang="zh-Hans">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Research Radar · {name}</title>
  <link rel="stylesheet" href="/style.css">
</head>
<body>
  <header class="masthead">
    <div class="masthead-inner"><a class="brand" href="/">Research Radar</a><span>文献收件箱</span></div>
  </header>
  <main class="shell">
    <header class="topic-heading">
      <div><h1>{name}</h1>{version}</div>
      {start}
    </header>
    {alert}
    <nav class="scope-nav" aria-label="文献范围">{"".join(scopes)}</nav>
    <div class="workspace">
      <section class="inbox" aria-labelledby="inbox-title">
        <header class="inbox-heading"><h2 id="inbox-title">{heading}</h2><nav aria-label="筛选状态">{"".join(filters)}</nav></header>
        {hint}
        {inbox}
      </section>
      <aside aria-label="配置及采集记录">
        <section class="panel">
          <div class="panel-heading"><h2>当前主题设置</h2>{demo}</div>
          {topic_form(topic, token)}
        </section>
        <section class="panel">
          <div class="panel-heading"><h2>采集记录</h2><a href="{refresh}">刷新</a></div>
          <p class="muted">{schedule}</p>
          {run_history(runs, token)}
        </section>
      </aside>
    </div>
  </main>
</body>
</html>"""
