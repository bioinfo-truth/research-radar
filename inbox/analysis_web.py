"""Current-scope summaries and evidence questions."""

from html import escape
from urllib.parse import urlencode

from .comparison import question

from .analysis import COUNTING, MODES, digest, memberships, result_document
from .analysis_evidence import freeze_input
from .classification import TAGS, TYPES
from .web import DIRECTIONS, SOURCES, inbox_url


MODES_DISPLAY = {"type": "文献类型", "source": "发现来源"}
DIMENSIONS = {"type": "一级类型", "tag": "标签", "source": "来源"}
LABELS = {"type": TYPES, "tag": TAGS, "source": {**SOURCES, "pubmed": "PubMed", "recommendation": "相关推荐"}}


def comparison_html(result, url):
    if result is None:
        return f'<p>本批已暂停。<a href="{url}">继续分析</a></p>'
    links = []
    for label, ids in result["references"].items():
        refs = "、".join(f'<a href="{url}#proof-{i}">#{i}</a>' for i in ids)
        links.append(f'{label} · {refs}')
    items = []
    for row in result["timeline"]:
        i = row["work_id"]
        date = escape(row["date"] or "年份未知")
        basis = escape(row["date_basis"] or "书目日期，口径未记")
        quotes = []
        for part in row["excerpts"]:
            location = escape(part["level"])
            if "note_id" in part:
                location += f' · 课题笔记 #{part["note_id"]} · {escape(part["location"])}（人工转录，未核原件）'
            quotes.append(f'<p>{location} · 文本第 {part["start"] + 1}–{part["end"]} 字'
                          f' · 方向推断：{part["direction"] or "表述不明确"}'
                          f'</p><blockquote>{escape(part["quote"])}</blockquote>')
        items.append(f'<li id="proof-{i}">{date}（{basis}） · '
                     f'<a href="#ref-{i}">#{i} {escape(row["title"])}</a>{"".join(quotes)}</li>')
    return (f'<h3>回答（推断） · {result["verdict"]}</h3><p>{result["answer"]}</p>'
            f'<p>{"；".join(links) or "无明确方向"}</p><p>待验证 · {result["gap"]}</p>'
            '<h3>同句出现两词的材料 · 按书目首个年份排列，未知置末</h3>'
            f'<ol>{"".join(items)}</ol><a href="{url}">回查本次结果</a>')


def analysis_page(store, library, navigation, params, comparisons):
    topic = store.topic_id
    comparison = ""
    factor = metric = ""
    if {"factor", "metric", "result"} & params.keys():
        required = {"topic", "factor", "metric"}
        if not required <= params.keys() or any(len(values) != 1 for values in params.values()):
            raise ValueError
        factor, metric = params["factor"][0], params["metric"][0]
        key, document, result = comparisons.run(store, library, question(factor, metric),
                                                params.get("result", [None])[0])
        url = "/analysis?" + escape(urlencode(dict(topic=topic, factor=factor, metric=metric, result=key)))
        comparison = comparison_html(result, url)
        if document is None:
            return '<!doctype html><meta charset="utf-8"><title>继续分析</title>' + comparison
    else:
        with store.connection() as db:
            document = freeze_input(db, store, library)
    input_id = digest(document)
    works = document["works"]
    sections = []
    for mode in MODES:
        result = result_document(document, input_id, mode, memberships(works, mode))
        rows = []
        for group in result["groups"]:
            dimension = group["dimension"]
            label = LABELS[dimension].get(group["key"], "未记录")
            links = "、".join(f'<a href="#ref-{i}">#{i}</a>' for i in group["work_ids"])
            rows.append(f'<tr><th>{DIMENSIONS[dimension]} · {escape(label)}</th>'
                        f'<td>{group["count"]}</td><td>{links}</td></tr>')
        sections.append(f'<section id="{mode}"><h2>按{MODES_DISPLAY[mode]}汇总</h2><p>{COUNTING[mode]}</p>'
                        '<table><thead><tr><th>分组</th><th>篇数</th><th>对应文献</th></tr></thead>'
                        f'<tbody>{"".join(rows)}</tbody></table></section>')

    inbox = escape(inbox_url("included", history=True, topic_id=topic))
    references = []
    for work in works:
        i = work["work_id"]
        fields = [work["journal"], work["date"], f'PMID {work["pmid"]}' if work["pmid"] else None,
                  f'DOI {work["doi"]}' if work["doi"] else None]
        bibliography = escape(" · ".join(value for value in fields if value) or "书目字段待补")
        classification = TYPES[work["literature_type"]] + " · " + (
            "、".join(TAGS[tag] for tag in work["tags"]) or "无标签")
        revision = work["classification_revision"]
        basis = f"人工修订 #{revision}" if revision else "自动分类"
        if not revision and work["publication_types"]:
            basis += " · 出版类型 " + escape("、".join(work["publication_types"]))
        paths = []
        for record in work["discoveries"]:
            source = LABELS["source"][record["source"]]
            if record["source"] == "recommendation":
                paths.append(f'相关推荐选入 · {escape(record["selected_at"])}')
            else:
                target = "run" if record["source"] == "pubmed" else "citation-run"
                run = record["run_id"]
                href = escape(inbox_url(history=True, topic_id=topic,
                                        citation_detail=run if target == "citation-run" else None))
                seed = f' · 种子 #{record["seed_id"]} · {DIRECTIONS[record["direction"]]}' if "seed_id" in record else ""
                paths.append(f'<a href="{href}#{target}-{run}">{source} · v{record["version"]} · 轮次 {run}</a>{seed}')
        zotero = work["zotero"]
        pdf = (f' · <a href="/fulltext/{i}?topic={topic}">打开已绑定 PDF</a>'
               if zotero and zotero["attachment_key"] else "")
        references.append(f'<li id="ref-{i}"><h3>#{i} {escape(work["title"] or "题名待补")}</h3>'
                          f'<p>{bibliography}</p><p>{classification}（{basis}）</p>'
                          f'<p>{"；".join(paths) or "本课题未记录已核发现来源"}</p>'
                          f'<a href="{inbox}#work-{i}">查看课题内书目</a>{pdf}</li>')
    return f"""<!doctype html>
<html lang="zh-Hans"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>已收录文献分析</title><script src="/theme.js"></script><link rel="stylesheet" href="/style.css"></head><body>{navigation.header("分析")}<main class="shell">
<a href="{escape(navigation.return_url or "/")}">返回课题收件箱</a><h1>{escape(document["topic_name"])} · 已收录文献分析</h1>
<p>历次已收录文献共 {len(works)} 篇。输入标识 <code>{input_id}</code></p>
<nav><a href="#type">按文献类型</a> · <a href="#source">按发现来源</a></nav>
<section><h2>跨文献对照</h2>
<form action="/analysis" method="get"><input type="hidden" name="topic" value="{topic}">
<label>因素 <input name="factor" maxlength="80" required value="{escape(factor)}"></label> 是否提高
<label>指标 <input name="metric" maxlength="80" required value="{escape(metric)}"></label>？
<button>对照证据</button></form>
<p>仅比较题名与课题笔记中的人工摘录（格式如“摘要摘录｜第 2 句｜光照提高产量。”或“全文摘录｜页码｜句子”）。
未读取摘要库或附件。只识别明确整句，如“光照提高产量”“光照降低产量”或“Light increases yield”。
同篇只算一篇，未识别的表述不参与判断。</p>{comparison}</section>{"".join(sections)}
<section><h2>引用与依据</h2><ul>{"".join(references)}</ul></section></main></body></html>"""
