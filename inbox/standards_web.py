"""Read-only public standards metadata for the inbox."""

import re
import unicodedata
from dataclasses import dataclass
from html import escape
from urllib.parse import parse_qsl, urlencode, urlsplit

STANDARDS_PATH = "/standards"
DIRECTION_PATH = f"{STANDARDS_PATH}/fecal-transplant"
DETAIL_PATH = f"{DIRECTION_PATH}/gb-t-41910-2022"
PROBIOTICS_PATH = f"{STANDARDS_PATH}/probiotics"
PROBIOTICS_DETAIL_PATH = f"{PROBIOTICS_PATH}/bs-iso-19344-2015"
GUT_TESTING_PATH = f"{STANDARDS_PATH}/gut-testing"
GUT_TESTING_DETAIL_PATH = f"{GUT_TESTING_PATH}/pd-cen-ts-17626-2021"

DIRECTION = "粪菌移植相关"
NUMBER = "GB/T 41910-2022"
NAME = "洗涤粪菌质量控制和粪菌样本分级"
STATUS = "现行"
PUBLISHERS = "国家市场监督管理总局、国家标准化管理委员会"
PUBLISHED_AND_EFFECTIVE = "2022-10-12"
CHECKED = "2026-12-11"
OFFICIAL = "https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=FE0C66561094B162C613B00CC233FB94"
BSI_NUMBER = "BS ISO 19344:2015"
BSI_STATUS = "Current"
BSI_OFFICIAL = "https://knowledge.bsigroup.com/products/milk-and-milk-products-starter-cultures-probiotics-and-fermented-products-quantification-of-lactic-acid-bacteria-by-flow-cytometry"
GUT_TESTING_NUMBER = "PD CEN/TS 17626:2021"
GUT_TESTING_STATUS = "Current"
GUT_TESTING_OFFICIAL = "https://knowledge.bsigroup.com/products/molecular-in-vitro-diagnostic-examinations-specifications-for-pre-examination-processes-for-human-specimen-isolated-microbiome-dna"
PLAN = "20213264-T-469"
PLAN_SOURCE = "https://std.samr.gov.cn/gb/search/gbDetailed?mode=plan&id=YQeTonu%2FIAA%3D"

STANDARD_DIRECTIONS = (
    (DIRECTION_PATH, DIRECTION),
    (PROBIOTICS_PATH, "益生菌相关"),
    (GUT_TESTING_PATH, "肠菌检测"),
)


PUBLICATION_STATES = {
    "published": "已发布",
    "consultation": "征求意见",
    "unknown": "未知",
}
FILTER_STATES = ("all", "published", "consultation")


@dataclass(frozen=True)
class StandardRecord:
    path: str
    direction: str
    number: str
    name: str
    publication: str
    publisher: str
    published: str
    official: str
    official_label: str
    effectiveness: str = "未知"
    category: str = "未知"
    scope: str = "未知"
    effective_date: str = ""
    adoption: str = ""
    plan: str = ""
    plan_source: str = ""
    docket: str = ""
    publication_note: str = ""
    effectiveness_source: str = ""


@dataclass(frozen=True)
class VersionRelation:
    """A publisher-attested relation, not an inferred title/date match."""

    proposal: str
    final: str
    citation: str
    source: str
    revision_scope: str


@dataclass(frozen=True)
class StandardsCatalog:
    records: tuple[StandardRecord, ...]
    relations: tuple[VersionRelation, ...] = ()

    def __post_init__(self):
        records = {record.path: record for record in self.records}
        if len(records) != len(self.records):
            raise ValueError("重复的标准详情地址")
        for record in self.records:
            if (record.direction not in dict(STANDARD_DIRECTIONS)
                    or not record.path.startswith(record.direction + "/")
                    or record.publication not in PUBLICATION_STATES):
                raise ValueError("无效的标准记录")
        pairs = set()
        for relation in self.relations:
            proposal, final = records.get(relation.proposal), records.get(relation.final)
            pair = (relation.proposal, relation.final)
            if (not proposal or not final or proposal.direction != final.direction
                    or proposal.publication != "consultation" or final.publication != "published"
                    or not all((relation.citation, relation.source, relation.revision_scope))
                    or pair in pairs):
                raise ValueError("关联版本须有明确记录及发布方依据")
            pairs.add(pair)

    @property
    def paths(self):
        return frozenset((STANDARDS_PATH, *(path for path, _ in STANDARD_DIRECTIONS),
                          *(record.path for record in self.records)))


