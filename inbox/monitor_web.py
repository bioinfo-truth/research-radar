"""Recommendation, subscription and Zotero views for the local inbox."""

from html import escape

from .monitor import Monitor
from .monitor_sources import public_url
from .monitor_windows import journal_window_receipt
from .store import topic_label
from .web import LABELS, hidden, inbox_url, zotero_recorded_status

SOURCE_KIND = {"journal": "期刊", "wechat": "公众号"}
RUN_STATE = {"running": "待完成，可重试", "failed": "失败", "superseded": "已失效", "succeeded": "成功"}
REC_STATE = {"pending": "待复核", "retained": "已保留", "removed": "已移出"}
EVENT = {"retain": "保留", "remove": "移出", "restore": "恢复", "select": "选入"}
RULE_GROUPS = (("core", "核心兴趣"), ("exploratory", "探索兴趣"), ("exclusions", "排除规则"))
WINDOW_GROUPS = (("first", "首次命中"), ("repeat", "此前已命中"), ("unknown", "历史不足"))


def _window_url(day, navigation):
    link = navigation.link("/monitoring/journal-window")
    separator = "&amp;" if navigation.return_url else "?"
    return f"{link}{separator}day={day}"


def _page(title, body, message, error, navigation):
    alert = f'<p role="status" class="notice {"error" if error else ""}">{escape(message)}</p>' if message else ""
    return f"""<!doctype html>
<html lang="zh-Hans"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Research Radar · {title}</title><script src="/theme.js"></script><link rel="stylesheet" href="/style.css"></head>
<body>{navigation.header("相关推荐" if title == "相关推荐" else "监测与配置")}<main class="shell">
<h1>{title}</h1>{alert}{body}</main></body></html>"""


def _sources(sources, kind, navigation):
    entries = []
    for source in sources:
        if source["kind"] != kind:
            continue
        rows = []
        for run in source["runs"]:
            outcome = RUN_STATE[run["state"]]
            if run["state"] == "succeeded" and not run["matched"]:
                outcome += "（零命中）"
            if run["state"] == "superseded":
                winner = run["committed_run_id"]
                outcome += f"（同窗已由 #{winner} 提交）" if winner else "（同窗待重试）"
            detail = f' · {escape(run["error"])}' if run["error"] else ""
            counts = "—"
            if run["checked"] is not None:
                counts = f'{run["checked"]}／{run["matched"]}／{run["reviewed"]}／{run["retained"]}'
                if run["excluded"]:
                    counts += f' · 排除 {run["excluded"]}'
            day = f'[{run["start"]}, {run["end"]}) UTC'
            if kind == "journal":
                day = f'<a href="{_window_url(run["start"], navigation)}">{day}</a>'
            rows.append(f'<li>#{run["id"]} {day} · v{run["profile_version"]}'
                        f' · {outcome}{detail} · {counts}</li>')
        history = (f'<details open><summary>检查回执（检查／命中／人工复核／保留）</summary><ul>'
                   f'{"".join(rows)}</ul></details>') if rows else '<p>未检查</p>'
        boundary = source["watermark"] or "未推进"
        enabled = "" if source["enabled"] else " · 已暂停"
        entries.append(f'<li><h3>{escape(source["name"])}</h3>'
                       f'<p>{escape(source["locator"])}{enabled} · 水位 {boundary}</p>{history}</li>')
    return f'<ul>{"".join(entries)}</ul>' if entries else '<p>暂无登记来源。</p>'


def _profile_rules(profile):
    groups = []
    for key, label in RULE_GROUPS:
        rules = (profile["exclusions"] if key == "exclusions" else
                 [rule for rule in profile["rules"] if rule.get("category", "core") == key])
        rows = "".join(f'<li>{escape(rule["reason"])} · {escape(" + ".join(rule["all"]))}</li>' for rule in rules)
        groups.append(f'<h3>{label}</h3><ul>{rows}</ul>' if rows else f'<p>{label} · 无</p>')
    return "".join(groups)


def _assessment_reason(item):
    reason = item["reason"]
    exclusion = item["exclusion_reason"]
    if exclusion:
        return f'已排除 · {exclusion}' + (f' · 同时命中 {reason}' if reason else "")
    return f'命中 · {reason}' if reason else '未命中'


