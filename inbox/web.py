"""HTML for the local, single-user inbox."""

import json
from collections import Counter
from datetime import date
from html import escape
from urllib.parse import quote, urlencode, urlsplit

from .pubmed import ONE_DAY
from .triage import CATEGORIES, RELEVANCE, TIERS

LABELS = {"pending": "待筛", "included": "收录", "skipped": "略过"}
FILTERS = {"all": "全部", **TIERS, **LABELS}
STATES = {"queued": "排队", "running": "采集中", "complete": "完成", "failed": "失败"}
TASK_STATES = {"queued": "排队", "running": "采集中", "complete": "完成", "empty": "空结果",
               "incomplete": "覆盖不足", "truncated": "截断", "failed": "失败"}
CITATION_STATES = {"queued": "排队", "running": "采集中", "complete": "完成",
                   "partial": "部分完成", "failed": "失败"}
KINDS = {"backfill": "回溯", "incremental": "定时更新"}
SOURCES = {"europepmc": "Europe PMC", "openalex": "OpenAlex"}
DIRECTIONS = {"backward": "后向参考文献", "forward": "前向引用"}
BUCKETS = {"historical": "历史补充", "window": "窗内新增", "after": "晚于窗口", "unknown": "日期待核"}
BASES = {"pubmed:pubdate": "PubMed 发表日期",
         "europepmc:firstPublicationDate": "Europe PMC 首次发表日期",
         "openalex:publication_date": "OpenAlex 发表日期"}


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


def cited_window(row):
    return f'{row["start"]} 至 {row["end"]}'


def basis_label(basis):
    if basis.startswith("europepmc:pubYear="):
        return f'Europe PMC 仅年份 {basis.split("=", 1)[1]}'
    if basis.startswith("openalex:publication_year="):
        return f'OpenAlex 仅年份 {basis.split("=", 1)[1]}'
    return BASES.get(basis, basis or "日期依据未记录")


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


def seed_panel(topic, seeds, token):
    items = []
    for seed in seeds:
        identifiers = " · ".join(value for value in (
            f'PMID {seed["pmid"]}' if seed["pmid"] else "",
            f'DOI {seed["doi"]}' if seed["doi"] else "") if value)
        tracking = ""
        if seed["tracking"]:
            tracking = f'<p class="tracking">长期跟踪：{escape(seed["tracking_reason"])}</p>'
        items.append(f"""
          <li>
            <a href="{escape(seed["url"])}">{escape(seed["title"])}</a>
            <p class="metadata">{escape(identifiers)} · {escape(seed["direction"])}</p>
            <p class="reason">入选理由：{escape(seed["reason"])}</p>
            {tracking}
          </li>""")
    listing = f'<ul class="seeds">{"".join(items)}</ul>' if items else (
        '<p class="muted">尚未保存种子。添加课题调研产出的关键文献后即可采集一层引文。</p>')
    form = ""
    if topic:
        form = f"""
        <details class="seed-form">
          <summary>添加种子</summary>
          <form action="/seed" method="post">
            {token}
            <label>PMID<input name="pmid" inputmode="numeric" pattern="[0-9]*" maxlength="12"></label>
            <label>DOI<input name="doi" maxlength="200"></label>
            <label>题名<textarea name="title" rows="2" required maxlength="600"></textarea></label>
            <label>研究方向<input name="direction" required maxlength="300"></label>
            <label>入选理由<textarea name="reason" rows="2" required maxlength="1000"></textarea></label>
            <label>来源链接<input name="url" type="url" maxlength="500"></label>
            <label class="check"><input type="checkbox" name="tracking" value="1"> 长期跟踪</label>
            <label>跟踪理由<textarea name="tracking_reason" rows="2" maxlength="1000"></textarea></label>
            <button class="quiet" type="submit">保存种子</button>
          </form>
        </details>"""
    revision = f'<span class="version">v{topic["version"]}</span>' if topic else ""
    return f"""
      <section class="panel">
        <div class="panel-heading"><h2>课题种子</h2>{revision}</div>
        {listing}
        {form}
      </section>
    """


