"""UI-5. Keep questions out of replay links, never cache rendered evidence."""
from collections import OrderedDict
from datetime import date
from html import escape
from itertools import combinations
from secrets import token_urlsafe
from threading import Lock
from urllib.parse import urlencode

from .comparison import question
from .weekly import history


def report_context(store, report):
    if not report:
        return ""
    week, revision = report
    if not any(str(r["revision"]) == revision for r in history(store, week)[1]):
        raise LookupError
    return f" · 周报 {week} 起一周 UTC · v{int(revision)}"


class Questions:
    """A bounded handle to the original request and M12 fingerprint."""
    def __init__(self):
        self.items = OrderedDict()
        self.lock = Lock()

    def page(self, store, library, params, comparisons):
        if any(len(v) != 1 for v in params.values()) or "topic" not in params:
            raise ValueError
        args = {k: v[0] for k, v in params.items()}
        topic = store.topic_id
        if args.pop("topic") != str(topic):
            raise ValueError
        token = args.pop("replay", None)
        if token is None:
            terms = question(args.pop("factor"), args.pop("metric"))
            report = (date.fromisoformat(args.pop("week")), args.pop("revision")) if "week" in args else None
            expected = None
            view = "compare"
        else:
            with self.lock:
                owner, terms, report, expected = self.items[token]
            if owner != topic:
                raise ValueError
            view = args.pop("view")
        if args or (view not in ("compare", "differences", "trend", "resume") and not view.isdecimal()):
            raise ValueError
        report_context(store, report)
        key, document, result = comparisons.run(store, library, terms, expected)
        fresh = token is None
        if fresh:
            token = token_urlsafe()

        def link(action, label):
            query = urlencode(dict(topic=topic, replay=token, view=action))
            return f'<a href="/assistant?{escape(query)}">{escape(label)}</a>'

        if result is None:
            body = link("resume" if view == "compare" else view, "继续分析")
        else:
            body = render(document, result, view, link)
        # A report can lose a path on a skipped work without changing M12's
        # included inputs. Check again even for paused runs before publishing.
        context = report_context(store, report)
        if fresh:
            with self.lock:
                self.items[token] = topic, terms, report, key
                if len(self.items) > 128:
                    self.items.popitem(last=False)
        return f"""<!doctype html><html lang="zh-Hans"><meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>研究助手</title><link rel="stylesheet" href="/style.css">
        <main class="shell answer"><p>课题 #{topic}{context} · {escape(terms[0])} 是否提高 {escape(terms[1])}？</p>
        {body}</main></html>"""


def directions(row):
    return "、".join(dict.fromkeys(e["direction"] or "方向不明" for e in row["excerpts"]))


def render(document, result, view, link):
    rows = result["timeline"]
    refs = result["references"]
    count = len({work for ids in refs.values() for work in ids})
    parts = [f'<h3>{escape(document["topic_name"])} · 当前收录 {len(document["works"])} 篇'
             f' · 同句命中 {len(rows)} 篇 · 方向明确 {count} 篇</h3>',
             '<nav>' + "".join(link(k, label) for k, label in (
                 ("compare", "比较结果"), ("differences", "追问分歧"), ("trend", "查看趋势"))) + '</nav>',
             '<p>仅识别题名和本课题人工摘录中明确的方向句式。冲突待核或模糊表述不参与判断。'
             '未读取摘要或全文原件，原件可读性未知。引文、附件标识与发现次数不作依据。</p>']
    if view.isdecimal():
        row = next((r for r in rows if str(r["work_id"]) == view), None)
        if not row:
            raise LookupError
        parts.append(f'<h3>文献 #{view} · {escape(row["title"] or "题名缺失")}</h3>')
        for excerpt in row["excerpts"]:
            source = excerpt["level"]
            if "note_id" in excerpt:
                source += f' · 笔记 #{excerpt["note_id"]} · {excerpt["location"]}（人工转录，未核原件）'
            parts.append(f'<p>{escape(source)} · 第 {excerpt["start"]+1}–{excerpt["end"]} 字</p>'
                         f'<blockquote>{escape(excerpt["quote"])}</blockquote>'
                         f'<p>方向推断 · {excerpt["direction"] or "无法确定"}</p>')
        return "".join(parts)
    if view == "trend":
        years = {r["year"] for r in rows if r["year"]}
        missing = sum(r["year"] is None for r in rows)
        parts.append(f'<h3>趋势 · 按书目年份排列，覆盖 {len(years)} 个年份，缺年 {missing} 篇</h3>'
                     '<p>未知年份置末。首次入题是发现时间，周报窗口是统计区间，均不代表发表时间。'
                     '仅展示命中样本的方向变化，无法据此推断整体研究趋势。</p>')
        dated = {}
        for row in rows:
            if row["year"]:
                dated.setdefault(row["year"], []).append(row)
        for year, papers in dated.items():
            evidence = []
            for paper in papers:
                labels = directions(paper)
                work = paper["work_id"]
                evidence.append(link(work, f"#{work} {labels}"))
            parts.append(f'<p>{year} · {len(papers)} 篇 · {"、".join(evidence)}</p>')
        if len(dated) < 2:
            parts.append('<p>可定位年份不足两个，无法跨年比较。</p>')
    else:
        pairs = [(left, right) for left, right in combinations(refs, 2)
                 if "不提高" not in (left, right) or "提高" in (left, right)]
        internal_only = pairs and all(len(set(refs[a] + refs[b])) == 1 for a, b in pairs)
        verdict = "同篇内部差异，尚不能判定跨篇矛盾" if internal_only else result["verdict"]
        parts.append(f'<h3>推断 · {verdict}</h3><p>{result["answer"]}</p>')
        if view == "differences":
            parts.append('<h3>哪些表述相互矛盾？</h3>')
            if pairs:
                for left, right in pairs:
                    same = set(refs[left]) & set(refs[right])
                    if same:
                        works = "、".join(link(i, f"#{i}") for i in sorted(same))
                        parts.append(f'<p>同篇内部差异 · {works} 同时出现“{left}”和“{right}”。</p>')
                    if len(set(refs[left] + refs[right])) == 1:
                        continue
                    sides = [label + " " + "、".join(link(i, f"#{i}") for i in refs[label])
                             for label in (left, right)]
                    parts.append(f'<p>{" 对照 ".join(sides)}</p>')
            else:
                parts.append('<p>未识别出可判定的跨文献分歧。</p>')
            parts.append('<p>逐组核对方向，同篇可能有多个表述。'
                         '“不提高”可包含降低或不变，不能单独判为相反。</p>')
        for direction, works in refs.items():
            parts.append(f'<p>{direction} · ' + "、".join(link(i, f"#{i}") for i in works) + "</p>")
        parts.append(f'<p>待验证 · {result["gap"]}</p>')
    if not rows:
        parts.append('<p>证据不足，未找到同句包含两词的可用材料。</p>')
    for row in rows:
        i = row["work_id"]
        levels = "、".join(dict.fromkeys(e["level"] for e in row["excerpts"]))
        labels = directions(row)
        basis = escape(row["date_basis"] or "日期口径未知")
        parts.append(f'<section><b>{row["year"] or "年份未知"} · {basis} · 推断 {labels}</b>'
                     f'<p>{link(i, "#" + str(i) + " " + (row["title"] or "题名缺失"))}</p>'
                     f'<small>回查原句 · {levels}</small></section>')
    return "".join(parts)