def _assessment_line(item):
    name = item["name"] if item["name"] is not None else f'{item["source_id"]}（历史来源名称未知）'
    title = item["title"]
    title = "历史题名未知" if title is None else title or "（来源未提供题名）"
    return f'{escape(title)} · {escape(name)} · {escape(_assessment_reason(item))}'


def _priority_reason(evidence):
    (left_field, left), (right_field, right) = evidence["terms"]
    labels = {"title": "题名", "summary": "摘要"}
    if evidence["title_only"]:
        detail = f'仅题名（缺摘要）提及「{escape(left)}」与「{escape(right)}」'
    elif left_field == right_field:
        detail = f'{labels[left_field]}提及「{escape(left)}」与「{escape(right)}」'
    else:
        detail = f'{labels[left_field]}提及「{escape(left)}」，{labels[right_field]}提及「{escape(right)}」'
    source = escape(evidence["source"])
    if evidence["url"]:
        source = f'<a href="{escape(evidence["url"])}">{source}</a>'
    return f'<p>{escape(evidence["topic"])} · {source} · {detail}。</p>'


def _publication_dates(payload):
    online, printed = payload.get("online_date"), payload.get("print_date")
    return ([f"在线发表 {online}" if online else "", f"卷期出版 {printed}" if printed else ""]
            if online or printed else [f'发表日期 {payload["date"]}' if payload.get("date") else ""])


def _recommendation(rec, topics, csrf, action_url):
    fields = (hidden("csrf", csrf) + hidden("recommendation", rec["id"])
              + hidden("profile", rec["profile_version"])
              + hidden("assessment", rec["assessment_token"])
              + hidden("event", rec["events"][-1]["id"] if rec["events"] else 0))
    first = rec["first"]
    published = first["payload"]
    # Prefer a citation with assigned issue metadata when several journals index the same DOI.
    if rec["work_id"] is not None:
        citation_source = max(rec["items"], key=lambda item: (
            bool(item["payload"].get("print_date")), bool(item["payload"].get("volume")),
            bool(item["payload"].get("issue")), bool(item["reason"] and not item["exclusion_reason"]),
            item["id"] == first["id"]))
        published = citation_source["payload"]
    name = escape(published["title"] or "（来源未提供题名）")
    href = published["url"]
    title = f'<a href="{escape(href)}">{name}</a>' if href else name
    citation = " · ".join(escape(value) for value in (
        published.get("doi"), *_publication_dates(published),
        f'卷 {published["volume"]}' if published.get("volume") else "",
        f'期 {published["issue"]}' if published.get("issue") else "",
    ) if value)
    if rec["state"] == "removed":
        actions = '<button name="action" value="restore" class="quiet">恢复推荐</button>'
    else:
        retain = ('<button name="action" value="retain" class="quiet">保留推荐</button>'
                  if rec["state"] == "pending" else "")
        actions = f'{retain}<button name="action" value="remove" class="quiet">移出推荐</button>'
    topic_rows = []
    if rec["work_id"] is not None:
        for topic_id, topic in topics.items():
            membership = rec["memberships"].get(topic_id)
            status = ""
            if membership:
                url = escape(inbox_url(history=True, topic_id=topic_id)) + f'#work-{rec["work_id"]}'
                state = "决定待核" if membership["reading_conflict"] else LABELS[membership["decision"]]
                status = f' <a href="{url}">查看课题 · {state}</a>'
            select = ""
            if (rec["state"] != "removed" and rec["work_identity"] == "resolved" and
                    (not membership or membership["selected_at"] is None)):
                select = (f'<form action="{action_url}" method="post">{fields}'
                          f'{hidden("action", "select")}{hidden("topic", topic_id)}'
                          f'<button class="quiet compact">选入 {escape(topic)}</button></form>')
            topic_rows.append(f'<li>{escape(topic)}{status}{select}</li>')
    identity = '<p class="conflict">书目标识待核。</p>' if rec["work_identity"] == "review" else ""
    reasons = "".join(f'<li>{_assessment_line(item)}</li>' for item in rec["items"] if item["reason"] is not None)
    history_rows = "".join(f'<li>v{item["profile_version"]} · {_assessment_line(item)}</li>' for item in rec["history"])
    history = f'<details><summary>历版画像依据</summary><ul>{history_rows}</ul></details>' if history_rows else ""
    audit = "".join(f'<li>{event["created_at"]} UTC · {EVENT[event["action"]]}'
                    f' {escape(topics.get(event["topic_id"], ""))}</li>' for event in rec["events"])
    audit = f'<details><summary>操作历史</summary><ul>{audit}</ul></details>' if audit else ""
    observation = rec["first_observation"]
    received = f'{observation["received_at"]} UTC' if observation["received_at"] else "接收时间未知"
    source_id = observation["source_id"]
    source = observation["name"] or f"{source_id}（历史名称未知）"
    match = rec["first_match"]
    match_name = match["source_name"] if match and match["source_name"] else f'{first["source_id"]}（历史名称未知）'
    window = rec["first_match_window"]
    if window:
        origin = f'订阅窗口 [{window["start"]}, {window["end"]})'
    elif rec["first_match_origin"] == "profile":
        origin = "画像重评"
    else:
        origin = "触发途径未知"
    match_title = f' · {escape(match["title"])}' if match and match["title"] else ""
    found = (" · 已有主题或引文发现路径" if rec["topic_discovered"] else
             " · 本库仅有订阅发现路径") if rec["work_id"] is not None else ""
    evidence = "".join(_priority_reason(reason) for reason in rec["topic_priority"])
    if (not evidence and published["kind"] == "paper" and published["title"] and
            not any((item["payload"].get("summary") or "").strip() for item in rec["items"])):
        evidence = '<p>仅题名（缺摘要）</p>'
    return f"""<li class="paper" id="recommendation-{rec['id']}"><div class="paper-copy">
<h3>{title}</h3><p class="metadata">{SOURCE_KIND[first['kind']]} · {REC_STATE[rec['state']]}{found}</p>
<p class="metadata">{citation}</p>{evidence}
<p>首次订阅接收 {received} · {escape(source)}</p>
<p>首次命中 {rec['first_found_at']} UTC · {escape(match_name)} · 画像 v{rec['first_profile']}</p>
<p>{escape(rec['first_reason'])} · {escape(origin)}{match_title}</p>{identity}
<details><summary>当前画像 v{rec['profile_version']} · 来源和依据</summary><ul>{reasons}</ul></details>
{history}
<form action="{action_url}" method="post">{fields}{actions}</form>
{f'<ul>{"".join(topic_rows)}</ul>' if topic_rows else ''}{audit}</div></li>"""


