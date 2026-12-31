"""HTML for the loopback inbox."""

import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime
from html import escape
from urllib.parse import quote, urlencode, urlsplit

from .classification import TAGS, TYPES, classification_snapshot
from .pubmed import ONE_DAY
from .standards_web import DETAIL_PATH, NUMBER, STANDARDS_PATH, direction_links, directory_url, matches_version
from .store import TRACKING_INTERVAL, topic_label, zotero_binding
from .triage import CATEGORIES, RELEVANCE, TIERS, VERSION

LABELS = {"pending": "待筛", "included": "收录", "skipped": "略过"}
FILTERS = {"all": "全部", **TIERS, **LABELS}
ARRIVALS = {"all": "所有候选", "period": "本期新增", "topic": "主题检索新增", "tracking": "定期引文新增",
            "recommendation": "推荐选入"}
STATES = {"queued": "排队", "running": "采集中", "complete": "完成", "failed": "失败"}
TASK_STATES = {"queued": "排队", "running": "采集中", "complete": "完成", "empty": "空结果",
               "incomplete": "覆盖不足", "truncated": "截断", "failed": "失败"}
CITATION_STATES = {"queued": "排队", "running": "采集中", "complete": "完成",
                   "partial": "部分完成", "failed": "失败"}
KINDS = {"backfill": "回溯", "incremental": "增量检查"}
SOURCES = {"europepmc": "Europe PMC", "openalex": "OpenAlex"}
DIRECTIONS = {"backward": "后向参考文献", "forward": "前向引用"}
BUCKETS = {"historical": "历史补充", "window": "窗内发表", "after": "晚于窗口", "unknown": "日期待核"}
FULLTEXT = {"queued": "等待核对", "paused": "待核对", "ready": "PDF 已核验",
            "missing": "全文缺失", "unreadable": "已有 PDF 附件，当前无法核验",
            "not_found": "文库未匹配到条目", "review": "待核对", "failed": "同步未完成"}
ZOTERO_REVIEW = '<p class="conflict">Zotero 待核：请先核对文献身份和阅读决定。</p>'
BASES = {"pubmed:pubdate": "PubMed 发表日期", "subscription:online": "期刊在线发表",
         "subscription:print": "期刊卷期出版", "subscription:issue": "期刊订阅记录日期",
         "subscription:reported": "期刊来源日期",
         "europepmc:firstPublicationDate": "Europe PMC 首次发表日期",
         "openalex:publication_date": "OpenAlex 发表日期"}


def assistant_panel(topic, week=None, revision=None):
    fields = dict(topic=topic)
    if week:
        fields.update(week=week, revision=revision)
    hidden = "".join(f'<input type="hidden" name="{k}" value="{v}">' for k, v in fields.items())
    return f"""<script defer src="/assistant.js"></script>
    <button type="button" id="ask" hidden>研究助手</button>
    <dialog id="assistant" aria-labelledby="assistant-title">
    <header><h2 id="assistant-title">研究助手</h2><button type="button" class="quiet">关闭助手</button></header>
    <p>课题 #{topic} · 比较当前可读的已收录论文，含历史收录，不限周报窗口或列表筛选。</p>
    <form autocomplete="off">{hidden}
    <label>因素<input required name="factor" maxlength="80" placeholder="Light"></label>
    <label>指标<input required name="metric" maxlength="80" placeholder="yield"></label>
    <button>比较论文</button></form>
    <div aria-live="polite" tabindex="-1"></div></dialog>"""


def classification_params(literature_type, tags):
    fields = [("type", literature_type)] if literature_type != "all" else []
    return fields + [("tag", tag) for tag in tags]


def inbox_url(decision="all", *, history=False, notice=None, arrival="all", topic_id=1,
              literature_type="all", tags=(), citation_detail=None, origin=""):
    params = {"filter": decision}
    if topic_id != 1:
        params["topic"] = topic_id
    if history:
        params["scope"] = "history"
    if arrival != "all":
        params["arrival"] = arrival
    if notice:
        params["notice"] = notice
    if origin:
        params["origin"] = origin
    if citation_detail:
        params["citation_run"] = citation_detail
    return "/?" + urlencode([*params.items(), *classification_params(literature_type, tags)])


@dataclass(frozen=True)
class Navigation:
    read_only: bool
    configured: bool
    return_url: str | None = None

    @classmethod
    def for_store(cls, store, return_url=None):
        with store.connection() as db:
            return cls(store.read_only, bool(store.topic(db)), return_url)

    def link(self, path):
        return directory_url(path, return_url=self.return_url)

    def header(self, current):
        home = escape(self.return_url or "/")
        links = [("收件箱", home)]
        if not self.read_only:
            links.append(("相关推荐", self.link("/recommendations")))
        links.append(("订阅中心", self.link("/subscriptions")))
        links.append(("标准", self.link(STANDARDS_PATH)))
        if self.configured:
            links.append(("今日发现", self.link("/today")))
            links.append(("课题周报", self.link("/weekly")))
            links.append(("分析", self.link("/analysis")))
        if not self.read_only:
            links.append(("监测与配置", self.link("/monitoring")))
        items = []
        for label, href in links:
            active = ' aria-current="page"' if label == current else ""
            items.append(f'<a href="{href}"{active}>{label}</a>')
        role = "只读收件箱" if self.read_only else "文献收件箱"
        return f"""
<header class="masthead"><div class="masthead-inner">
  <a class="brand" href="{home}"><svg width="32" height="32" viewBox="0 0 32 32" aria-hidden="true"
      fill="none" stroke="currentColor" stroke-width="1.6">
    <circle cx="16" cy="16" r="14"/><circle cx="16" cy="16" r="8" opacity=".6"/>
    <path d="M16 16L26 6"/><circle cx="11" cy="19" r="2" fill="currentColor"/>
  </svg>Research Radar</a>
  <nav aria-label="主导航">{"".join(items)}</nav>
  <span>{role}</span>
  <label hidden>主题<select id="theme"><option value="system">跟随系统</option>
    <option value="light">明亮</option><option value="dark">深色</option></select></label>
</div></header>"""


def catalog_url(literature_type="all", tags=(), *, notice=None):
    params = classification_params(literature_type, tags)
    if notice:
        params.append(("notice", notice))
    return "/catalog?" + urlencode(params) if params else "/catalog"


def hidden(name, value):
    return f'<input type="hidden" name="{escape(name)}" value="{escape(str(value))}">'


