"""Server-rendered citation map and its equivalent evidence list."""

from collections import defaultdict
from html import escape
from urllib.parse import urlencode

from .citation_graph import snapshot
from .web import SOURCES, TASK_STATES, basis_label, inbox_url

LABELS = {"all": "双向", "forward": "引用它的论文", "backward": "它引用的论文"}


def select(name, label, options, current):
    items = "".join(f'<option value="{escape(key)}"{" selected" if key == current else ""}>{escape(text)}</option>'
                    for key, text in options.items())
    return f'<label>{label}<select name="{name}">{items}</select></label>'


def receipt(task):
    return (f'运行 #{task["run_id"]} · {SOURCES[task["source"]]} · {LABELS[task["direction"]]} · '
            f'{TASK_STATES[task["state"]]} · {escape(task["observed"] or "时间未知")}')


def trends(rows):
    items = []
    for row in rows:
        baseline = f'基线 {row.baseline} 条 · ' if row.baseline else ""
        growth = f'新增 {row.growth} 条' if row.growth is not None else "新增未知"
        top = sorted(row.terms.items(), key=lambda t: (-t[1], t[0]))[:8]
        words = "、".join(f"{escape(word)} ×{n}" for word, n in top)
        receipts = "".join(f"<li>{receipt(t)}</li>" for t in row.tasks)
        items.append(f"""<details><summary>{row.stamp or "时间未知"} · #{row.run} · {baseline}{growth}
            · {words or "无可统计题名词"}</summary><ul>{receipts}</ul></details>""")
    return f"""<section><h2>引文增长与关键词演变</h2>
    <p>仅统计筛选内的有向边。按各轮所选任务的最后观测时间排列，双源完整基线后才判新增。
    部分覆盖时仅列已核实新增，展开查看实际方向与覆盖。观测时间不代表引用建立时间。</p>
    <p>按邻文在所选关系中首次观测的轮次，统计当前题名连续字母词组（含连续汉字），
    每篇每词一次，列前 8 项。缺题名或时间不计，不推断研究主题。</p>
    {"".join(items) or "暂无可回放记录"}</section>"""


def results(topic, seed, edges, link, selected):
    nodes = defaultdict(list)
    items = []
    detail = ""
    for edge in edges:
        paper, relation = edge["paper"], edge["relation"]
        work, d = paper["id"], relation["direction"]
        key = f"{d}-{work}"
        href = link(edge=key) + "#evidence"
        title = escape(paper["title"] or f"未具名文献 #{work}")
        arrow = "→" if d == "backward" else "←"
        nodes[work].append((arrow, title, href))
        paths = edge["paths"]
        pair = f'关键论文 → {title}' if d == "backward" else f'{title} → 关键论文'
        items.append(f'<li><a href="{href}">{pair}</a> · {len(paths)} 条出处</li>')
        if selected == key:
            sources = "".join(f'<li>课题 #{topic} · 种子 #{t["seed_id"]} · {receipt(t)}</li>' for t in paths)
            url = escape(inbox_url(topic_id=topic, history=True))
            detail = f"""<section id="evidence" tabindex="-1"><h2>{pair}</h2>
            <p>{escape(paper["journal"] or "期刊未知")} · 发表日期 {escape(paper["date"] or "未知")}
            · {escape(basis_label(paper["date_basis"]))}</p>
            <p>关系首次观测 {relation["first_seen"] or "未知"} · 首次入题 {paper["observed"] or "未知"}</p>
            <ul>{sources}</ul><a href="{url}#work-{work}">打开当前文献详情（退出回放）</a>
            · <a href="#map">返回图谱</a></section>"""
    if selected and not detail:
        raise ValueError
    branches = []
    for paths in nodes.values():
        arrow, title, href = paths[0]
        arrows = "↔" if len(paths) > 1 else arrow
        targets = (f'<a href="{href}">{title}</a>' if len(paths) == 1 else title + " " +
                   " ".join(f'<a href="{url}">{a} 证据</a>' for a, _, url in paths))
        branches.append(f'<div><b>{arrows}</b><span>{targets}</span></div>')
    return f"""<section id="map"><h2>{len(nodes)+1} 个节点 · {len(edges)} 条有向边</h2>
    <p>箭头从引用方指向被引方。选择邻文查看出处。<a href="#edges">跳到等价列表</a></p>
    <div class="fan"><strong>{escape(seed["title"])}</strong><div>{"".join(branches)}</div></div>
    <h3 id="edges">关系列表</h3><ol>{"".join(items)}</ol>
    {"" if edges else "此范围暂无已核实关系，可调整筛选或回放时点。"}</section>{detail}"""