def recommendations_page(store, csrf, message="", error=False, *, navigation):
    monitor = Monitor(store)
    status, recs, topics, exclusions, audit = monitor.recommendation_page_data()
    profile = status["profile"]
    if profile:
        info = f'<p>{escape(profile["name"])} · v{profile["version"]}</p>{_profile_rules(profile)}'
    else:
        info = '<p>尚未登记画像。</p>'
    versions = "".join(f'<details><summary>v{old["version"]} · {escape(old["name"])}</summary>'
                       f'{_profile_rules(old)}</details>' for old in status["profile_history"])
    if versions:
        info += f'<details><summary>画像历史</summary>{versions}</details>'
    excluded_rows = "".join(f'<li>{_assessment_line(item)}</li>' for item in exclusions)
    excluded = (f'<details><summary>当前画像排除记录（最多 20 条）</summary><ul>{excluded_rows}</ul></details>'
                if excluded_rows else "")
    evaluations = "".join(f'<li>v{item["profile_version"]} · {_assessment_line(item)}</li>' for item in audit)
    history = (f'<details><summary>历史命中与排除（最多 20 条）</summary><ul>{evaluations}</ul></details>'
               if evaluations else "")
    visible = [rec for rec in recs if rec["state"] != "removed" and rec["matched"]]
    action_url = navigation.link("/recommendation-action")
    priority = "".join(_recommendation(rec, topics, csrf, action_url) for rec in visible if rec["topic_priority"])
    ordinary = "".join(_recommendation(rec, topics, csrf, action_url) for rec in visible if not rec["topic_priority"])
    reviewed = "".join(_recommendation(rec, topics, csrf, action_url) for rec in recs if rec["state"] != "removed" and not rec["matched"])
    hidden_recs = "".join(_recommendation(rec, topics, csrf, action_url) for rec in recs if rec["state"] == "removed")
    rows = f'<h2>课题优先</h2><ul class="paper-list">{priority}</ul>' if priority else ""
    if ordinary:
        rows += f'<h2>其他候选</h2><ul class="paper-list">{ordinary}</ul>'
    if not rows:
        rows = '<p class="empty">暂无推荐。</p>'
    previous = (f'<details><summary>当前未推荐的人工记录</summary><ul class="paper-list">{reviewed}</ul></details>'
                if reviewed else "")
    removed = (f'<details><summary>已移出推荐</summary><ul class="paper-list">{hidden_recs}</ul></details>'
               if hidden_recs else "")
    body = f"""<p><a href="{navigation.link("/monitoring")}#journal-windows">期刊窗口回执</a></p>
<section aria-label="推荐内容">{rows}{previous}{removed}</section>
<section class="panel"><h2>研究画像</h2>{info}{excluded}{history}</section>
<section class="panel"><h2>公众号来源</h2>{_sources(status['sources'], 'wechat', navigation)}</section>"""
    return _page("相关推荐", body, message, error, navigation)