def overview(store, day, *, read_only=False, links=None, origin=""):
    unique, topics = store.overview(day=day, topic_id=store.topic_id if read_only else None)
    catalog_label = "课题唯一书目" if read_only else "全局唯一书目"
    rows = []
    for entry in topics:
        topic_id = entry["id"]
        label = {1: "A", 2: "B"}.get(topic_id, f"课题 {topic_id}")
        topic, last = entry["topic"], entry["last"]
        name = escape(topic["name"]) if topic else "暂无主题配置" if read_only else "设置主题"
        if not read_only:
            name = f"{label} · {name}"
        back = origin if topic_id == store.topic_id else ""
        link = escape(inbox_url(topic_id=topic_id, origin=back))
        current = ' aria-current="true"' if topic_id == store.topic_id else ""
        if links is not None:
            links.append(f'<a href="{link}" data-topic="{topic_id}"{current}>{name}'
                         f'<small>待筛 {entry["pending"]} · 累计 {entry["total"]}</small></a>')
        last_check = "尚未成功检查" if topic else "暂无"
        if last and last["finished_at"]:
            last_check = f'{escape(last["finished_at"])} UTC'
            if last["id"] is None:
                last_check += " · 轮次未知"
            else:
                href = escape(inbox_url(history=True, topic_id=topic_id, origin=back)) + f'#run-{last["id"]}'
                last_check = f'<a href="{href}">{last_check}</a>'
        metrics = []
        for key, filter_name in (("new_count", "all"), ("pending", "pending"), ("included", "included"),
                                 ("skipped", "skipped"), ("total", "all")):
            href = escape(inbox_url(filter_name, history=True, topic_id=topic_id, origin=back,
                                    arrival="period" if key == "new_count" else "all"))
            metrics.append(f'<td><a href="{href}">{entry[key]}</a></td>')
        watermark = escape(entry["checkpoint"] or "未建立")
        rows.append(f'<tr><th scope="row"><a href="{link}"{current}>{name}</a></th>'
                    f'<td>{last_check}</td><td>{watermark}</td>{"".join(metrics)}</tr>')
    return f"""
      <section class="panel overview" aria-labelledby="overview-title">
        <div class="panel-heading"><h2 id="overview-title" tabindex="-1">主题总览</h2>
          <nav class="overview-links" aria-label="收件箱入口"><a href="/catalog">{catalog_label} {unique}</a></nav></div>
        <div class="overview-scroll"><table>
          <thead><tr><th scope="col">主题</th><th scope="col">最近成功检查</th>
          <th scope="col">当前水位（不含当日）</th><th scope="col">本期新增</th><th scope="col">待筛</th>
          <th scope="col">收录</th><th scope="col">垃圾箱</th><th scope="col">主题关联</th></tr></thead>
          <tbody>{"".join(rows)}</tbody>
        </table></div>
        <p class="muted">本期 {day} UTC，按文献首次进入各主题的日期统计。</p>
      </section>
    """


def type_select(name, value, *, allow_all=False):
    options = {"all": "全部一级类型", **TYPES} if allow_all else TYPES
    items = []
    for key, label in options.items():
        selected = " selected" if key == value else ""
        items.append(f'<option value="{key}"{selected}>{label}</option>')
    return f'<label>一级类型 <select name="{name}">{"".join(items)}</select></label>'


def tag_choices(name, tags, legend):
    items = []
    for key, label in TAGS.items():
        checked = " checked" if key in tags else ""
        items.append(f'<label><input type="checkbox" name="{name}" value="{key}"{checked}> {label}</label>')
    return f'<fieldset class="classification-tags"><legend>{legend}</legend>{"".join(items)}</fieldset>'


def classification_panel(papers, *, literature_type, tags, scope, fields, list_url, action="/"):
    counts = Counter(paper["literature_type"] for paper in papers)
    classified = len(papers) - counts["unclassified"]
    links = []
    for key, label in {"all": "全部", **TYPES}.items():
        current = ' aria-current="page"' if key == literature_type else ""
        href = escape(list_url(key))
        number = len(papers) if key == "all" else counts[key]
        links.append(f'<a href="{href}"{current}>{label} <span>{number}</span></a>')
    return f"""
      <section class="panel classification-panel" aria-labelledby="classification-title">
        <h2 id="classification-title">文献分类统计</h2>
        <p class="muted">{escape(scope)}。统计匹配所选全部标签的唯一文献，按全部一级类型汇总。</p>
        <p>全量 {len(papers)} · 已分类 {classified} · 分类待核 {counts["unclassified"]}</p>
        <form method="get" action="{action}">
          {fields}{type_select("type", literature_type, allow_all=True)}
          {tag_choices("tag", tags, "标签（同时匹配）")}
          <button class="quiet compact">应用筛选</button>
        </form>
        <nav class="classification-counts" aria-label="按一级类型查看明细">{"".join(links)}</nav>
      </section>
    """


def classification_editor(paper, token, view_fields):
    kind, tags = paper["literature_type"], paper["tags"]
    labels = " · ".join([TYPES[kind], *(TAGS[tag] for tag in tags)])
    source = "人工修订" if paper["classification_revision"] else "题名及出版类型规则"
    if token is None:
        return f'<p class="metadata">{labels}（{source}）</p>'
    return f"""
      <details class="classification-editor" data-section="classification">
        <summary>{labels}（{source}） · 编辑分类</summary>
        <form action="/classification" method="post">
          {token}{hidden("work", paper["id"])}{view_fields}
          {hidden("classification_snapshot", classification_snapshot(paper))}
          {type_select("literature_type", kind)}
          {tag_choices("literature_tag", tags, "标签（可多选）")}
          <button class="quiet compact">保存共享分类</button>
        </form>
      </details>
    """


def catalog(store, *, csrf, literature_type="all", tags=(), message="", error=False, topic_id=None):
    target = store.for_topic(topic_id or 1)
    navigation = Navigation.for_store(target)
    works = store.catalog(topic_id=topic_id)
    label = "全局" if topic_id is None else "课题"
    required = set(tags)
    papers = [paper for paper in works if required.issubset(paper["tags"])]
    stats = classification_panel(
        papers, literature_type=literature_type, tags=tags,
        scope=f"{label}书目 · 历史累计 · 每篇计一次", fields="", action="/catalog",
        list_url=lambda key: catalog_url(key, tags))
    token = hidden("csrf", csrf) + hidden("catalog", "1") if csrf is not None else None
    view_fields = "".join(hidden(*field) for field in classification_params(literature_type, tags))
    items = []
    for row in papers:
        if literature_type not in ("all", row["literature_type"]):
            continue
        links = []
        for member_id in row["topics"]:
            href = escape(inbox_url(history=True, topic_id=member_id)) + f'#work-{row["id"]}'
            text = topic_label(member_id) if topic_id is None else "收件箱条目"
            links.append(f'<a href="{href}">{text}</a>')
        name = escape(row["title"] or "（来源未提供题名）")
        ids = escape(" · ".join(value for value in (row["pmid"], row["doi"]) if value))
        items.append(f'<li class="paper"><div id="work-{row["id"]}"><h3>{name}</h3><p class="metadata">{ids}</p>'
                     f'<p>{" · ".join(links)}</p>{classification_editor(row, token, view_fields)}</div></li>')
    alert = f'<p role="status" class="notice {"error" if error else ""}">{escape(message)}</p>' if message else ""
    listing = f'<ul class="paper-list">{"".join(items)}</ul>' if items else '<p class="empty">此筛选下暂无文献。</p>'
    return f"""<!doctype html>
<html lang="zh-Hans"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Research Radar · {label}书目</title><script src="/theme.js"></script><link rel="stylesheet" href="/style.css"></head>
<body>{navigation.header("书目")}<main class="shell"><a href="/">返回主题总览</a><h1>{label}唯一书目 {len(works)}</h1>
{alert}{stats}{listing}</main></body></html>"""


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
    fields = {key: escape(value) for key, value in fields.items() if key not in ("version", "topic_id")}
    version = topic["version"] if topic else 0
    if token is None:
        if not topic:
            return '<p class="muted">暂无主题配置。</p>'
        labels = (("name", "主题名称"), ("scope", "主题范围"), ("criteria", "纳排偏好"),
                  ("query", "PubMed 检索式"), ("start", "回溯起日"), ("end", "回溯止日"))
        return '<dl>' + "".join(f"<dt>{label}</dt><dd>{fields[key] or '—'}</dd>" for key, label in labels) + "</dl>"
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