DEFAULT_CATALOG = StandardsCatalog((
    StandardRecord(
        DETAIL_PATH, DIRECTION_PATH, NUMBER, NAME, "published", PUBLISHERS,
        PUBLISHED_AND_EFFECTIVE, OFFICIAL, f"全国标准信息公共服务平台 · {NUMBER}",
        effectiveness=f"{STATUS}（中国国家标准 {NUMBER}）", category="推荐性国家标准",
        scope="洗涤粪菌的质量控制及粪菌样本分级（按官方登记题名概述）。",
        effective_date=PUBLISHED_AND_EFFECTIVE,
        plan=f"{PLAN}（已发布为 {NUMBER}）", plan_source=PLAN_SOURCE,
    ),
    StandardRecord(
        PROBIOTICS_DETAIL_PATH, PROBIOTICS_PATH, BSI_NUMBER,
        "乳及乳制品中的乳酸菌流式计数", "published", "英国标准协会（BSI）", "2015-12-31",
        BSI_OFFICIAL, f"BSI 官方目录 · {BSI_NUMBER}",
        effectiveness=f"现行（{BSI_STATUS}，指英国版 {BSI_NUMBER}）", category="标准",
        scope="乳及乳制品中的发酵剂、益生菌和发酵产品，采用流式细胞术定量乳酸菌；非所有菌群样品的通用计数依据。",
        adoption="ISO 19344:2015（未独立核对国际版状态）",
    ),
    StandardRecord(
        GUT_TESTING_DETAIL_PATH, GUT_TESTING_PATH, GUT_TESTING_NUMBER,
        "人体样本微生物组 DNA 检测前质量控制", "published", "英国标准协会（BSI）", "2021-05-31",
        GUT_TESTING_OFFICIAL, f"BSI 官方目录 · {GUT_TESTING_NUMBER}",
        effectiveness=f"现行（{GUT_TESTING_STATUS}，指 BSI 目录中的 {GUT_TESTING_NUMBER}）", category="技术规范",
        scope="含人体粪便在内的样本用于微生物组 DNA 检测前的质量控制；不涉及测序结果分析、临床解释或诊断阈值。",
    ),
))
# Existing public-route contract; fixture records never enter this set.
STANDARDS_PAGES = DEFAULT_CATALOG.paths


def direction_links(link=lambda path: path):
    return "".join(f'<li><a href="{link(path)}">{label}</a></li>' for path, label in STANDARD_DIRECTIONS)


def directory_params(return_url):
    # Only the authorized, server-generated inbox URL is passed in here.
    # The daily discovery return target belongs to the inbox, not directory filters.
    params = [(key, value) for key, value in parse_qsl(urlsplit(return_url or "").query)
              if key != "origin"]
    # inbox_url omits topic=1 in canonical inbox links. Keep it explicit
    # on standards routes so subsequent navigation retains the context.
    if return_url and not any(key == "topic" for key, _ in params):
        params.append(("topic", "1"))
    return params


def directory_url(path, status="all", return_url=None):
    params = directory_params(return_url)
    if status != "all":
        params.append(("status", status))
    return escape(path + ("?" + urlencode(params) if params else ""))


def standard_fields(record):
    def field(label, value):
        return f"<dt>{label}</dt><dd>{escape(value or '未知')}</dd>"

    def date_field(label, value):
        return f'<dt>{label}</dt><dd><time datetime="{escape(value)}">{escape(value)}</time></dd>'

    def source_field(label, url, title):
        return f'<dt>{label}</dt><dd><a href="{escape(url)}">{escape(title)}</a></dd>'

    return '<dl class="panel standard-fields">' + "".join((
        field("文件编号", record.number),
        field("发布状态", PUBLICATION_STATES[record.publication]),
        field("文件类别", record.category),
        field("现行效力", record.effectiveness),
        source_field("效力补充依据", record.effectiveness_source, "发布方后续说明")
        if record.effectiveness_source else "",
        field("发布单位", record.publisher),
        date_field("发布日期", record.published) if record.published else field("发布日期", "未知"),
        date_field("实施日期", record.effective_date) if record.effective_date else "",
        field("案号", record.docket) if record.docket else "",
        field("发布说明", record.publication_note) if record.publication_note else "",
        field("等同采用", record.adoption) if record.adoption else "",
        field("适用范围", record.scope),
        date_field("正式目录核对日期" if record.path == DETAIL_PATH else "核对日期", CHECKED),
        source_field("正式版依据" if record.publication == "published" else "文件依据",
                     record.official, record.official_label),
        source_field("关联计划（非草案）", record.plan_source, record.plan) if record.plan else "",
    )) + "</dl>"