def monitoring_page(store, navigation):
    sources = Monitor(store).status()["sources"]
    days = sorted({run["start"] for source in sources if source["kind"] == "journal"
                   for run in source["runs"]}, reverse=True)[:12]
    windows = " · ".join(f'<a href="{_window_url(day, navigation)}">{day} UTC</a>' for day in days)
    body = f"""
<nav class="scope-nav" aria-label="监测与配置入口">
<a href="#journal-windows">期刊窗口回执</a><a href="#journals">期刊列表</a><a href="{navigation.link("/monitoring/zotero")}">Zotero 后台</a></nav>
<section id="journal-windows" class="panel"><h2>期刊窗口回执</h2><p>{windows or '尚无期刊窗口回执。'}</p></section>
<section id="journals" class="panel"><h2>期刊列表</h2>{_sources(sources, "journal", navigation)}</section>"""
    return _page("监测与配置", body, "", False, navigation)


def _window_source(source, day):
    attempts = source["attempts"]
    successful = [run for run in attempts if run["state"] == "succeeded"]
    run = successful[0] if successful else attempts[-1] if attempts else None
    name = (run["source_name"] or f'{source["id"]}（历史名称未知）') if run else source["name"]
    if source["complete"]:
        state = f'成功 · 检查 {run["checked"]} · 命中 {run["matched"]}' if run["matched"] else '成功 · 零命中'
    elif successful:
        state = '成功回执存档不全或重叠'
    elif run:
        state = '读取或提交失败' if run["state"] == "failed" else RUN_STATE[run["state"]]
        if run["error"]:
            state += f' · {run["error"]}'
    else:
        state = '暂无检查回执'
    gaps = "、".join(f'[{start}, {end})' for start, end in source["prior_gaps"])
    history = (f'此前应覆盖 [{source["initial_start"]}, {day}) UTC' if source["initial_start"] < day
               else f'本窗开始订阅（{day} UTC）')
    if gaps:
        history += f' · 缺少完整回执 {gaps}'
    return f'<li>{escape(name)} · {escape(state)}<br>{escape(history)}</li>'


def _window_hit(hit):
    payload = hit["payload"]
    title = hit["assessed_title"] if hit["assessed_title"] is not None else payload.get("title")
    title = escape(title or "历史题名未提供")
    try:
        href = public_url(payload.get("url"))
    except ValueError:
        href = ""
    if href:
        title = f'<a href="{escape(href)}">{title}</a>'
    source = hit["source_name"] or f'{hit["source_id"]}（历史名称未知）'
    dates = ' · '.join(value for value in _publication_dates(payload) if value) or '发表日期未提供'
    ids = []
    if payload.get("doi"):
        ids.append(f'DOI {payload["doi"]}')
    if payload.get("pmid"):
        ids.append(f'PMID {payload["pmid"]}')
    metadata = ' · '.join((source, dates, *ids, f'画像 v{hit["profile_version"]}', hit["reason"]))
    return f'<li>{title}<br>{escape(metadata)}</li>'