def seed_panel(topic, seeds, token, view_fields):
    items = []
    for seed in seeds:
        identifiers = " · ".join(value for value in (
            f'PMID {seed["pmid"]}' if seed["pmid"] else "",
            f'DOI {seed["doi"]}' if seed["doi"] else "") if value)
        tracking_fields = ((token or "") + view_fields + hidden("seed_id", seed["id"])
                           + hidden("version", seed["version"])
                           + hidden("tracking_revision", seed["tracking_revision"]))
        if token is None:
            tracking = (f'<p class="tracking">长期跟踪：{escape(seed["tracking_reason"])}</p>'
                        if seed["tracking"] else "")
        elif seed["tracking"]:
            tracking = f"""
              <p class="tracking">长期跟踪：{escape(seed["tracking_reason"])}</p>
              <form action="/seed-tracking" method="post">
                {tracking_fields}{hidden("tracking", 0)}
                <button class="quiet compact">取消跟踪</button>
              </form>"""
        else:
            tracking = f"""
              <details><summary>标记长期跟踪</summary>
                <form action="/seed-tracking" method="post">
                  {tracking_fields}{hidden("tracking", 1)}
                  <label>跟踪理由<textarea name="tracking_reason" rows="2" required maxlength="1000">{escape(seed["tracking_reason"])}</textarea></label>
                  <button class="quiet compact">开始跟踪</button>
                </form>
              </details>"""
        items.append(f"""
          <li>
            <a href="{escape(seed["url"])}">{escape(seed["title"])}</a>
            <a href="/graph?topic={topic["topic_id"]}&amp;seed={seed["id"]}">引文图谱</a>
            <p class="metadata">{escape(identifiers)} · {escape(seed["direction"])}</p>
            <p class="reason">入选理由：{escape(seed["reason"])}</p>
            {tracking}
          </li>""")
    empty = "尚未保存种子。"
    if token is not None:
        empty += "添加课题调研产出的关键文献后即可采集一层引文。"
    listing = f'<ul class="seeds">{"".join(items)}</ul>' if items else f'<p class="muted">{empty}</p>'
    form = ""
    if topic and token is not None:
        form = f"""
        <details class="seed-form">
          <summary>添加种子</summary>
          <form action="/seed" method="post">
            {token}{view_fields}{hidden("version", topic["version"])}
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


def citation_relation_text(relation):
    kind = relation["kind"]
    if kind == "baseline":
        event = f'基线 #{relation["event_run"]}'
    elif kind == "later":
        event = f'跟踪后首次看到 #{relation["event_run"]}'
    else:
        event = "基线或后续发现未知"
    first_seen = (f'#{relation["first_run"]} · {relation["first_seen"]} UTC'
                  if relation["first_seen"] else "未知")
    return f'{event} · 关系首次观察 {first_seen}'


def citation_work_details(run, topic_id, origin=""):
    if not run["observed_works"]:
        return ""
    if "works" not in run:
        url = escape(inbox_url(topic_id=topic_id, origin=origin, history=True, citation_detail=run["id"]))
        return (f'<a href="{url}#citation-run-{run["id"]}">'
                f'本轮候选明细（{run["observed_works"]} 篇）</a>')
    items = []
    url = escape(inbox_url(topic_id=topic_id, origin=origin, history=True))
    labels = {"first": "本轮首次入题", "existing": "原已在课题", "unknown": "本轮是否首次入题未知"}
    for work in run["works"]:
        relations = []
        for relation in work["relations"]:
            sources = "、".join(SOURCES[source] for source in relation["sources"])
            prefix = {"unknown": "本轮归类未知 · ", "seen": "本轮再次看到 · "}.get(relation["status"], "")
            relations.append(f'<li>种子 {escape(relation["seed"])} · {DIRECTIONS[relation["direction"]]} · '
                             f'{sources} · {prefix}{citation_relation_text(relation)}</li>')
        title = escape(work["title"] or "（来源未提供题名）")
        published = escape(work["date"] or "未知")
        basis = f'（{escape(basis_label(work["date_basis"]))}）' if work["date_basis"] else ""
        intake_at = f'{work["first_observed_at"]} UTC' if work["first_observed_at"] else "未知"
        items.append(f'<li><a href="{url}#work-{work["id"]}">{title}</a> · {labels[work["intake"]]}'
                     f'<div>首次入题 {intake_at} · 发表日期 {published}{basis} · 引用建立日期未知</div>'
                     f'<ul>{"".join(relations)}</ul></li>')
    return (f'<details open><summary>本轮候选明细（{run["observed_works"]} 篇）</summary>'
            f'<ol>{"".join(items)}</ol></details>')


def citation_history(runs, token, *, topic_id=1, offline=False, origin=""):
    if not runs:
        return '<p class="muted">暂无引文采集记录。</p>'
    entries = []
    for run in runs:
        scheduled = run["scheduled_at"]
        label = "定期前向引文" if scheduled else "引文采集"
        coverage = run["coverage"]
        later = "未知" if coverage["later"] is None else f'{coverage["later"]} 条关系'
        if coverage["later"] is None and coverage["confirmed_later"]:
            later += f'（已确认 {coverage["confirmed_later"]} 条）'
        intake = f'{run["first_intakes"]} 篇'
        if not coverage["complete"] or run["unknown_intakes"]:
            intake = f'未知（已确认 {intake}）' if run["first_intakes"] else "未知"
        receipt = (f'已观察去重候选 {run["observed_works"]} 篇 · 基线 {coverage["baseline"]} 条关系'
                   f' · 后续首次发现 {later} · 首次入题 {intake}')
        if coverage["unknown"]:
            receipt += f' · 归类未知 {coverage["unknown"]} 条关系'
        if token is not None and run["conflict_count"]:
            receipt += f' · 身份冲突 {run["conflict_count"]}'
        if finished_counts := run.get("finished_counts"):
            receipt += (f'（轮次结束时去重候选 {finished_counts["candidates"]}，'
                        f'首次入题 {finished_counts["new_count"]}）')
        timing = f'{escape(run["created_at"])} UTC'
        frozen = ""
        if scheduled:
            started = run["started_at"] or "待执行"
            finished = run["finished_at"] or "待结束"
            timing = f'计划 {escape(scheduled)} · 开始 {escape(started)} · 结束 {escape(finished)}'
            seed_items = "".join(
                f'<li>{escape(seed["pmid"] or seed["doi"])} · {escape(seed["title"])} · '
                f'{escape(seed["tracking_reason"])}</li>' for seed in run["seeds"]
            )
            frozen = (f'<details><summary>入队时的跟踪名单（{len(run["seeds"])} 篇）</summary>'
                      f'<ul>{seed_items}</ul></details>')
        rows = []
        for task in run["tasks"]:
            seed = task["seed_pmid"] or task["seed_doi"]
            error = f'<div class="error">{escape(task["error"])}</div>' if task["error"] else ""
            counts = f'{task["fetched"]} / {task["unique_count"]}'
            baseline = "尚未完整检查"
            if task["coverage_unknown"]:
                baseline = "未知"
            elif task["baseline_run"] is not None:
                prefix = "本组首次完整 · " if task["is_baseline"] else ""
                history_url = escape(inbox_url(topic_id=topic_id, origin=origin, history=True))
                baseline = (f'{prefix}<a href="{history_url}#citation-run-{task["baseline_run"]}">'
                            f'#{task["baseline_run"]}</a> · {task["baseline_at"]} UTC')
            rows.append(f"""
              <tr>
                <td>{escape(str(seed))}</td>
                <td>{SOURCES[task["source"]]}</td>
                <td>{DIRECTIONS[task["direction"]]}</td>
                <td><span class="run-state {task["state"]}">{TASK_STATES[task["state"]]}</span></td>
                <td>{counts}</td>
                <td>{task["total"] if task["total"] is not None else "—"}</td>
                <td>{baseline}</td>
                <td>{error}</td>
              </tr>""")
        retry = ""
        can_resume = any(task["state"] in ("failed", "queued", "running") for task in run["tasks"])
        if token is not None and not offline and run["state"] in ("failed", "partial") and can_resume:
            retry = f"""
              <form method="post" action="/citation-retry">
                {token}{hidden("run_id", run["id"])}
                <button class="quiet compact" type="submit">继续失败组</button>
              </form>"""
        elif token is not None and run["state"] == "partial" and not offline and not scheduled:
            retry = '<p class="muted">可用顶部「采集一层引文」重新采集。</p>'
        error = f'<p class="error">{escape(run["error"])}</p>' if run["error"] else ""
        entries.append(f"""
          <li id="citation-run-{run["id"]}">
            <div class="run-line"><strong>{label} · v{run["version"]}</strong>
              <span class="run-state {run["state"]}">{CITATION_STATES[run["state"]]}</span></div>
            <div>{run["start"]} 至 {run["end"]} · #{run["id"]}</div>
            <div>{timing}</div>
            <div>{receipt}</div>{error}{frozen}
            <details><summary>{len(rows)} 组查询明细</summary>
              <div class="table-wrap"><table class="tasks">
                <thead><tr><th>种子</th><th>来源</th><th>方向</th><th>状态</th>
                  <th>采回/去重</th><th>报告数</th><th>来源首次完整检查</th><th></th></tr></thead>
                <tbody>{"".join(rows)}</tbody>
              </table></div>
            </details>
            {citation_work_details(run, topic_id, origin)}
            {retry}
          </li>
        """)
    return '<ol class="runs">' + "".join(entries) + "</ol>"


def run_history(runs, token, *, offline=False):
    entries = []
    for run in runs:
        version = run["version"]
        status = STATES[run["state"]]
        count = len(json.loads(run["pmids"])) if run["pmids"] is not None else None
        receipt = ""
        if run["state"] == "complete":
            added = str(run["new_count"])
            if isinstance(run, dict) and run.get("new_count_uncertain"):
                added = f"未知（已确认 {added}）"
            receipt = f'命中 {count} · 新增 {added}'
            if token is not None:
                receipt += f' · 书目更新 {run["changed_count"]}'
        elif count is not None:
            receipt = f'已取回 {run["next_offset"]} / {count} 篇'
        retry = ""
        if token is not None and run["state"] == "failed" and not offline:
            retry = f"""
              <form method="post" action="/retry">
                {token}{hidden("run_id", run["id"])}
                <button class="quiet compact" type="submit">继续任务</button>
              </form>
            """
        error = f'<p class="error">{escape(run["error"])}</p>' if run["error"] else ""
        entries.append(f"""
          <li id="run-{run["id"]}">
            <div class="run-line"><strong>{KINDS[run["kind"]]} · v{version}</strong>
              <span class="run-state {run["state"]}">{status}</span></div>
            <div>{window(run)} · #{run["id"]}</div>
            <div>{escape(run["finished_at"] or run["created_at"])} UTC</div>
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