def page(store, navigation, params):
    if set(params) - {"topic", "seed", "direction", "year", "at", "edge"} or any(len(v) != 1 for v in params.values()):
        raise ValueError
    topic = store.topic_id
    direction = params.get("direction", ["all"])[0]
    year = params.get("year", ["all"])[0]
    at = params.get("at", ["latest"])[0]
    with store.connection() as db:
        seed = db.execute("""SELECT s.*,t.name FROM seed s JOIN topic t USING(version)
                             WHERE t.topic_id=? AND s.id=?""", (topic, params.get("seed", [""])[0])).fetchone()
        if not seed:
            raise ValueError
        stamps = {row[0]: row[0] for row in db.execute(
            """SELECT DISTINCT datetime(c.finished_at) AS stamp FROM citation_task c
               JOIN seed s ON c.seed_id=s.id JOIN topic t USING(version)
               WHERE t.topic_id=? AND s.pmid IS ? AND s.doi IS ? AND length(c.finished_at)>=19
               AND stamp IS NOT NULL ORDER BY stamp""", (topic, seed["pmid"], seed["doi"]))}
        if at != "latest" and at not in stamps:
            raise ValueError
        edges, years, gaps, rows = snapshot(db, topic, seed, direction, year, at)
        peers = [] if store.read_only else db.execute(
            """SELECT t.topic_id,max(s.id) AS seed FROM seed s JOIN topic t USING(version)
               WHERE s.pmid IS ? AND s.doi IS ? AND t.topic_id!=? GROUP BY t.topic_id""",
            (seed["pmid"], seed["doi"], topic)).fetchall()

    def link(**changes):
        query = dict(topic=topic, seed=seed["id"], direction=direction, year=year, at=at)
        return "/graph?" + escape(urlencode(query | changes))

    switches = "".join(f'<a href="{link(topic=p["topic_id"], seed=p["seed"], at="latest")}">'
                       f'切换至课题 #{p["topic_id"]} 最新记录</a>' for p in peers)
    options = {"all": "全部年份"} | {y: "未知" if y == "unknown" else y for y in sorted(set(years) | {year}) if y != "all"}
    return f"""<!doctype html><html lang="zh-Hans"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>引文图谱 · Research Radar</title><script src="/theme.js"></script>
    <link rel="stylesheet" href="/style.css"></head><body>{navigation.header("引文图谱")}
    <main class="shell today weekly graph"><h1>引文图谱</h1>
    <p>课题 #{topic} · {escape(seed["name"])} · 关键论文 {escape(seed["pmid"] or seed["doi"])}　{switches}</p>
    <form><input type="hidden" name="topic" value="{topic}"><input type="hidden" name="seed" value="{seed["id"]}">
    {select("direction", "方向", LABELS, direction)}{select("year", "邻文发表年", options, year)}
    {select("at", "回放至（UTC，含该秒）", {"latest": "最新"} | stamps, at)}
    <button>查看</button><a href="{link(direction="all", year="all", at="latest")}">重置</a></form>
    <p>时间均为 UTC。按现有归并身份与书目信息回放已观测路径。{ " · ".join(sorted(gaps)) }</p>
    {results(topic, seed, edges, link, params.get("edge", [""])[0])}
    {trends(rows)}</main></body></html>"""