def citation_history(runs, token):
    if not runs:
        return '<p class="muted">暂无引文采集记录。</p>'
    entries = []
    for run in runs:
        receipt = ""
        if run["state"] in ("complete", "partial", "failed"):
            receipt = (f'候选 {run["candidates"] or 0} · 新增 {run["new_count"] or 0}'
                       f' · 身份冲突 {run["conflict_count"] or 0}')
        rows = []
        for task in run["tasks"]:
            seed = task["seed_pmid"] or task["seed_title"]
            error = f'<div class="error">{escape(task["error"])}</div>' if task["error"] else ""
            rows.append(f"""
              <tr>
                <td>{escape(str(seed))}</td>
                <td>{SOURCES[task["source"]]}</td>
                <td>{DIRECTIONS[task["direction"]]}</td>
                <td><span class="run-state {task["state"]}">{TASK_STATES[task["state"]]}</span></td>
                <td>{task["fetched"]} / {task["unique_count"]} / {task["new_count"]}</td>
                <td>{task["total"] if task["total"] is not None else "—"}</td>
                <td>{error}</td>
              </tr>""")
        retry = ""
        has_failed = any(task["state"] == "failed" for task in run["tasks"])
        if run["state"] in ("failed", "partial") and has_failed:
            retry = f"""
              <form method="post" action="/citation-retry">
                {token}{hidden("run_id", run["id"])}
                <button class="quiet compact" type="submit">继续失败组</button>
              </form>"""
        elif run["state"] == "partial":
            retry = '<p class="muted">覆盖不足或截断的组需用顶部「采集一层引文」重新采集。</p>'
        error = f'<p class="error">{escape(run["error"])}</p>' if run["error"] else ""
        entries.append(f"""
          <li>
            <div class="run-line"><strong>引文采集 · v{run["version"]}</strong>
              <span class="run-state {run["state"]}">{CITATION_STATES[run["state"]]}</span></div>
            <div>{run["start"]} 至 {run["end"]} · #{run["id"]}</div>
            <div>{escape(run["created_at"])} UTC</div>
            <div>{receipt}</div>{error}
            <details><summary>{len(rows)} 组查询明细</summary>
              <div class="table-wrap"><table class="tasks">
                <thead><tr><th>种子</th><th>来源</th><th>方向</th><th>状态</th>
                  <th>采回/去重/新增</th><th>报告数</th><th></th></tr></thead>
                <tbody>{"".join(rows)}</tbody>
              </table></div>
            </details>
            {retry}
          </li>
        """)
    return '<ol class="runs">' + "".join(entries) + "</ol>"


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


def effective_tier(paper):
    triage = paper["triage"]
    revisions = {(row["tier"], row["reason"]) for row in triage["revisions"]}
    if revisions:
        return next(iter(revisions))[0] if len(revisions) == 1 else "review"
    return triage["auto"]["tier"] if triage["auto"] else "review"


