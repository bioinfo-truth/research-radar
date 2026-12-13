"""Current-scope browser preview of the two summaries from one read transaction."""

from html import escape

from .analysis import COUNTING, MODES, digest, memberships, result_document
from .analysis_evidence import freeze_input
from .classification import TAGS, TYPES
from .web import DIRECTIONS, SOURCES, inbox_url


MODES_DISPLAY = {"type": "文献类型", "source": "发现来源"}
DIMENSIONS = {"type": "一级类型", "tag": "标签", "source": "来源"}
LABELS = {"type": TYPES, "tag": TAGS, "source": {**SOURCES, "pubmed": "PubMed", "recommendation": "相关推荐"}}


def analysis_page(store, library, navigation):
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

    topic = store.topic_id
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
<nav><a href="#type">按文献类型</a> · <a href="#source">按发现来源</a></nav>{"".join(sections)}
<section><h2>引用与依据</h2><ul>{"".join(references)}</ul></section></main></body></html>"""