def recommendation(paper, token, view_fields, version):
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
    if version and token is not None:
        reset = '<button class="quiet compact" name="reset" value="1">恢复自动建议</button>' if revisions else ""
        form = f"""
          <form action="/triage" method="post">
            {token}{hidden("work", paper["id"])}{hidden("version", version)}
            {view_fields}
            <label>阅读建议 <select name="tier">{choices}</select></label>
            <label>理由 <input name="reason" maxlength="1200"></label>
            <button class="quiet compact">保存修订</button>{reset}
          </form>"""
    details = ""
    if alternatives or form:
        details = f'<details data-section="triage"><summary>修订建议</summary>{f"<ul>{alternatives}</ul>" if alternatives else ""}{form}</details>'
    return f"""
      <div class="recommendation" data-tier="{tier}">
        <p><strong>{TIERS[tier]}</strong> · {source} · {escape(reason)}</p>
        {evidence}{failure}
        {details}
      </div>"""


def _zotero_needs_review(paper):
    return paper["identity"] == "review" or (paper["reading_conflict"] and not paper["shared_included"])


def _zotero_record(paper):
    sync = paper.get("zotero")
    state = sync["state"] if sync else "paused"
    if (sync and state not in ("queued", "paused") and not (sync["conflicting_key"] and state == "review")
            and any(sync[key] != paper[key] for key in ("pmid", "doi"))):
        return None, "paused"
    return sync, state


def _zotero_links(work_id, item_url, pdf):
    actions = []
    if item_url:
        actions.append(f'<a href="{escape(item_url)}">Zotero 条目</a>')
    if pdf:
        actions.append(f'<a href="/fulltext/{work_id}">打开 PDF</a>')
    return actions


def _recorded_zotero_item(paper, library):
    sync = zotero_binding(paper)
    if not sync:
        return None
    if library.startswith("users/"):
        # A saved username cannot prove that the Web Library belongs to the configured account.
        return f'/zotero-item/{paper["id"]}'
    key, url = sync["item_key"], sync["item_url"]
    group = re.fullmatch(r"groups/([1-9][0-9]*)", library)
    if not group or not isinstance(url, str):
        return None
    saved = re.fullmatch(
        rf"https://(?:www\.)?zotero\.org/groups/([A-Za-z0-9_.-]+)"
        rf"(?:/([A-Za-z0-9_][A-Za-z0-9_.-]*))?/items/{key}/?", url,
    )
    if not saved or saved[1] in (".", ".."):
        return None
    if (saved[1].isdigit() or saved[2]) and saved[1] != group[1]:
        return None
    # The API's public-group URL can contain only a slug. Use the bound group ID in the link.
    return f"https://www.zotero.org/{library}/items/{key}"


