"""Server-rendered, scope-checked weekly history and individual receipts."""
from datetime import UTC, date, datetime
from html import escape
from urllib.parse import urlencode

from .analysis import canonical
from .today_web import CHANNELS, DECISIONS, STATUS
from .triage import TIERS
from .web import assistant_panel
from .weekly import DAY, history, monday

KINDS = {"baseline": "基线", "later": "新增引用", "unknown": "证据不足"}
CHECKS = {"baseline": "基线", "changed": "差异", "unchanged": "无变化", "running": "检查中",
          "read_failed": "读取失败", "missing_fields": "证据不足", "superseded": "已取代"}


def decision(item):
    return "决定冲突" if item["reading_conflict"] else DECISIONS[item["decision"]]


def pending(item):
    reasons = []
    if item["identity"] != "resolved":
        reasons.append("身份未定")
    if not item["observed"]:
        reasons.append("入题时间未知")
    if not item["date"]:
        reasons.append("发表时间未知")
    if item["tier"] == "review" or item["reading_conflict"]:
        reasons.append("初筛或决定待核")
    if any(r["kind"] == "unknown" for r in item["relations"]):
        reasons.append("引用证据不足")
    return " · ".join(reasons)


def evidence(item):
    lines = []
    for path in item["paths"]:
        label = CHANNELS[path["kind"]]
        if path["run_id"]:
            label += f' #{path["run_id"]}'
        if path["kind"] == "citation":
            label += f' · {path["source"]}/{path["direction"]} · 种子 #{path["seed_id"]}'
        if path["kind"] == "journal":
            label += f' · {path["source"]} v{path["profile"]} · 窗口 {path["start"]} · 条目 #{path["item"]}'
        lines.append(f'<li>{escape(label)} · {escape(path["observed"] or "时间未知")}</li>')
    for r in item["relations"]:
        lines.append(f'<li>{KINDS[r["kind"]]} · 种子 {escape(r["seed"])} · 首见 '
                     f'{escape(r["first_seen"] or "未知")} · 回执 {r["event_run"] or "待核"}</li>')
    auto = item["automatic"]
    revisions = "".join(f'<p>人工修订 #{r["id"]} · v{r["version"]} · {TIERS[r["tier"]]} · '
                        f'{escape(r["reason"])}</p>' for r in item["revisions"])
    return f"""<section id="receipt"><h2>#{item['id']} · {escape(item['title'])}</h2>
    <b>{decision(item)} · {TIERS[item['tier']]}</b>
    <p>发表 {escape(item['date'] or '未知')} {escape(item['date_basis'])} · 首次入题 {escape(item['observed'] or '未知')}</p>
    <p>初筛 {escape(auto['engine'])} · {TIERS[auto['tier']]} · {escape(auto['reason'])}</p>
    {revisions}<p>{pending(item)}</p><h3>发现回执 · UTC</h3><ul>{''.join(lines)}</ul></section>"""


def changes(previous, report):
    if not previous:
        return "首版" if report["revision"] == 1 else "前版不可用"
    old, new = previous["papers"], report["papers"]
    result = []
    for work in sorted(old.keys() | new.keys(), key=int):
        if work in previous["aliases"] and previous["aliases"][work] in new and work not in new:
            result.append(f'#{work} 已归并至 #{previous["aliases"][work]}')
        elif work not in old or work not in new:
            result.append(f"#{work} " + ("加入" if work in new else "移出"))
        elif old[work] != new[work]:
            before, after = decision(old[work]), decision(new[work])
            details = [f"{before} → {after}"] if before != after else []
            for field, label in (("revisions", "人工修订"), ("automatic", "初筛更新"), ("paths", "发现回执更新"),
                                 ("relations", "引用依据更新"), ("observed", "入题时间更正")):
                if old[work][field] != new[work][field]:
                    details.append(label)
            result.append(f"#{work} " + "、".join(details or ["题录更新"]))
    for key, label in (("coverage", "来源覆盖"), ("standards", "标准回执"), ("version", "课题版本"),
                       ("through", "统计窗口"), ("closed", "周界状态")):
        if previous[key] != report[key]:
            result.append(label + "更新")
    return f'对比 v{previous["revision"]} · ' + ("，".join(result) or "内容相同")


def standard_section(report):
    rows = []
    total = 0
    for source in report["standards"]:
        latest = STATUS.get(source["status"], "未知")
        lines = []
        for check in source["checks"]:
            total += check["change"]
            detail = ""
            if check["after"]:
                detail = f'<p>{escape(canonical(check["before"]))} → {escape(canonical(check["after"]))}</p>'
            state = CHECKS[check["state"]]
            if check["change"]:
                state = "首次差异"
            elif state == "差异" and check["stamp"]:
                state = "已有差异，未重复计入"
            lines.append(f'<details><summary>#{check["id"]} · {state} · '
                         f'{escape(check["stamp"] or "时间未知，未计入")} · {check["mode"]}</summary>'
                         f'{detail}SHA-256 {escape(check["raw_sha256"] or "无")}</details>')
        rows.append(f'<h3><a href="{source["path"]}?topic={report["topic"]}">{escape(source["source"])}</a> · 最近尝试 {latest}</h3>'
                    + "".join(lines))
    return f'<section><h2>公共标准 · 已核实变化 {total}</h2><p>按首次差异检查完成时间，回放仅供验证。</p>{"".join(rows)}</section>'