def recommendation(paper, selected, token, history, version):
    screening = paper["triage"]
    automatic = screening["auto"]
    revisions = {(row["tier"], row["reason"]) for row in screening["revisions"]}
    tier = effective_tier(paper)
    source = "人工修订" if revisions else "自动初筛"
    reason = automatic["reason"] if automatic else "初筛结果待生成，刷新后查看。"
    if len(revisions) > 1:
        reason = "归并后有多条不同的人工修订，请核对并选定当前建议。"
    elif revisions:
        reason = next(iter(revisions))[1]
    alternatives = "".join(
        f"<li>{TIERS[row['tier']]} · {escape(row['reason'])} · 主题 v{row['version']} · 原条目 {row['origin_id']}</li>"
        for row in screening["revisions"])
    evidence = ""
    if automatic:
        engine = automatic["engine"]
        label = f"本机模型（{engine.split(':', 1)[1]}）" if engine.startswith("local-chat") else f"离线题名规则（{engine}）"
        evidence = (
            f"<p>{escape(label)} · 主题 v{automatic['version']} · "
            f"{RELEVANCE[automatic['relevance']]} · {CATEGORIES[automatic['category']]} · 依据为题名</p>"
        )
        if revisions:
            evidence += f"<p>自动建议为{TIERS[automatic['tier']]}。{escape(automatic['reason'])}</p>"
    model = screening.get("model")
    if model and not model["error"]:
        judgment = json.loads(model["basis"]).get("model_judgment", {})
        raw_relevance = RELEVANCE.get(judgment.get("relevance"), RELEVANCE["unknown"])
        raw_category = CATEGORIES.get(judgment.get("category"), CATEGORIES["unknown"])
        model_reason = "" if model is automatic else f"。{escape(model['reason'])}"
        evidence += (f"<p>模型原始判断为{raw_relevance} · {raw_category}，"
                     f"核证后为{TIERS[model['tier']]}{model_reason}</p>")
    failure = f'<p class="conflict">{escape(screening["error"])}</p>' if screening["error"] else ""
    choices = "".join(f'<option value="{key}">{label}</option>' for key, label in TIERS.items())
    form = ""
    if version:
        reset = '<button class="quiet compact" name="reset" value="1">恢复自动建议</button>' if revisions else ""
        form = f"""
          <form action="/triage" method="post">
            {token}{hidden("work", paper["id"])}{hidden("version", version)}
            {hidden("filter", selected)}{hidden("scope", "history" if history else "current")}
            <label>阅读建议 <select name="tier">{choices}</select></label>
            <label>理由 <input name="reason" maxlength="1200"></label>
            <button class="quiet compact">保存修订</button>{reset}
          </form>"""
    return f"""
      <div class="recommendation">
        <p><strong>{TIERS[tier]}</strong> · {source} · {escape(reason)}</p>
        {evidence}{failure}
        <details><summary>修订建议</summary>
          {f"<ul>{alternatives}</ul>" if alternatives else ""}
          {form}
        </details>
      </div>"""