def zotero_recorded_status(paper, library):
    if _zotero_needs_review(paper):
        return ZOTERO_REVIEW
    if not library:
        return '<p class="metadata">Zotero 当前未配置。</p>'
    sync, state = _zotero_record(paper)
    links = []
    if not sync:
        status = "当前库尚无可用绑定记录"
    elif state in ("queued", "paused", "review", "not_found"):
        status = FULLTEXT[state]
    elif sync["conflicting_key"]:
        status = FULLTEXT["review"]
    else:
        status = FULLTEXT[state]
        item_url = _recorded_zotero_item(paper, library)
        pdf = zotero_binding(paper, pdf=True) is not None
        if state == "ready":
            status = "已有 PDF 附件记录，打开时核验" if pdf else FULLTEXT["paused"]
        links = _zotero_links(paper["id"], item_url, pdf)
    return (f'<p class="metadata">Zotero · {status}</p>'
            f'<div class="zotero-actions">{"".join(links)}</div>')


def zotero_status(paper, token, view_fields, zotero):
    if not zotero or (paper["decision"] != "included" and not paper["shared_included"]):
        return ""
    if _zotero_needs_review(paper):
        return ZOTERO_REVIEW
    if token is None:
        actions = _zotero_links(paper["id"], _recorded_zotero_item(paper, zotero.library),
                                zotero_binding(paper, pdf=True) is not None)
        return f'<div class="zotero-actions">{"".join(actions)}</div>' if actions else ""
    sync, state = _zotero_record(paper)
    actions = []
    detail = ""
    if sync and state not in ("queued", "paused"):
        if sync["conflicting_key"]:
            state = "review"
        pdf = zotero_binding(paper, pdf=True) is not None
        if state == "ready" and not pdf:
            state = "paused"
        actions = _zotero_links(paper["id"], _recorded_zotero_item(paper, zotero.library), pdf)
        detail = f' · {escape(sync["checked_at"])} UTC' if sync["checked_at"] else ""
        if sync["detail"]:
            detail += f' · {escape(sync["detail"])}'
    if state != "queued" and not zotero.api.denied and paper["decision"] == "included" and not paper["reading_conflict"]:
        fields = token + view_fields + hidden("work", paper["id"])
        label = "补同步" if state in ("failed", "unreadable", "review", "missing") else "核对 Zotero"
        actions.append(f'<form method="post" action="/zotero-sync">{fields}'
                       f'<button class="quiet compact">{label}</button></form>')
        if state == "missing" and zotero.free_pdf and not sync["fetch_pdf"]:
            actions.append(f'<form method="post" action="/zotero-fetch">{fields}'
                           '<button class="quiet compact">免费获取全文</button></form>')
    return (f'<p class="metadata">Zotero · {FULLTEXT[state]}{detail}</p>'
            f'<div class="zotero-actions">{"".join(actions)}</div>')


def article(paper, paths, token, view_fields, version, zotero=None, *, standard_url=None, topic_id=1):
    work_id = paper["id"]
    identifiers = " · ".join(value for value in (
        f'PMID {escape(paper["pmid"])}' if paper["pmid"] else "",
        f'DOI {escape(paper["doi"])}' if paper["doi"] else "",
        f'来源标识 {escape(paper["source_key"])}' if paper["source_key"] and not paper["pmid"]
        and not paper["doi"] else "") if value)
    date_text = escape(paper["date"] or "未提供")
    observed = escape(paper["first_observed_at"] + " UTC" if paper["first_observed_at"] else "未知")
    basis = f'（{escape(basis_label(paper["date_basis"]))}）' if paper["date_basis"] else ""
    journal = f' · {escape(paper["journal"])}' if paper["journal"] else ""
    status = paper["decision"]
    buttons = []
    for choice, label in LABELS.items():
        if choice != status or paper["reading_conflict"]:
            text = "恢复待筛" if choice == "pending" else label
            buttons.append(f'<button class="quiet compact" name="decision" value="{choice}">{text}</button>')
    trail = []
    arrival = paper["arrival"]
    if arrival in ("topic", "tracking", "citation"):
        kind = "pubmed" if arrival == "topic" else "citation"
        first_run = (paper["reader_run"] if token is None else
                     paper["first_topic_run"] if arrival == "topic" else paper["first_tracking_run"])
        paths = sorted(paths, key=lambda row: row["kind"] != kind or first_run not in row.get("run_ids", ()))
    for row in paths:
        if row["kind"] == "recommendation":
            trail.append("相关推荐 · 人工选入" if token is None
                         else '<a href="/recommendations">相关推荐 · 人工选入</a>')
            continue
        run_ids = "、".join(map(str, row["run_ids"]))
        if row["kind"] == "pubmed":
            trail.append(f'PubMed 检索 · {KINDS[row["run_kind"]]} · v{row["version"]} · {window(row)} · 轮次 {run_ids}')
        else:
            seed = row["seed_pmid"] or row["seed_doi"] or row["seed_title"]
            method = "定期跟踪 · " if row["scheduled"] else ""
            trail.append(f'{method}{SOURCES[row["source"]]} · {DIRECTIONS[row["direction"]]} · '
                         f'种子 {escape(str(seed))} · v{row["version"]} · {cited_window(row)} · 轮次 {run_ids}'
                         + f' · <a href="/graph?topic={topic_id}&amp;seed={row["seed_id"]}">引文图谱</a>'
                         + (f' · {citation_relation_text(row["relation"])}' if row.get("relation") else ""))
    other = ""
    if len(trail) > 1:
        items = "".join(f"<li>{value}</li>" for value in trail[1:])
        other = f'<details data-section="paths"><summary>另有 {len(trail) - 1} 条发现路径</summary><ul>{items}</ul></details>'
    badges = []
    if paper["bucket"]:
        badges.append(f'<span class="badge {paper["bucket"]}">{BUCKETS[paper["bucket"]]}</span>')
    sources = sorted({SOURCES[row["source"]] for row in paths if row["kind"] == "citation"})
    citation_date = " · 引用建立日期未知" if sources else ""
    intake_origin = ""
    if token is None:
        if not paper.get("reader_arrival"):
            intake_origin = " · 途径待核"
        elif paper["reader_arrival"] != "recommendation" and paper["reader_run"] is None:
            intake_origin = " · 首次入题轮次未知"
    for source in sources:
        badges.append(f'<span class="badge source">{escape(source)}</span>')
    conflict = ""
    if paper.get("reader_merge_review"):
        conflict = '<p class="conflict">历史归并待核，单课题只读入口暂不展示。</p>'
    if paper["identity"] == "review":
        note = paper["identity_note"] if token is not None else ""
        conflict += f'<p class="conflict">身份冲突待核：{escape(note or "标识指向不一致")}</p>'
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
    standard = (f'<p><a href="{escape(standard_url)}">查看标准版本及官方依据 · {NUMBER}</a></p>'
                if standard_url and matches_version(paper) else "")
    reading_conflict = ""
    if paper["reading_conflict"]:
        choices = "、".join(f'原条目 {row["origin_id"]} {LABELS[row["decision"]]}' for row in paper["reading_events"])
        hint = "请重新选择。" if token is not None else "请联系负责人核对。"
        reading_conflict = f'<p class="conflict">既有阅读决定有冲突，{hint}{choices}</p>'
    fulltext = zotero_status(paper, token, view_fields, zotero)
    if 'href="/fulltext/' not in fulltext:
        fulltext += '<p class="metadata">暂无可打开的全文 · 未关联或尚无已核验的 PDF</p>'
    notes = escape(paper.get("notes") or "暂无课题笔记")
    decision_form = ""
    if token is not None:
        notes += f"""<form method="post" action="/note">
          {token}{view_fields}{hidden("work", work_id)}
          <label>追加课题笔记<textarea name="body" required maxlength="2000"></textarea></label>
          <button class="quiet compact">添加笔记</button></form>"""
        decision_form = f"""
          <form action="/decision" method="post">
            {token}{hidden("work", work_id)}{view_fields}
            {hidden("revision", paper["reading_revision"])}
            {"".join(buttons)}
          </form>"""
    return f"""
      <li class="paper">
        <div class="paper-copy" id="work-{work_id}">
          <h3>{heading}</h3>
          <p class="metadata">发表日期 {date_text}{basis}{journal} · {identifiers}</p>
          <p class="metadata">首次入题 {observed}{intake_origin}{citation_date}</p>
          <p class="badges">{"".join(badges)}</p>
          {conflict}
          {classification_editor(paper, token, view_fields)}
          {standard}
          {recommendation(paper, token, view_fields, version)}
          <p class="path">{trail[0] if trail else "发现路径待核（所选范围无记录）"}</p>
          {other}
          <p class="abstract"><strong>摘要</strong>　{escape(paper.get("abstract") or "当前可读题录未提供摘要。")}</p>
          {fulltext}
          <details class="notes" data-section="notes"><summary>课题笔记</summary>{notes}</details>
        </div>
        <div class="triage">
          <span class="decision {status}">{LABELS[status]}</span>
          {reading_conflict}
          {decision_form}
        </div>
      </li>
    """


