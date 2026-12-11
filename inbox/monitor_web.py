"""Separate recommendation and subscription views for the local inbox."""

from html import escape

from .monitor import Monitor
from .web import LABELS, hidden, inbox_url

SOURCE_KIND = {"journal": "期刊", "wechat": "公众号"}
RUN_STATE = {"running": "待完成，可重试", "failed": "失败", "superseded": "已失效", "succeeded": "成功"}
REC_STATE = {"pending": "待复核", "retained": "已保留", "removed": "已移出"}
EVENT = {"retain": "保留", "remove": "移出", "restore": "恢复", "select": "选入"}
RULE_GROUPS = (("core", "核心兴趣"), ("exploratory", "探索兴趣"), ("exclusions", "排除规则"))


def _page(title, body, message, error):
    alert = f'<p role="status" class="notice {"error" if error else ""}">{escape(message)}</p>' if message else ""
    return f"""<!doctype html>
<html lang="zh-Hans"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Research Radar · {title}</title><link rel="stylesheet" href="/style.css"></head>
<body><main class="shell"><nav class="scope-nav" aria-label="收件箱入口">
<a href="/">主题总览</a><a href="/recommendations">相关推荐</a><a href="/monitoring">监测与配置</a></nav>
<h1>{title}</h1>{alert}{body}</main></body></html>"""


def _sources(sources, kind):
    entries = []
    for source in sources:
        if source["kind"] != kind:
            continue
        rows = []
        for run in source["runs"]:
            outcome = RUN_STATE[run["state"]]
            if run["state"] == "succeeded" and not run["matched"]:
                outcome += "（零命中）"
            detail = f' · {escape(run["error"])}' if run["error"] else ""
            counts = "—"
            if run["checked"] is not None:
                counts = f'{run["checked"]}／{run["matched"]}／{run["reviewed"]}／{run["retained"]}'
                if run["excluded"]:
                    counts += f' · 排除 {run["excluded"]}'
            rows.append(f'<li>#{run["id"]} [{run["start"]}, {run["end"]}) UTC · v{run["profile_version"]}'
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


def _recommendation(rec, topics, csrf):
    fields = (hidden("csrf", csrf) + hidden("recommendation", rec["id"])
              + hidden("profile", rec["profile_version"])
              + hidden("event", rec["events"][-1]["id"] if rec["events"] else 0))
    first = rec["first"]
    published = first["payload"]
    # Prefer a citation with assigned issue metadata when several journals index the same DOI.
    if rec["work_id"] is not None:
        published = max((item["payload"] for item in rec["items"]),
                        key=lambda record: (record.get("stage") == "issue",
                                            bool(record.get("volume")), bool(record.get("issue"))))
    name = escape(published["title"] or "（来源未提供题名）")
    href = published["url"]
    title = f'<a href="{escape(href)}">{name}</a>' if href else name
    citation = " · ".join(escape(value) for value in (
        published.get("doi"), published.get("date"),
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
                select = (f'<form action="/recommendation-action" method="post">{fields}'
                          f'{hidden("action", "select")}{hidden("topic", topic_id)}'
                          f'<button class="quiet compact">选入 {escape(topic)}</button></form>')
            topic_rows.append(f'<li>{escape(topic)}{status}{select}</li>')
    identity = '<p class="conflict">书目标识待核。</p>' if rec["work_identity"] == "review" else ""
    reasons = "".join(f'<li>{escape(item["name"])} · {escape(_assessment_reason(item))}</li>' for item in rec["items"])
    history_rows = "".join(f'<li>v{item["profile_version"]} · {escape(item["name"])} · '
                           f'{escape(_assessment_reason(item))}</li>' for item in rec["history"])
    history = f'<details><summary>历版画像依据</summary><ul>{history_rows}</ul></details>' if history_rows else ""
    audit = "".join(f'<li>{event["created_at"]} UTC · {EVENT[event["action"]]}'
                    f' {escape(topics.get(event["topic_id"], ""))}</li>' for event in rec["events"])
    audit = f'<details><summary>操作历史</summary><ul>{audit}</ul></details>' if audit else ""
    found = (" · 已有主题或引文发现路径" if rec["topic_discovered"] else
             " · 本库仅有订阅发现路径") if rec["work_id"] is not None else ""
    return f"""<li class="paper" id="recommendation-{rec['id']}"><div class="paper-copy">
<h3>{title}</h3><p class="metadata">{SOURCE_KIND[first['kind']]} · {REC_STATE[rec['state']]}{found}</p>
<p class="metadata">{citation}</p>
<p>首次订阅发现 {rec['first_found_at']} UTC · {escape(first['name'])} · 画像 v{rec['first_profile']}</p>
<p>{escape(rec['first_reason'])}</p>{identity}
<details><summary>当前画像 v{rec['profile_version']} · 来源和依据</summary><ul>{reasons}</ul></details>
{history}
<form action="/recommendation-action" method="post">{fields}{actions}</form>
{f'<ul>{"".join(topic_rows)}</ul>' if topic_rows else ''}{audit}</div></li>"""


def recommendations_page(store, csrf, message="", error=False):
    monitor = Monitor(store)
    status = monitor.status()
    profile = status["profile"]
    if profile:
        info = f'<p>{escape(profile["name"])} · v{profile["version"]}</p>{_profile_rules(profile)}'
    else:
        info = '<p>尚未登记画像。</p>'
    versions = "".join(f'<details><summary>v{old["version"]} · {escape(old["name"])}</summary>'
                       f'{_profile_rules(old)}</details>' for old in status["profile_history"])
    if versions:
        info += f'<details><summary>画像历史</summary>{versions}</details>'
    exclusions = monitor.assessments(version=profile["version"], excluded_only=True)["items"][:20] if profile else []
    excluded_rows = "".join(f'<li>{escape(item["title"] or "（来源未提供题名）")} · {escape(item["name"])}'
                            f' · {escape(_assessment_reason(item))}</li>' for item in exclusions)
    excluded = (f'<details><summary>当前画像排除记录（最多 20 条）</summary><ul>{excluded_rows}</ul></details>'
                if excluded_rows else "")
    recs, topics = monitor.recommendations()
    visible = "".join(_recommendation(rec, topics, csrf) for rec in recs if rec["state"] != "removed" and rec["matched"])
    reviewed = "".join(_recommendation(rec, topics, csrf) for rec in recs if rec["state"] != "removed" and not rec["matched"])
    hidden_recs = "".join(_recommendation(rec, topics, csrf) for rec in recs if rec["state"] == "removed")
    rows = f'<ul class="paper-list">{visible}</ul>' if visible else '<p>暂无推荐。</p>'
    previous = (f'<details><summary>当前未推荐的人工记录</summary><ul class="paper-list">{reviewed}</ul></details>'
                if reviewed else "")
    removed = (f'<details><summary>已移出推荐</summary><ul class="paper-list">{hidden_recs}</ul></details>'
               if hidden_recs else "")
    body = f"""<section class="panel"><h2>研究画像</h2>{info}{excluded}</section>
<section class="panel"><h2>公众号来源</h2>{_sources(status['sources'], 'wechat')}</section>
<section aria-label="推荐内容">{rows}{previous}{removed}</section>"""
    return _page("相关推荐", body, message, error)


def monitoring_page(store):
    body = f'<section class="panel"><h2>期刊列表</h2>{_sources(Monitor(store).status()["sources"], "journal")}</section>'
    return _page("监测与配置", body, "", False)