def related_versions(catalog, record, link):
    records = {item.path: item for item in catalog.records}
    items = []
    for relation in catalog.relations:
        if record.path == relation.proposal:
            label, other = "关联正式版", records[relation.final]
        elif record.path == relation.final:
            label, other = "关联提案", records[relation.proposal]
        else:
            continue
        items.append(f"""<li><a href="{link(other.path)}">{label} · {escape(other.number)} {escape(other.name)}</a>
          <p>发布方关联依据：<a href="{escape(relation.source)}">{escape(relation.citation)}</a></p>
          <p>修订范围：{escape(relation.revision_scope)}</p></li>""")
    content = ('<ul class="standard-related-list">' + "".join(items) + "</ul>" if items
               else '<p class="muted">暂无有发布方依据的关联版本。</p>')
    return f'<section class="panel standard-related"><h2>关联版本</h2>{content}</section>'


def direction_page(path, catalog, status, return_url):
    choices = []
    for value in FILTER_STATES:
        label = "全部" if value == "all" else PUBLICATION_STATES[value]
        current = ' aria-current="true"' if value == status else ""
        choices.append(f'<a href="{directory_url(path, value, return_url)}"{current}>{label}</a>')
    records = [record for record in catalog.records if record.direction == path
               and (status == "all" or record.publication == status)]
    entries = "".join(f"""<li><a href="{directory_url(record.path, status, return_url)}">{escape(record.number)} {escape(record.name)}</a>
      <p>发布状态：{PUBLICATION_STATES[record.publication]} · 现行效力：{escape(record.effectiveness or "未知")}</p>
      <p>文件类别：{escape(record.category or "未知")}</p><p>适用范围：{escape(record.scope or "未知")}</p></li>""" for record in records)
    results = f'<ul class="panel standards-list">{entries}</ul>' if entries else '<p class="panel empty">没有符合当前发布状态的文件。</p>'
    clear = directory_url(path, "all", return_url)
    return f"""<section class="panel standard-filter">
      <h2>发布状态筛选</h2>
      <nav aria-label="发布状态筛选">{"".join(choices)}<a href="{clear}">清除筛选</a></nav>
      <p class="muted">共 {len(records)} 项；发布状态不等同于现行效力。征求意见包括历史提案，不表示仍开放征求意见。</p>
    </section>{results}"""


def matches_version(paper):
    """Require the effective standard classification and an explicit version title.

    A title that merely mentions the number, or a publication date, is not
    evidence of identity. Only the known number (optionally with its official
    title) is accepted; do not infer draft or other version information.
    """
    if (paper["literature_type"] != "standard" or paper["identity"] != "resolved"
            or paper.get("reader_merge_review")):
        return False
    title = unicodedata.normalize("NFKC", paper["title"] or "")
    title = re.sub(r"\s+", "", title).replace("–", "-").replace("—", "-").upper()
    number = re.escape(NUMBER.replace(" ", ""))
    name = re.escape(NAME)
    return bool(re.fullmatch(
        rf"(?:国家标准)?(?:{number}(?:[:：]?{name})?|{name}[:：]?{number}|{name}\({number}\)|{number}\({name}\))",
        title,
    ))