def reading_tools(store, visible, token, fields):
    batch = log = ""
    if token:
        if visible:
            batch = f"""<form id="batch" action="/batch" method="post">
              {token}{fields}<output>勾选后批量处理</output>
              <button class="quiet compact" name="decision" value="included">批量收录</button>
              <button class="quiet compact" name="decision" value="skipped">批量略过</button></form>"""
        entries = []
        for action in store.reading_actions():
            changes = "、".join(
                f'#{item["work"]} {LABELS[item["before"]]} → {LABELS[item["after"]]}'
                + ("（冲突待核）" if item["restored_conflict"] else "") for item in action["changes"])
            undo = ""
            if action["undo_of"]:
                undo = f'撤销了 #{action["undo_of"]}'
            elif action["undone"]:
                undo = "已撤销"
            else:
                undo = f"""<form action="/undo" method="post">{token}{fields}{hidden("action", action["id"])}
                  <button class="quiet compact">撤销 #{action["id"]}</button></form>"""
            entries.append(f'<div>操作 #{action["id"]} · {action["created_at"]} UTC<br>{changes} {undo}</div>')
        if entries:
            log = entries[0] + '<details><summary>本课题最近操作（最多 20 条）</summary>' + "".join(entries[1:]) + '</details>'
    candidates = []
    for paper in visible:
        work = paper["id"]
        box = (f'<input type="checkbox" form="batch" name="revision" value="{paper["reading_revision"]}" '
               f'aria-label="选择文献 #{work}">' if token else "")
        candidates.append(f"""<div class="candidate">{box}
          <a href="#work-{work}"><small>#{work} · {TIERS[effective_tier(paper)]} · {LABELS[paper["decision"]]}</small>
          {escape(paper["title"] or "（来源未提供题名）")}</a></div>""")
    return f'<div class="operations">{batch}{log}</div><div id="candidates">{"".join(candidates)}</div>'


def tracking_schedule(store, seeds, *, interval, offline, timer):
    tracked = [seed for seed in seeds if seed["tracking"]]
    if offline:
        builtin = "当前入口离线，内建定期前向引文已暂停。"
    elif interval:
        cadence = "24 小时" if interval == TRACKING_INTERVAL else f"{interval:,} 秒"
        builtin = f"内建跟踪每 {cadence}检查一次已标记种子，入队时固定主题版本和跟踪名单。"
        if tracked:
            due = store.tracking_deadline(interval)
            if due and due > datetime.now(UTC):
                builtin += f' 下次内建计划 {due:%Y-%m-%d %H:%M:%S}（UTC）。'
            else:
                builtin += " 下次内建时间尚未确认。"
        else:
            builtin += " 当前课题暂无已标记种子。"
    else:
        builtin = "" if timer else "内建定期前向引文已暂停。"
    built_in_status = f'<p class="muted">{builtin}</p>' if builtin else ""
    if timer is None:
        return built_in_status + '<p class="muted">本课题未绑定外部单篇引文排期。</p>'

    pmid = timer.pmid
    status = None if offline else timer.read(store.path, eligible=any(seed["pmid"] == pmid for seed in tracked))
    baseline, natural = store.single_seed_tracking_receipts(pmid, status.natural_run if status else None)
    if status is None:
        schedule = "当前入口离线，未核对外部排期。"
        receipt = "离线模式未核对自然运行回执。"
    else:
        schedule = {
            "active": "外部单篇排期生效。",
            "no_future": "计时器在运行，当前无可信的下次计划时间。",
            "disabled": "外部单篇排期已停用。",
            "ineligible": "当前课题版本的该文献未标记跟踪，外部单篇排期对其不生效。",
            "unavailable": "当前无法核实外部单篇排期。",
        }[status.state]
        if status.cadence:
            schedule += f" {status.cadence}。"
        if status.next_due and status.next_due > datetime.now(UTC):
            schedule += f" 下次计划 {status.next_due:%Y-%m-%d %H:%M %Z}。"
        elif status.state == "active":
            schedule = "计时器在运行，下次计划时间待刷新确认。"
        if natural:
            history_url = escape(inbox_url(topic_id=store.topic_id, citation_detail=natural["id"]))
            finished = f' · 结束 {escape(natural["finished_at"])}' if natural["finished_at"] else ""
            counts = (f' · 去重 {natural["observed_works"]} 篇 · 首次入题 {natural["first_intakes"]} 篇'
                      if natural["coverage"]["complete"] and not natural["unknown_intakes"] else "")
            receipt = (f'<a href="{history_url}#citation-run-{natural["id"]}">轮次 #{natural["id"]}</a>'
                       f' · {CITATION_STATES[natural["state"]]}'
                       f' · 该轮计划 {escape(natural["scheduled_at"])}{finished}{counts}')
        elif status.last_trigger == 0:
            receipt = "暂无自然运行回执。"
        elif status.last_trigger:
            trigger = datetime.fromtimestamp(status.last_trigger / 1_000_000, UTC)
            receipt = f"最近自然触发 {trigger:%Y-%m-%d %H:%M:%S}（UTC），该次引文回执暂无法核实。"
        else:
            receipt = "当前无法核实自然运行回执。"

    baseline_text = "暂无可核实的单篇跨源基线。"
    if baseline:
        history_url = escape(inbox_url(topic_id=store.topic_id, citation_detail=baseline["id"]))
        counts = baseline.get("finished_counts")
        candidates, first = ((counts["candidates"], counts["new_count"]) if counts else
                             (baseline["observed_works"], baseline["first_intakes"]))
        intake = f'{first} 篇'
        if not counts and baseline["unknown_intakes"]:
            intake = f'未知（已确认 {intake}）'
        baseline_text = (f'<a href="{history_url}#citation-run-{baseline["id"]}">轮次 #{baseline["id"]}</a>'
                         f' · 跨源去重 {candidates} 篇 · 首次入题 {intake}')
    return f"""{built_in_status}
      <section id="external-citation-schedule" aria-label="单篇引文排期">
        <p><strong>外部单篇跟踪 · PMID {escape(pmid)}</strong><br>{escape(schedule)}</p>
        <p><strong>引文基线</strong> · {baseline_text}</p>
        <p><strong>最近自然运行回执</strong> · {receipt}</p>
      </section>"""