def article(paper, paths, selected, token, history, version):
    work_id = paper["id"]
    identifiers = " · ".join(value for value in (
        f'PMID {escape(paper["pmid"])}' if paper["pmid"] else "",
        f'DOI {escape(paper["doi"])}' if paper["doi"] else "",
        f'来源标识 {escape(paper["source_key"])}' if paper["source_key"] and not paper["pmid"]
        and not paper["doi"] else "") if value)
    date_text = escape(paper["date"] or "日期未提供")
    basis = f'（{escape(basis_label(paper["date_basis"]))}）' if paper["date_basis"] else ""
    journal = f' · {escape(paper["journal"])}' if paper["journal"] else ""
    status = paper["decision"]
    buttons = []
    for choice, label in LABELS.items():
        if choice != status or paper["reading_conflict"]:
            text = "恢复待筛" if choice == "pending" else label
            buttons.append(f'<button class="quiet compact" name="decision" value="{choice}">{text}</button>')
    trail = []
    for row in paths:
        run_ids = "、".join(map(str, row["run_ids"]))
        if row["kind"] == "pubmed":
            trail.append(f'PubMed 检索 · {KINDS[row["run_kind"]]} · v{row["version"]} · {window(row)} · 轮次 {run_ids}')
        else:
            seed = row["seed_pmid"] or row["seed_title"]
            trail.append(f'{SOURCES[row["source"]]} · {DIRECTIONS[row["direction"]]} · '
                         f'种子 {escape(str(seed))} · v{row["version"]} · {cited_window(row)} · 轮次 {run_ids}')
    other = ""
    if len(trail) > 1:
        items = "".join(f"<li>{value}</li>" for value in trail[1:])
        other = f'<details><summary>另有 {len(trail) - 1} 条发现路径</summary><ul>{items}</ul></details>'
    badges = []
    if paper["bucket"]:
        badges.append(f'<span class="badge {paper["bucket"]}">{BUCKETS[paper["bucket"]]}</span>')
    elif paths:
        badges.append('<span class="badge">PubMed 回溯</span>')
    sources = sorted({SOURCES[row["source"]] for row in paths if row["kind"] == "citation"})
    for source in sources:
        badges.append(f'<span class="badge source">{escape(source)}</span>')
    conflict = ""
    if paper["identity"] == "review":
        conflict = f'<p class="conflict">身份冲突待核：{escape(paper["identity_note"] or "标识指向不一致")}</p>'
    href = paper["url"]
    if paper["doi"]:
        href = "https://doi.org/" + quote(paper["doi"], safe="/")
    elif paper["pmid"]:
        href = "https://pubmed.ncbi.nlm.nih.gov/" + quote(paper["pmid"], safe="") + "/"
    try:
        valid_link = urlsplit(href).scheme in ("http", "https")
    except ValueError:
        valid_link = False
    title = escape(paper["title"] or "（来源未提供题名）")
    heading = f'<a href="{escape(href)}">{title}</a>' if valid_link else title
    reading_conflict = ""
    if paper["reading_conflict"]:
        choices = "、".join(f'原条目 {row["origin_id"]} {LABELS[row["decision"]]}' for row in paper["reading_events"])
        reading_conflict = f'<p class="conflict">既有阅读决定有冲突，请重新选择。{choices}</p>'
    return f"""
      <li class="paper">
        <div class="paper-copy">
          <h3>{heading}</h3>
          <p class="metadata">{date_text}{basis}{journal} · {identifiers}</p>
          <p class="badges">{"".join(badges)}</p>
          {conflict}
          {recommendation(paper, selected, token, history, version)}
          <p class="path">{trail[0] if trail else "来源路径未记录"}</p>
          {other}
        </div>
        <div class="triage">
          <span class="decision {status}">{LABELS[status]}</span>
          {reading_conflict}
          <form action="/decision" method="post">
            {token}{hidden("work", work_id)}{hidden("filter", selected)}
            {hidden("scope", "history" if history else "current")}
            {"".join(buttons)}
          </form>
        </div>
      </li>
    """


