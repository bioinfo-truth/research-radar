"""Server-rendered daily discovery and evidence drill-down."""
from datetime import UTC, date, datetime
from html import escape
from urllib.parse import urlencode

from .today import DAY, snapshot
from .web import inbox_url

CHANNELS = {"search": "主题检索", "citation": "引文追踪", "journal": "期刊订阅", "selection": "推荐选入"}
FUNNEL = {"new": "首次入题", "reviewed": "已处理", "included": "已收录"}
LABELS = {**FUNNEL, **CHANNELS, "exclusive": "M9 期刊独有", "unknown": "入题时间未知"}
DECISIONS = {"included": "收录", "skipped": "略过", "pending": "待处理"}
STATUS = {"never_run": "未运行", "success": "成功", "partial": "部分成功", "failed": "失败",
          "queued": "排队中", "running": "运行中", "incomplete": "未完成", "truncated": "截断"}
TASK = {"topic": "主题检索", "manual": "手动引文", "tracking": "定期追踪", "journal": "期刊订阅",
        "citation": "引文合计"}


def task_line(name, task, reader):
    def stamp(item):
        if not item:
            return "无记录"
        return f'#{item["id"]} · {item.get("finished_at") or item.get("started_at") or "时间未知"}'

    latest = task["latest_attempt"] or {}
    state = STATUS.get(task["status"], "未知")
    if state == "成功" and not reader:
        key = "matched" if task["task"] == "journal" else "new_count"
        if latest.get(key) is not None:
            state += (" · 命中 " if key == "matched" else " · 新增 ") + str(latest[key])
    if task["overdue"]:
        state += " · 逾期 " + task["next_due"]
    source = task["source"] or "未配置"
    reason = task["reason"] or ""
    return f"""<li><strong>{escape(name)} · {TASK[task['task']]} / {escape(source)}</strong>
    <b>{escape(state)}</b><br>最近尝试 {escape(stamp(latest))} {escape(reason)}
    · 最近成功 {escape(stamp(task['last_success']))}</li>"""


def radar(paths, sweep):
    active = {kind for kind, _, _ in paths}
    points = [(109, 29), (180, 151), (38, 151)]
    marks = []
    for kind, (x, y) in zip(("search", "citation", "journal"), points, strict=True):
        label = CHANNELS[kind]
        color = "var(--accent)" if kind in active else "var(--edge)"
        marks.append(f'<path d="M109 107L{x} {y}" stroke="{color}" stroke-width="3"/>'
                     f'<circle cx="{x}" cy="{y}" r="6" fill="{color}"/>'
                     f'<text x="{x}" y="{y+22}" text-anchor="middle" fill="var(--ink)">{label}</text>')
    beam = '<path class="sweep" d="M109 107V14" stroke="var(--accent)" stroke-width="3"/>' if sweep else ""
    return f"""<svg class="radar" viewBox="0 0 218 214" aria-hidden="true">
    <g fill="none" stroke="var(--edge)"><circle cx="109" cy="107" r="93"/>
    <circle cx="109" cy="107" r="60"/><circle cx="109" cy="107" r="30"/></g>
    {beam}{''.join(marks)}<circle cx="109" cy="107" r="8" fill="var(--violet)"/></svg>"""