def _window_paper(paper):
    work_id = paper["work_id"]
    doi, pmid = paper["doi"], paper["pmid"]
    identity = ' · '.join(value for value in (f'DOI {doi}' if doi else '', f'PMID {pmid}' if pmid else '') if value)
    decisions = []
    for item in paper["decisions"]:
        topic = item["topic_id"]
        name = item["name"] or topic_label(topic)
        decision = '决定待核' if item["reading_conflict"] else LABELS[item["decision"]]
        link = escape(inbox_url(history=True, topic_id=topic)) + f'#work-{work_id}'
        decisions.append(f'<li><a href="{link}">{escape(name)} · {decision}</a></li>')
    actions = ''.join(f'<li>{escape(event["created_at"])} UTC · {EVENT[event["action"]]}'
                      f'{" " + escape(topic_label(event["topic_id"])) if event["topic_id"] is not None else ""}</li>'
                      for event in paper["events"])
    audit = f'<details><summary>推荐操作历史</summary><ul>{actions}</ul></details>' if actions else ''
    decision_list = f'<ul>{"".join(decisions)}</ul>' if decisions else ''
    return (f'<li class="paper" id="window-work-{work_id}"><div class="paper-copy"><h3>{escape(identity)}</h3>'
            f'<p>推荐{REC_STATE[paper["state"]]} · 最早可证命中窗口 {paper["earliest"]} UTC</p>'
            f'<ul>{"".join(map(_window_hit, paper["hits"]))}</ul>{decision_list}{audit}</div></li>')


def journal_window_page(store, day, navigation):
    report = journal_window_receipt(store, day)
    sources = report["sources"]
    groups = report["groups"]
    unique = sum(map(len, groups.values()))
    has_success = any(run["state"] == "succeeded" for source in sources for run in source["attempts"])
    if sources and all(source["complete"] for source in sources) and not report["unresolved"]:
        status = f'成功 · 唯一命中文献 {unique} 篇' if unique else '成功 · 零命中'
    elif has_success:
        status = f'窗口数据不全 · 已核实唯一命中文献 {unique} 篇'
    else:
        status = '本窗暂无成功回执'
    nav, details = [], []
    for key, label in WINDOW_GROUPS if has_success else ():
        papers = groups[key]
        nav.append(f'<a href="#{key}">{label} <span>{len(papers)}</span></a>')
        rows = ''.join(map(_window_paper, papers))
        content = f'<ul class="paper-list">{rows}</ul>' if rows else '<p>本组暂无可确认文献。</p>'
        details.append(f'<section class="panel" id="{key}"><h2>{label}</h2>{content}</section>')
    if report["unresolved"]:
        rows = ''.join(map(_window_hit, report["unresolved"]))
        details.append(f'<section class="panel"><h2>书目标识待核（来源记录 {len(report["unresolved"])} 条）</h2>'
                       f'<p>这些记录的书目身份尚未确认，未计入唯一篇数。</p><ul>{rows}</ul></section>')
    if report["prior_unresolved"]:
        gaps = '、'.join(f'{source_id} 自 {start} UTC 起' for source_id, start in report["prior_unresolved"].items())
        history_note = f'<p>此前存在身份无法核实的命中记录 · {escape(gaps)}。</p>'
    else:
        history_note = ''
    source_rows = ''.join(_window_source(source, day) for source in sources)
    links = f'<nav class="scope-nav" aria-label="窗口命中分组">{"".join(nav)}</nav>' if nav else ''
    body = f"""<p><a href="{navigation.link("/monitoring")}#journal-windows">返回期刊窗口回执</a></p>
<p>[{day}, {report['end']}) UTC · {status}</p>
<p>各刊成功采集、符合当轮画像且未排除的书目按身份合并。首次命中按订阅起始以来的采集窗口计算。
能查到此前命中证据的文献计为此前已命中。此前覆盖不足且无法确认的文献列在历史不足组。</p>
{links}
<section class="panel"><h2>各刊回执与历史覆盖</h2><ul>{source_rows}</ul>{history_note}</section>
{''.join(details)}"""
    return _page("期刊窗口回执", body, "", False, navigation)


def zotero_page(store, library, navigation):
    entries = []
    for paper in store.zotero_inclusions(library):
        labels = []
        for topic_id, name, conflict in paper["topics"]:
            label = topic_label(topic_id)
            if name and name != label:
                label += f" · {name}"
            labels.append(escape(label) + ("（决定待核）" if conflict else ""))
        topics = "、".join(labels)
        entries.append(f"""<li class="paper"><div class="paper-copy">
<h3>{escape(paper["title"] or "未提供题名")}</h3>
<p class="metadata">收录课题 · {topics}</p>{zotero_recorded_status(paper, library)}</div></li>""")
    listing = f'<ul class="paper-list">{"".join(entries)}</ul>' if entries else "<p>暂无收录论文。</p>"
    return _page("Zotero 后台", f'<section class="panel"><h2>已收录论文</h2>{listing}</section>', "", False, navigation)