def page(store, selected, csrf, message="", error=False, interval=0, *, history=False,
         model_version=None, offline=False, tracking_interval=0, citation_timer=None, arrival="all", zotero=None,
         literature_type="all", tags=(), citation_detail=None, origin=""):
    read_only = csrf is None
    day = datetime.now(UTC).date()
    topic, _, papers, runs, paths, collected, citation_runs = store.view(
        "all", history=history, model_version=model_version, zotero_library=zotero.library if zotero else None,
        with_citations=True, citation_detail=citation_detail, refresh=not origin)
    required = set(tags)
    papers = [paper for paper in papers if required.issubset(paper["tags"])]
    selected_works = {paper["id"] for paper in papers if selected in ("all", paper["decision"], effective_tier(paper))}
    arrival_papers = [paper for paper in papers if paper["id"] in selected_works
                      and literature_type in ("all", paper["literature_type"])]
    arrivals = Counter(paper["arrival"] for paper in arrival_papers)
    arrivals["all"] = len(arrival_papers)
    arrivals["period"] = sum((paper["first_observed_at"] or "")[:10] == str(day) for paper in arrival_papers)
    if arrival == "period":
        papers = [paper for paper in papers if (paper["first_observed_at"] or "")[:10] == str(day)]
    elif arrival != "all":
        papers = [paper for paper in papers if paper["arrival"] == arrival]
    seeds = store.seeds(topic["version"]) if topic else []
    token = hidden("csrf", csrf) + hidden("topic", store.topic_id) if not read_only else None
    base_fields = (hidden("filter", selected) + hidden("scope", "history" if history else "current")
                   + hidden("arrival", arrival))
    back = ""
    if origin:
        back = f'<a href="/today?{escape(origin)}#results">返回今日发现</a>'
        base_fields += hidden("origin", origin)
    view_fields = base_fields + "".join(hidden(*field) for field in classification_params(literature_type, tags))
    revision = f'v{topic["version"]}' if topic else ""
    version = f'<span class="version">{revision}</span>' if topic and not history else ""
    if history and topic:
        version = f'<span class="history-topic">{escape(topic["name"])}</span>'
    name = "历史累计文献" if history else escape(topic["name"]) if topic else (
        "课题收件箱" if read_only else "设置主题")
    active = any(run["state"] in ("queued", "running") for run in runs) or any(
        run["state"] in ("queued", "running") for run in citation_runs)
    start = ""
    if topic and not history and not offline and not read_only:
        disabled = "disabled" if active else ""
        start = f"""
          <form action="/backfill" method="post">
            {token}{hidden("version", topic["version"])}
            <button class="primary" type="submit" {disabled}>按已保存窗口回溯</button>
          </form>
          <form action="/incremental" method="post">
            {token}{hidden("version", topic["version"])}
            <button class="quiet" type="submit" {disabled}>检查增量</button>
          </form>
        """
    citation = ""
    if topic and not history and not offline and not read_only:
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
    if zotero and zotero.api.denied and not read_only:
        alert += '<p role="status" class="notice error">Zotero 已拒绝访问。修复权限后请重启收件箱。</p>'
    typed = [paper for paper in papers if literature_type in ("all", paper["literature_type"])]
    counts = Counter(paper["decision"] for paper in typed)
    filters = []
    tier_counts = Counter(effective_tier(paper) for paper in typed)
    for key, label in FILTERS.items():
        number = len(typed) if key == "all" else tier_counts.get(key, 0) if key in TIERS else counts.get(key, 0)
        current = 'aria-current="page"' if selected == key else ""
        href = escape(inbox_url(key, history=history, arrival=arrival, topic_id=store.topic_id, origin=origin,
                               literature_type=literature_type, tags=tags))
        filters.append(f'<a href="{href}" {current}>{label} <span>{number}</span></a>')
    scopes = []
    for cumulative, label in ((False, f"当前版本 {revision}".strip()), (True, "历史累计")):
        current = 'aria-current="page"' if history == cumulative else ""
        href = escape(inbox_url(history=cumulative, arrival=arrival, topic_id=store.topic_id, origin=origin,
                               literature_type=literature_type, tags=tags))
        scopes.append(f'<a href="{href}" {current}>{label}</a>')
    entries = []
    for key, label in ARRIVALS.items():
        current = 'aria-current="page"' if key == arrival else ""
        href = escape(inbox_url(selected, history=history, arrival=key, topic_id=store.topic_id, origin=origin,
                               literature_type=literature_type, tags=tags))
        entries.append(f'<a href="{href}" {current}>{label} <span>{arrivals[key]}</span></a>')
    reporting = [paper for paper in papers if paper["id"] in selected_works]
    scope_period = f"首次进入课题 [{day}, {day + ONE_DAY}) UTC" if arrival == "period" else "所选范围内累计"
    scope_topic = topic["name"] if topic else "课题" if read_only else topic_label(store.topic_id)
    scope_version = "历史累计" if history else f"当前版本 {revision}".strip()
    stats = classification_panel(
        reporting, literature_type=literature_type, tags=tags, fields=hidden("topic", store.topic_id) + base_fields,
        scope=f"{scope_topic} · {scope_version} · {ARRIVALS[arrival]} · {FILTERS[selected]} · {scope_period}",
        list_url=lambda key: inbox_url(selected, history=history, arrival=arrival, topic_id=store.topic_id, origin=origin,
                                       literature_type=key, tags=tags))
    visible = [paper for paper in reporting if literature_type in ("all", paper["literature_type"])]
    rank = {tier: index for index, tier in enumerate(TIERS)}
    visible.sort(key=lambda paper: rank[effective_tier(paper)])
    standard_query = urlencode([
        ("topic", store.topic_id), ("scope", "history" if history else "current"),
        ("filter", selected), ("arrival", arrival),
        *classification_params(literature_type, tags),
    ])
    rows = "".join(article(p, paths.get(p["id"], ()), token, view_fields,
                           topic["version"] if topic else None, zotero,
                           topic_id=store.topic_id, standard_url=f"{DETAIL_PATH}?{standard_query}") for p in visible)
    if rows:
        inbox = f'<ul class="paper-list">{rows}</ul>'
    else:
        if literature_type != "all" or tags:
            action = "此筛选下暂无文献。"
        elif arrival != "all":
            action = "此入口和筛选下暂无新增候选。"
        elif counts:
            action = "此筛选下暂无文献。"
        elif history:
            action = "各版本累计暂无文献。"
        elif not topic and not read_only:
            action = "保存主题并发起回溯后，PubMed 书目会出现在这里。"
        elif not topic:
            action = "暂无候选文献。"
        elif not collected:
            action = f"{revision} 尚未完成回溯或引文采集，完成后将显示候选文献。"
        else:
            action = f"{revision} 已完成采集，暂无命中文献。"
        inbox = f'<p class="empty">{action}</p>'
    hint = '<p class="scope-hint">汇总各版本命中。发现路径标明检索版本、来源、种子和方向，筛选决定按文献保留。</p>' if history else ""
    heading = "历次命中" if history else "当前版本命中"
    context = inbox_url(selected, history=history, arrival=arrival, topic_id=store.topic_id, origin=origin,
                        literature_type=literature_type, tags=tags)
    refresh = escape(context)
    schedule = f"定时更新每 {interval:,} 秒检查一次，首次回溯完成后启用。" if interval else "定时更新未启用。"
    demo = ""
    if not topic and store.topic_id == 1 and not read_only:
        demo = f'<form action="/demo" method="post">{token}<button class="quiet">载入公开示例</button></form>'
    screening = ""
    if topic:
        rule = f"离线题名规则（{VERSION}）"
        status = f"已配置本机模型，处理中的条目先显示{rule}，可刷新查看进度。"
        if not model_version:
            status = f"当前未配置本机模型。使用{rule}或已保存的模型判断，每篇标明实际依据。"
        if offline:
            status += " 离线试用已暂停网络采集。"
        retry = ""
        if not read_only and (model_version or any(p["triage"]["error"] for p in papers)):
            retry = f"""<form action="/triage-retry" method="post">
                {token}{hidden("version", topic["version"])}{view_fields}
                <button class="quiet compact">重试失败的初筛</button>
              </form>"""
        screening = f'<div class="scope-hint">{status} <a href="{refresh}">刷新</a>{retry}</div>'
    default = inbox_url(topic_id=store.topic_id if read_only else 1)
    navigation = Navigation(read_only, bool(topic), context if context != default else None)
    links = []
    overview_html = overview(store, day, read_only=read_only, links=links, origin=origin)
    citation_hint = ""
    if not read_only:
        timer = citation_timer if citation_timer and citation_timer.topic_id == store.topic_id else None
        citation_hint = tracking_schedule(store, seeds, interval=tracking_interval, offline=offline, timer=timer)
        if not offline:
            citation_hint = '<p class="muted">手动采集查询参考文献与前向引用。</p>' + citation_hint
    schedule_hint = "" if read_only else f'<p class="muted">{schedule}</p>'
    return f"""<!doctype html>
<html lang="zh-Hans">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Research Radar · {name}</title>
  <script src="/theme.js"></script><link rel="stylesheet" href="/style.css">
</head>
<body>
  {navigation.header("收件箱")}
  <div class="shell">{back}</div>
  <main class="shell">
    <script defer src="/reading.js"></script>
    <dialog id="commands" aria-label="全局搜索与命令">
      <button class="quiet compact" type="button">关闭</button>
      <label>搜索可读课题的历史文献<input type="search" placeholder="题名、PMID 或 DOI" autofocus></label>
      <div class="commands"></div><div class="results" aria-live="polite"></div>
    </dialog>
    <dialog id="preview" aria-label="文献预览">
      <button class="quiet compact" type="button">关闭预览</button><div></div>
    </dialog>
    <header class="topic-heading">
      <div><h1>{name}</h1>{version}</div>
      <button id="search" class="quiet" hidden>搜索与命令　⌘ / Ctrl K</button>
      {assistant_panel(store.topic_id)}{start}{citation}
    </header>
    {alert}
    <nav class="scope-nav" aria-label="文献范围">{"".join(scopes)}</nav>
    <div class="reader" data-topic="{store.topic_id}" data-context="{refresh}">
      <nav class="topics panel" aria-label="切换课题"><h2>我的课题</h2>{"".join(links)}
        <a href="#overview-title">主题总览</a><a href="#settings">配置与记录</a>
      </nav>
      <section class="inbox" aria-labelledby="inbox-title">
        <header class="inbox-heading"><h2 id="inbox-title">{heading}</h2><nav aria-label="筛选状态">{"".join(filters)}</nav></header>
        <nav class="scope-nav" aria-label="新增入口">{"".join(entries)}</nav>
        {hint}
        <details class="classification-tools"{" open" if tags or literature_type != "all" else ""}>
          <summary>文献分类统计与筛选 · {len(visible)} 篇</summary>{stats}
        </details>
        {reading_tools(store, visible, token, view_fields)}
      </section>
      <section class="panel reading" aria-label="文献详情" tabindex="-1">
        <a href="#candidates">返回列表</a>
        <div class="controls" hidden>
          <button class="quiet compact" data-key="k">上一篇 K</button>
          <button class="quiet compact" data-key="j">下一篇 J</button>
          <button class="quiet compact" data-key=" ">预览 空格</button>
          <small>{"A 收录 · X 略过 · Z 撤销 · " if token else ""}P 全文</small>
        </div>
        {inbox}
      </section>
    </div>
    {screening}
    {overview_html}
    <div class="workspace" id="settings">
      <aside aria-label="收件箱导航、配置及采集记录">
        <nav class="panel" aria-label="收件箱板块">
          <a href="#overview-title">我的研究课题</a><a href="{navigation.link(STANDARDS_PATH)}">标准</a>
          <ul class="standards-directions" aria-label="标准方向">{direction_links(navigation.link)}</ul>
        </nav>
        <section class="panel">
          <div class="panel-heading"><h2>当前主题设置</h2>{demo}</div>
          {topic_form(topic, token)}
        </section>
        {seed_panel(topic, seeds, token, view_fields)}
        <section class="panel" id="citation-panel">
          <div class="panel-heading"><h2>一层引文采集</h2><a href="{refresh}">刷新</a></div>
          {citation_hint}
          {citation_history(citation_runs, token, topic_id=store.topic_id, offline=offline, origin=origin)}
        </section>
        <section class="panel">
          <div class="panel-heading"><h2>PubMed 采集记录</h2><a href="{refresh}">刷新</a></div>
          {schedule_hint}
          {run_history(runs, token, offline=offline)}
        </section>
      </aside>
    </div>
  </main>
</body>
</html>"""
