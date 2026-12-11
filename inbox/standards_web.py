"""Read-only public standards metadata for the inbox."""

import re
import unicodedata
from html import escape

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
PLAN = "20213264-T-469"
PLAN_SOURCE = "https://std.samr.gov.cn/gb/search/gbDetailed?mode=plan&amp;id=YQeTonu%2FIAA%3D"

STANDARD_DIRECTIONS = (
    (DIRECTION_PATH, DIRECTION),
    (PROBIOTICS_PATH, "益生菌相关"),
    (GUT_TESTING_PATH, "肠菌检测"),
)


def direction_links():
    return "".join(f'<li><a href="{path}">{label}</a></li>' for path, label in STANDARD_DIRECTIONS)


def bsi_pages(path, detail_path, direction, number, name, category, published, scope, status, official,
              adoption=None):
    adoption_field = f"<dt>等同采用</dt><dd>{adoption}</dd>" if adoption else ""
    return {
        path: (direction, f'<a href="{STANDARDS_PATH}">标准</a>', f"""
          <ul class="panel standards-list">
            <li><a href="{detail_path}">{number} {name}</a> · {status}</li>
          </ul>
        """),
        detail_path: (name, f'<a href="{STANDARDS_PATH}">标准</a><a href="{path}">{direction}</a>', f"""
          <dl class="panel standard-fields">
            <dt>文件编号</dt><dd>{number}</dd>
            <dt>文件类别</dt><dd>{category}</dd>
            <dt>标准状态</dt><dd>{status}</dd>
            <dt>发布单位</dt><dd>英国标准协会（BSI）</dd>
            <dt>发布日期</dt><dd><time datetime="{published}">{published}</time></dd>
            {adoption_field}
            <dt>适用范围</dt><dd>{scope}</dd>
            <dt>核对日期</dt><dd><time datetime="{CHECKED}">{CHECKED}</time></dd>
            <dt>正式版依据</dt><dd><a href="{official}">BSI 官方目录 · {number}</a></dd>
          </dl>
        """),
    }


STANDARDS_PAGES = {
    STANDARDS_PATH: ("标准", "", f"""
      <ul class="panel standards-list">{direction_links()}</ul>
    """),
    DIRECTION_PATH: (DIRECTION, f'<a href="{STANDARDS_PATH}">标准</a>', f"""
      <ul class="panel standards-list">
        <li><a href="{DETAIL_PATH}">{NUMBER} {NAME}</a> · {STATUS}</li>
      </ul>
    """),
    DETAIL_PATH: (NAME, f'<a href="{STANDARDS_PATH}">标准</a><a href="{DIRECTION_PATH}">{DIRECTION}</a>', f"""
      <dl class="panel standard-fields">
        <dt>标准编号</dt><dd>{NUMBER}</dd>
        <dt>标准状态</dt><dd>{STATUS}（中国国家标准 {NUMBER}）</dd>
        <dt>发布单位</dt><dd>{PUBLISHERS}</dd>
        <dt>发布日期</dt><dd><time datetime="{PUBLISHED_AND_EFFECTIVE}">{PUBLISHED_AND_EFFECTIVE}</time></dd>
        <dt>实施日期</dt><dd><time datetime="{PUBLISHED_AND_EFFECTIVE}">{PUBLISHED_AND_EFFECTIVE}</time></dd>
        <dt>适用范围</dt><dd>洗涤粪菌的质量控制及粪菌样本分级（按官方登记题名概述）。</dd>
        <dt>核对日期</dt><dd><time datetime="{CHECKED}">{CHECKED}</time></dd>
        <dt>正式版依据</dt><dd><a href="{OFFICIAL}">全国标准信息公共服务平台 · {NUMBER}</a></dd>
        <dt>关联计划</dt><dd><a href="{PLAN_SOURCE}">{PLAN}（已发布为 {NUMBER}）</a></dd>
      </dl>
    """),
    **bsi_pages(
        PROBIOTICS_PATH, PROBIOTICS_DETAIL_PATH, "益生菌相关",
        "BS ISO 19344:2015", "乳及乳制品中的乳酸菌流式计数", "标准", "2015-12-31",
        "乳及乳制品中的发酵剂、益生菌和发酵产品，采用流式细胞术定量乳酸菌；非所有菌群样品的通用计数依据。",
        "现行（Current，指英国版 BS ISO 19344:2015）",
        "https://knowledge.bsigroup.com/products/milk-and-milk-products-starter-cultures-probiotics-and-fermented-products-quantification-of-lactic-acid-bacteria-by-flow-cytometry",
        adoption="ISO 19344:2015（未独立核对国际版状态）",
    ),
    **bsi_pages(
        GUT_TESTING_PATH, GUT_TESTING_DETAIL_PATH, "肠菌检测",
        "PD CEN/TS 17626:2021", "人体样本微生物组 DNA 检测前质量控制", "技术规范", "2021-05-31",
        "含人体粪便在内的样本用于微生物组 DNA 检测前的质量控制；不涉及测序结果分析、临床解释或诊断阈值。",
        "现行（Current，指 BSI 目录中的 PD CEN/TS 17626:2021）",
        "https://knowledge.bsigroup.com/products/molecular-in-vitro-diagnostic-examinations-specifications-for-pre-examination-processes-for-human-specimen-isolated-microbiome-dna",
    ),
}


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


def standards_page(path, *, return_url=None):
    title, parents, body = STANDARDS_PAGES[path]
    back = (f'<a href="{escape(return_url)}">返回原课题</a>' if return_url
            else '<a href="/">返回收件箱</a>')
    return f"""<!doctype html>
<html lang="zh-Hans"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Research Radar · {title}</title><link rel="stylesheet" href="/style.css"></head>
<body><main class="shell">
  <nav class="scope-nav" aria-label="标准导航">{back}{parents}</nav>
  <h1>{title}</h1>
  {body}
</main></body></html>"""