def render(report, previous, link, work):
    papers = report["papers"]
    if work is not None and work not in papers:
        raise ValueError
    groups = {"首次入题": [], "新增引用": [], "待核候选": []}
    unique = set()
    for key in sorted(papers, key=lambda k: (list(TIERS).index(papers[k]["tier"]), int(k))):
        item = papers[key]
        reasons = pending(item)
        row = (f'<a href="{link(revision=report["revision"], work=key)}#receipt">#{key} '
               f'{escape(item["title"] or "题名未知")}</a><p>{TIERS[item["tier"]]} · {decision(item)}</p>')
        if item["new"]:
            groups["首次入题"].append(row)
            unique.add(key)
        if any(r["kind"] == "later" for r in item["relations"]):
            groups["新增引用"].append(row)
            unique.add(key)
        if reasons:
            groups["待核候选"].append(row + f'<p>{reasons}</p>')
    panels = "".join(f'<section><h2>{name} · {len(items)}</h2><ul>'
                     + "".join(f"<li>{item}</li>" for item in items) + "</ul></section>"
                     for name, items in groups.items())
    receipts = "".join(f'<details><summary>{escape(title)}</summary><ul>'
                       + "".join(f"<li>{escape(line)}</li>" for line in lines) + "</ul></details>"
                       for title, lines in report["coverage"])
    merged = "".join(f"<p>当前归并依据 · 原文献 #{old} → #{target}，原版按当时编号统计</p>"
                     for old, target in report["aliases"].items())
    partial = "本周未结束 · " if not report["closed"] else ""
    return f"""<section><h2>{escape(report['name'])} · 课题 v{report['version']} / 周报 v{report['revision']}</h2>
    <p>{partial}快照截至 {report['cutoff'][:19].replace('T', ' ')} UTC</p><p>输入 <code>{report['input_id']}</code></p>
    <p>{changes(previous, report)}</p>{merged}</section>
    <h2>新增文献与新增引用合并 · {len(unique)} 篇</h2>
    <p>按文献去重，栏目可重叠。引用按既有基线后的正向首见，待核含无法归周的材料。计数仅限已知证据，缺窗不能推断零新增。</p>
    <div class="panels">{panels}</div>{evidence(papers[work]) if work else ''}
    <section><h2>来源覆盖与运行回执</h2><p>检索与期刊按 UTC 日期窗口，截止日含当日。引文按任务完成时间。</p>
    {receipts}</section>{standard_section(report)}"""


def page(store, navigation, params):
    if any(len(params[k]) != 1 for k in params.keys() & {"topic", "week", "revision", "work"}):
        raise ValueError
    today = datetime.now(UTC).date()
    week = monday(date.fromisoformat(params.get("week", [str(today)])[0]))
    if week > today or week.year < 2:
        raise ValueError
    names, reports = history(store, week)

    def link(**query):
        return "/weekly?" + escape(urlencode(dict(topic=store.topic_id, week=week, **query)))

    options = "".join(f'<option value="{k}"{" selected" if k == store.topic_id else ""}>{escape(v)}</option>'
                      for k, v in names.items())
    selected = params.get("revision", [str(reports[-1]["revision"]) if reports else None])[0]
    work = params.get("work", [None])[0]
    body = "本周暂无可见周报。请选其他周，或由管理员离线生成。"
    links = []
    if reports or selected or work:
        body = None
        for index, report in enumerate(reports):
            active = ""
            if str(report["revision"]) == selected:
                active = ' aria-current="page"'
                body = assistant_panel(store.topic_id, week, report["revision"]) + render(report, reports[index-1] if index else None, link, work)
            links.append(f'<a href="{link(revision=report["revision"])}"{active}>v{report["revision"]}</a>')
        if body is None:
            raise ValueError
    return f"""<!doctype html><html lang="zh-Hans"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>课题周报 · Research Radar</title><script src="/theme.js"></script>
    <link rel="stylesheet" href="/style.css"></head><body>{navigation.header("课题周报")}
    <main class="shell today weekly"><h1>课题周报</h1>
    <form><label>课题 <select name="topic">{options}</select></label>
    <label>周内日期 <input type="date" name="week" value="{week}" max="{today}"></label><button>查看</button></form>
    <p>UTC [{week} 00:00, {week + DAY * 7} 00:00)</p>
    <nav aria-label="历史版本">历史版本 {"".join(links)}</nav>
    {body}</main></body></html>"""