def page(store, navigation, params, tracking):
    keys = {"day", "group", "work", "combined", "switch"}
    if any(len(params[k]) != 1 for k in keys & params.keys()):
        raise ValueError
    combined = params.get("combined") == ["1"]
    day = date.fromisoformat(params.get("day", [str(datetime.now(UTC).date())])[0])
    data = snapshot(store, day, combined=combined, tracking=tracking)
    groups, names = data["groups"], data["names"]
    group = params.get("group", ["new"])[0]
    if group not in groups or store.read_only and group in ("journal", "exclusive"):
        raise ValueError
    ids = sorted(groups[group])
    work = int(params["work"][0]) if "work" in params else ids[0] if ids else None
    changed = ""
    if work is not None and work not in groups[group]:
        if params.get("returning") != ["1"] or work not in data["rows"]:
            raise ValueError
        changed = f'<p role="status">#{work} 已不符合当前筛选。</p>'
        work = ids[0] if ids else None
    base = dict(topic=store.topic_id, day=str(day))
    if combined:
        base["combined"] = 1

    def url(**changes):
        return escape("/today?" + urlencode({**base, **changes}))

    def metric(key, label, denominator):
        count = len(groups[key])
        # A day without observations or an unverified source is not a measured zero.
        reliable = key in FUNNEL or key == "selection" or count
        if key == "exclusive" and data["coverage"]:
            reliable = count or (not data["unresolved"] and all(
                search and journal for _, _, search, journal in data["coverage"]))
        value = f"{count} / {denominator}" if reliable and denominator else "—"
        current = 'aria-current="true"' if group == key else ""
        bar = f'<progress value="{count}" max="{denominator}"></progress>' if value != "—" else ""
        return (f'<a class="metric" {current} href="{url(group=key)}#results">{escape(label)}'
                f'<b>{value}</b>{bar}</a>')

    total = len(groups["new"])
    funnel = "".join(metric(k, v, total) for k, v in FUNNEL.items())
    channels = ["search", "citation", "selection"]
    if not store.read_only:
        channels.extend(["journal", "exclusive"])
    sources = "".join(metric(k, LABELS[k], total) for k in channels)
    peak = max(map(len, data["trend"].values()))
    trend = "".join(metric(k, k[5:], peak) for k in data["trend"])
    topics = "".join(f'<a href="/today?topic={t}&amp;day={day}">{escape(name)}</a>' for t, name in names.items())
    if not store.read_only:
        topics += f'<a href="{url(combined=1)}">授权合计</a>'
    title = "授权合计" if combined else names[store.topic_id]
    choices = []
    for w in ids:
        item = next(iter(data["rows"][w].values()))
        current = 'aria-current="true"' if w == work else ""
        link = url(group=group, work=w, switch=int(w != work))
        choices.append(f'<a {current} href="{link}#evidence">#{w} · {escape(item["title"])}</a>')
    evidence = "本组暂无可核实的文献。"
    if work is not None:
        paths = data["paths"][work]
        item = next(iter(data["rows"][work].values()))
        detail = ""
        for t, row in data["rows"][work].items():
            state = "决定待核" if row["reading_conflict"] else DECISIONS[row["decision"]]
            back = urlencode(dict(origin=urlencode(dict(base, group=group, work=work, returning=1))))
            link = inbox_url(history=True, topic_id=t) + "&" + back + f"#work-{work}"
            detail += (f'<p>{escape(names[t])} · 入题 {escape(row["observed"] or "未知")} · {state} '
                       f'<a href="{escape(link)}">在收件箱阅读 #{work}</a></p>')
        receipts = "".join(f'<li><b>{CHANNELS[k]}</b> · {escape(label)} · {escape(time or "未知")}</li>'
                           for k, label, time in paths)
        evidence = f"""{radar(paths, params.get("switch") == ["1"])}
        <h3>#{work} · {escape(item['title'])}</h3>
        <p>发表 {escape(item['date'] or '未知')} · 范围内首次发现 {escape(data['first'][work] or '未知')}</p>
        {detail}<ul>{receipts}</ul>"""
    tasks = "".join(task_line(name, task, store.read_only) for name, task in data["tasks"])
    warnings = sum(task["status"] != "success" or bool(task["overdue"]) for _, task in data["tasks"])
    coverage = "".join(f'<p>{escape(name)} · M9 v{v} · 检索覆盖{"完整" if search else "不足"}'
                       f' · 期刊覆盖{"完整" if journal else "不足"}</p>'
                       for name, v, search, journal in data["coverage"])
    journal_note = ("期刊为全库资料，只读范围不可见。" if store.read_only else
                    "期刊列出归档窗口起日和完成时间。独有仅计当日 M9 可归因项，覆盖不足或身份待核不推断独有。")
    if data["unresolved"]:
        journal_note += " 存在无法归因的期刊命中，独有仅列已核实项。"
    label = LABELS.get(group, group)
    return f"""<!doctype html><html lang="zh-Hans"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>今日发现 · Research Radar</title><script src="/theme.js"></script>
    <script defer src="/today.js"></script><link rel="stylesheet" href="/style.css"></head><body>{navigation.header("今日发现")}
    <main class="shell today"><h1>今日发现 · {escape(title)}</h1>
    <div class="switches">{topics}</div>
    <form><input type="hidden" name="topic" value="{store.topic_id}">
    {'<input type="hidden" name="combined" value="1">' if combined else ''}
    <label>UTC 日期 <input type="date" name="day" value="{day}" max="{data['cutoff'].date()}"></label>
    <button>查看</button> [{day}, {day+DAY}) · 快照截止 {data['cutoff']:%Y-%m-%d %H:%M:%S} UTC
    · <a href="#runs">运行与新鲜度 · {warnings} 项需核对</a></form>
    <div class="panels"><section><h2>发现漏斗</h2>{funnel}
    <p>分母为当日首次入题的唯一文献。决定取当前状态，合计按任一当日入题课题满足计。</p>
    <a href="{url(group='unknown')}#results">入题时间未知 · {len(groups['unknown'])} 篇</a></section>
    <section><h2>来源贡献</h2>{sources}<p>当日新增中截至快照可查的全部路径，同篇可跨渠道，不能相加。</p>
    </section><section><h2>研究热度 · 近七日</h2>{trend}
    <p>每日首次入题篇数 / 七日峰值，仅表示观测量。</p></section></div>
    <p>首次发现取范围内最早入题或可见期刊完成时间。仅统计已记录证据，— 表示缺少可靠观测或分母。{journal_note}</p>{coverage}
    <div id="results"><section class="choices"><h2>{escape(label)} · {len(ids) if ids else '暂无证据'}</h2>
    {changed}{''.join(choices)}</section><section id="evidence"><h2>发现路径</h2>{evidence}</section></div>
    <section id="runs"><h2>运行与新鲜度 · UTC</h2>
    <p>最新回执独立于所选日期。任务计数按单次回执，缺失不作零处理。</p>
    <ul>{tasks}</ul></section></main></body></html>"""