def directory_review(record, review):
    from .standards_review import SOURCES, source_id_for_detail

    source_id = source_id_for_detail(record.path)
    if source_id is None or SOURCES[source_id].url != record.official:
        return ""
    source = SOURCES[source_id]
    if review and review["source_id"] != source_id:
        review = None

    labels = {"running": "检查中（若中断可重新检查）", "baseline": "成功 · 建立基线",
              "unchanged": "成功 · 与正式记录一致", "changed": "成功 · 发现待复核差异",
              "read_failed": "读取失败", "missing_fields": "缺失或无效关键字段",
              "superseded": "已被后续检查取代"}

    def show_attempt(row):
        if not row:
            return "暂无"
        result = escape(labels[row["state"]])
        mode = "隔离回放（测试输入）" if row["mode"] == "replay" else "直接读取"
        result += f" · {mode} · 开始 {escape(row['started_at'])}"
        if row["finished_at"]:
            result += f" · 完成 {escape(row['finished_at'])}"
        if row["error"]:
            result += f" · {escape(row['error'])}"
        if row["raw_sha256"]:
            result += f"<br>输入 SHA-256：<code>{escape(row['raw_sha256'])}</code>"
        return result

    latest = review["latest_attempt"] if review else None
    success = review["last_success"] if review else None
    match = review["last_match"] if review else None
    changes = review["changes"] if review else []
    evidence = f'<a href="{escape(source.url)}">发布方公开目录</a>'
    warning = ('<p><strong>隔离回放（测试输入）</strong>：以下回执不代表实时官方状态。</p>'
               if latest and latest["mode"] == "replay" else "")
    observed = ""
    if success:
        fields = "".join(f"<dt>{label}</dt><dd>{escape(success['observed'][key])}</dd>"
                         for key, label in source.fields.items())
        observed = f'<h3>最近成功观察的元数据（非正式目录修订）</h3><dl class="standard-fields">{fields}</dl>'
    items = []
    for change in changes:
        differences = "".join(f"<li>{label}：前值 {escape(change['previous'][key])} → "
                              f"观察值 {escape(change['observed'][key])}</li>"
                              for key, label in source.fields.items()
                              if change["previous"][key] != change["observed"][key])
        active = success and success["change_id"] == change["id"]
        items.append(f"<li><strong>待复核 #{change['id']}</strong>"
                     f" · {'最近成功仍观察到此差异' if active else '历史观察差异'}"
                     f" · 首次回执 #{change['first_check_id']} · {escape(change['first_observed_at'])} · {evidence}"
                     f"<br>输入 SHA-256：<code>{escape(change['first_sha256'])}</code>"
                     f"<ul>{differences}</ul></li>")
    pending = "<ul>" + "".join(items) + "</ul>" if items else "<p>暂无待复核差异。</p>"
    return f"""<section class="panel standard-review">
      <h2>发布方目录复查</h2>{warning}
      <p>依据：{evidence}。下列观察不自动修改上方正式目录或版本关系。</p>
      <dl class="standard-fields">
        <dt>本次检查</dt><dd>{show_attempt(latest) if latest else '未检查'}</dd>
        <dt>最近成功检查</dt><dd>{show_attempt(success)}</dd>
        <dt>最近与正式记录一致</dt><dd>{show_attempt(match)}</dd>
      </dl>{observed}
      <h3>待复核差异</h3>{pending}
    </section>"""


def standards_page(path, *, catalog=DEFAULT_CATALOG, status="all", return_url=None, review=None, header=""):
    def link(target):
        return directory_url(target, status, return_url)

    directions = dict(STANDARD_DIRECTIONS)
    if path == STANDARDS_PATH:
        title, parents = "标准", ""
        body = f'<ul class="panel standards-list">{direction_links(link)}</ul>'
    elif path in directions:
        title, parents = directions[path], f'<a href="{link(STANDARDS_PATH)}">标准</a>'
        body = direction_page(path, catalog, status, return_url)
    else:
        record = next(record for record in catalog.records if record.path == path)
        title = record.name
        parents = (f'<a href="{link(STANDARDS_PATH)}">标准</a>'
                   f'<a href="{link(record.direction)}">{directions[record.direction]}</a>')
        body = standard_fields(record) + directory_review(record, review) + related_versions(catalog, record, link)
    back = (f'<a href="{escape(return_url)}">返回原课题</a>' if return_url
            else '<a href="/">返回收件箱</a>')
    return f"""<!doctype html>
<html lang="zh-Hans"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Research Radar · {escape(title)}</title><script src="/theme.js"></script><link rel="stylesheet" href="/style.css"></head>
<body>{header}<main class="shell">
  <nav class="scope-nav" aria-label="标准导航">{back}{parents}</nav>
  <h1>{escape(title)}</h1>
  {body}
</main></body></html>"""