def page(store, selected, csrf, message="", error=False, interval=0, *, history=False,
         model_version=None, offline=False):
    topic, counts, papers, runs, paths, collected = store.view("all", history=history, model_version=model_version)
    seeds = store.seeds() if topic else []
    citation_runs = store.citation_runs()
    token = hidden("csrf", csrf)
    revision = f'v{topic["version"]}' if topic else ""
    version = f'<span class="version">{revision}</span>' if topic and not history else ""
    name = "单主题文献收件箱"
    if history:
        name = "历史累计文献"
    elif topic:
        name = escape(topic["name"])
    active = any(run["state"] in ("queued", "running") for run in runs) or any(
        run["state"] in ("queued", "running") for run in citation_runs)
    start = ""
    if topic and not history and not offline:
        disabled = "disabled" if active else ""
        start = f"""
          <form action="/backfill" method="post">
            {token}{hidden("version", topic["version"])}
            <button class="primary" type="submit" {disabled}>按已保存窗口回溯</button>
          </form>
        """
    citation = ""
    if topic and not history and not offline:
        disabled = "disabled" if active or not seeds else ""
        citation = f"""
          <form action="/citations" method="post">
            {token}{hidden("version", topic["version"])}
            <button class="quiet" type="submit" {disabled}>采集一层引文</button>
          </form>
        """
    alert = ""
    if message:
        alert = f'<p role="status" class="notice {"error" if error else ""}">{escape(message)}</p>'
    filters = []
    tier_counts = Counter(effective_tier(paper) for paper in papers)
    for key, label in FILTERS.items():
        number = len(papers) if key == "all" else tier_counts.get(key, 0) if key in TIERS else counts.get(key, 0)
        current = 'aria-current="page"' if selected == key else ""
        href = escape(inbox_url(key, history=history))
        filters.append(f'<a href="{href}" {current}>{label} <span>{number}</span></a>')
    scopes = []
    for cumulative, label in ((False, f"当前版本 {revision}".strip()), (True, "历史累计")):
        current = 'aria-current="page"' if history == cumulative else ""
        href = escape(inbox_url(history=cumulative))
        scopes.append(f'<a href="{href}" {current}>{label}</a>')
    visible = [p for p in papers if selected in ("all", p["decision"], effective_tier(p))]
    rank = {tier: index for index, tier in enumerate(TIERS)}
    visible.sort(key=lambda paper: rank[effective_tier(paper)])
    rows = "".join(article(p, paths.get(p["id"], ()), selected, token, history,
                           topic["version"] if topic else None) for p in visible)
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
            action = f"{revision} 尚未完成回溯或引文采集，完成后将显示候选文献。"
        else:
            action = f"{revision} 已完成采集，暂无命中文献。"
        inbox = f'<p class="empty">{action}</p>'
    hint = '<p class="scope-hint">汇总各版本命中。发现路径标明检索版本、来源、种子和方向，筛选决定按文献保留。</p>' if history else ""
    heading = "历次命中" if history else "当前版本命中"
    refresh = escape(inbox_url(selected, history=history))
    schedule = f"定时更新每 {interval:,} 秒检查一次，首次回溯完成后启用。" if interval else "定时更新未启用。"
    demo = ""
    if not topic:
        demo = f'<form action="/demo" method="post">{token}<button class="quiet">载入公开示例</button></form>'
    screening = ""
    if topic:
        status = "已配置本机模型，处理中的条目先显示离线题名规则，可刷新查看进度。"
        if not model_version:
            status = "当前未配置本机模型。页面标明已保存的模型判断或离线题名规则。"
        if offline:
            status += " 离线试用已暂停网络采集。"
        retry = ""
        if model_version or any(p["triage"]["error"] for p in papers):
            retry = f"""<form action="/triage-retry" method="post">
                {token}{hidden("version", topic["version"])}{hidden("filter", selected)}
                {hidden("scope", "history" if history else "current")}
                <button class="quiet compact">重试失败的初筛</button>
              </form>"""
        screening = f'<div class="scope-hint">{status} <a href="{refresh}">刷新</a>{retry}</div>'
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
      {start}{citation}
    </header>
    {alert}
    <nav class="scope-nav" aria-label="文献范围">{"".join(scopes)}</nav>
    <div class="workspace">
      <section class="inbox" aria-labelledby="inbox-title">
        <header class="inbox-heading"><h2 id="inbox-title">{heading}</h2><nav aria-label="筛选状态">{"".join(filters)}</nav></header>
        {hint}
        {screening}
        {inbox}
      </section>
      <aside aria-label="配置及采集记录">
        <section class="panel">
          <div class="panel-heading"><h2>当前主题设置</h2>{demo}</div>
          {topic_form(topic, token)}
        </section>
        {seed_panel(topic, seeds, token)}
        <section class="panel">
          <div class="panel-heading"><h2>一层引文采集</h2><a href="{refresh}">刷新</a></div>
          <p class="muted">一次触发 Europe PMC 与 OpenAlex 的参考文献及前向引用。查询固定当前版本、种子和窗口；失败或数据不足会逐组记录。</p>
          {citation_history(citation_runs, token)}
        </section>
        <section class="panel">
          <div class="panel-heading"><h2>PubMed 采集记录</h2><a href="{refresh}">刷新</a></div>
          <p class="muted">{schedule}</p>
          {run_history(runs, token)}
        </section>
      </aside>
    </div>
  </main>
</body>
</html>"""
