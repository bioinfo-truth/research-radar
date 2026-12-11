"""Read-only public standards metadata for the inbox."""

import re
import unicodedata
from html import escape

STANDARDS_PATH = "/standards"
DIRECTION_PATH = f"{STANDARDS_PATH}/fecal-transplant"
DETAIL_PATH = f"{DIRECTION_PATH}/gb-t-41910-2022"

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

STANDARDS_PAGES = {
    STANDARDS_PATH: ("标准", "", f"""
      <ul class="panel standards-list"><li><a href="{DIRECTION_PATH}">{DIRECTION}</a></li></ul>
    """),
    DIRECTION_PATH: (DIRECTION, f'<a href="{STANDARDS_PATH}">标准</a>', f"""
      <ul class="panel standards-list">
        <li><a href="{DETAIL_PATH}">{NUMBER} {NAME}</a> · {STATUS}</li>
      </ul>
    """),
    DETAIL_PATH: (NAME, f'<a href="{STANDARDS_PATH}">标准</a><a href="{DIRECTION_PATH}">{DIRECTION}</a>', f"""
      <dl class="panel standard-fields">
        <dt>标准编号</dt><dd>{NUMBER}</dd>
        <dt>标准状态</dt><dd>{STATUS}</dd>
        <dt>发布单位</dt><dd>{PUBLISHERS}</dd>
        <dt>发布日期</dt><dd><time datetime="{PUBLISHED_AND_EFFECTIVE}">{PUBLISHED_AND_EFFECTIVE}</time></dd>
        <dt>实施日期</dt><dd><time datetime="{PUBLISHED_AND_EFFECTIVE}">{PUBLISHED_AND_EFFECTIVE}</time></dd>
        <dt>核对日期</dt><dd><time datetime="{CHECKED}">{CHECKED}</time></dd>
        <dt>正式版依据</dt><dd><a href="{OFFICIAL}">全国标准信息公共服务平台 · {NUMBER}</a></dd>
        <dt>关联计划</dt><dd><a href="{PLAN_SOURCE}">{PLAN}（已发布为 {NUMBER}）</a></dd>
      </dl>
    """),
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
