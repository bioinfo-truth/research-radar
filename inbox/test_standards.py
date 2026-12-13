"""Verify the public standards navigation through the offline inbox."""

import re
import unittest
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

from .__main__ import InboxServer
from .classification import classification_snapshot
from .pubmed import Paper
from .standards_web import (
    DEFAULT_CATALOG, DETAIL_PATH, NAME, NUMBER, OFFICIAL, PLAN, PROBIOTICS_PATH,
    STANDARD_DIRECTIONS, StandardRecord, StandardsCatalog, VersionRelation, matches_version,
)
from .store import Store
from .test_classification import counts_and_links, offline_inbox, publish, work_ids
from .test_zotero import ATTACHMENT, LIBRARY, MAIN, PDF, FixtureLibrary, LoopbackAPI, run_server
from .worker import Worker
from .zotero import ZoteroSync


ENTRY_LABEL = f"查看标准版本及官方依据 · {NUMBER}"


# Public historical records, deliberately loaded only by isolated test servers.
PROPOSAL_PATH = f"{PROBIOTICS_PATH}/fda-yogurt-2009-proposal"
FINAL_PATH = f"{PROBIOTICS_PATH}/fda-yogurt-2021-final"
PROPOSAL_SOURCE = "https://www.govinfo.gov/content/pkg/FR-2009-01-15/html/E9-736.htm"
FINAL_SOURCE = "https://www.govinfo.gov/content/pkg/FR-2021-06-11/html/2021-12220.htm"
FDA_UPDATE = "https://www.fda.gov/food/hfp-constituent-updates/fda-releases-small-entity-compliance-guide-final-rule-revoke-sois-lowfat-yogurt-and-nonfat-yogurt"
DOCKET = "FDA-2000-P-0126"
YOGURT_SCOPE = "美国酸奶食品身份标准（含低脂、脱脂酸奶及相关标识）；不适用于所有益生菌产品。"
PROPOSAL = StandardRecord(
    PROPOSAL_PATH, PROBIOTICS_PATH, "74 FR 2443 · E9-736", "美国酸奶食品标准修订提案",
    "consultation", "美国食品药品监督管理局（FDA）", "2009-01-15",
    PROPOSAL_SOURCE, "政府公报 · 74 FR 2443–2460",
    category="提案（Proposed rule）", effectiveness="非生效规则（历史提案）",
    scope=YOGURT_SCOPE, docket=DOCKET, publication_note="原征求意见截止日期：2009-03-31，非当前开放征求意见。",
)
FINAL = StandardRecord(
    FINAL_PATH, PROBIOTICS_PATH, "86 FR 31117 · 2021-12220", "美国酸奶食品标准正式规则",
    "published", "美国食品药品监督管理局（FDA）", "2021-06-11",
    FINAL_SOURCE, "政府公报 · 86 FR 31117–31138",
    category="正式规则（Final rule）", effectiveness="历史发布文本，2022-12-15、2023-04-14 有后续修改；今日完整有效条文未知（未核对现行汇编）。",
    scope=YOGURT_SCOPE, docket=DOCKET, effective_date="2021-07-12",
    publication_note="实施日期为原公报记载的日期，不代表所有原条文今日仍有效。",
    effectiveness_source=FDA_UPDATE,
)
RELATION = VersionRelation(
    PROPOSAL_PATH, FINAL_PATH, "2021 年正式规则第三节 C 明示引用 2009-01-15（74 FR 2443）；第四节说明意见处理及正式规则。",
    FINAL_SOURCE, "撤销低脂、脱脂酸奶独立身份标准，修订酸奶身份标准及相关活菌标识；依据正式规则第三节 C、第四节。仅列可核对范围，不作逐条差异或今日合规判断。",
)
HISTORICAL_CATALOG = StandardsCatalog(DEFAULT_CATALOG.records + (PROPOSAL, FINAL), (RELATION,))


@contextmanager
def version_fixture(*, standards_catalog=DEFAULT_CATALOG):
    """Only synthetic bibliographic records; the standard metadata is public."""
    with TemporaryDirectory() as directory, ExitStack() as stack:
        path = Path(directory) / "fixture.sqlite3"
        store = Store(path)
        b = store.for_topic(2)
        versions = {topic.topic_id: topic.save(dict(
            name=f"夹具课题 {topic.topic_id}", scope="夹具", criteria="夹具",
            query="fixture", start="2022-01-01", end="2023-01-01"))
            for topic in (store, b)}
        titles = (f"国家标准 {NUMBER} {NAME}", f"GB/T 41910-2021 {NAME}",
                  f"{PLAN} {NAME}", NAME, f"专家共识：参考 {NUMBER} {NAME}")
        records = [Paper(str(900000000 + i), title, "2022", "2022-10-12", "Fixture · 夹具")
                   for i, title in enumerate(titles)]
        publish(b, records)
        publish(store, records[1:2])
        ids = [b.work_id(record.pmid) for record in records]
        for row in b.catalog():
            if row["id"] == ids[0]:
                assert row["literature_type"] == "standard" and row["classification_revision"] is None
                continue
            b.revise_classification(row["id"], "consensus" if row["id"] == ids[4] else "standard", (),
                                    expected_snapshot=classification_snapshot(row))
        # Bind an existing synthetic fulltext to the matching work.
        b.decide(ids[0], "included", zotero_library=LIBRARY)
        store.decide(ids[1], "skipped")
        b.revise_triage(ids[0], versions[2], "priority", "夹具人工理由")
        library = FixtureLibrary()
        stack.callback(run_server(library))
        library.parent(doi=None, pmid=records[0].pmid)
        library.attachment()
        sync = ZoteroSync(store, LoopbackAPI(library.base))
        assert sync.step()
        with store.connection() as db:
            binding = db.execute("SELECT state,item_key,attachment_key FROM zotero_sync").fetchone()
            assert tuple(binding) == ("ready", MAIN, ATTACHMENT)
        bases = {}
        for scope in (None, 1, 2):
            scoped = store if scope is None else Store(path, read_only=True)
            worker = Worker(scoped, None, 0, offline=True, tracking_interval=0) if scope is None else None
            server = InboxServer(0, scoped, worker, zotero=ZoteroSync(scoped, LoopbackAPI(library.base)),
                                 read_only_topic=scope, standards_catalog=standards_catalog)
            stack.callback(run_server(server))
            bases[scope] = f"http://127.0.0.1:{server.server_port}"
        yield store, ids, bases, library


class StandardsTest(unittest.TestCase):
    def test_home_sidebar_leads_to_three_official_standards(self):
        directions = (
            ("粪菌移植相关", "/standards/fecal-transplant", NUMBER,
             "/standards/fecal-transplant/gb-t-41910-2022",
             (NAME, "现行（中国国家标准 GB/T 41910-2022）",
              "国家市场监督管理总局、国家标准化管理委员会", "2022-10-12", "实施日期",
              "洗涤粪菌的质量控制及粪菌样本分级", OFFICIAL, f"{PLAN}（已发布为 {NUMBER}）",
              "https://std.samr.gov.cn/gb/search/gbDetailed?mode=plan&id=YQeTonu%2FIAA%3D")),
            ("益生菌相关", "/standards/probiotics", "BS ISO 19344:2015",
             "/standards/probiotics/bs-iso-19344-2015",
             ("英国标准协会（BSI）", "2015-12-31", "现行（Current，指英国版 BS ISO 19344:2015）",
              "等同采用</dt><dd>ISO 19344:2015（未独立核对国际版状态）",
              "乳及乳制品中的发酵剂、益生菌和发酵产品", "流式细胞术定量乳酸菌",
              "https://knowledge.bsigroup.com/products/milk-and-milk-products-starter-cultures-probiotics-and-fermented-products-quantification-of-lactic-acid-bacteria-by-flow-cytometry")),
            ("肠菌检测", "/standards/gut-testing", "PD CEN/TS 17626:2021",
             "/standards/gut-testing/pd-cen-ts-17626-2021",
             ("英国标准协会（BSI）", "2021-05-31", "现行（Current，指 BSI 目录中的 PD CEN/TS 17626:2021）",
              "文件类别</dt><dd>技术规范", "含人体粪便在内的样本",
              "微生物组 DNA 检测前的质量控制",
              "https://knowledge.bsigroup.com/products/molecular-in-vitro-diagnostic-examinations-specifications-for-pre-examination-processes-for-human-specimen-isolated-microbiome-dna")),
        )
        browser = build_opener(ProxyHandler({}))
        with TemporaryDirectory() as directory, offline_inbox(Path(directory) / "inbox.sqlite3") as base:
            def get(path):
                with browser.open(base + path, timeout=5) as response:
                    self.assertEqual(response.status, 200)
                    return response.read().decode()

            home = get("/")
            sidebar = re.search(r'<nav class="panel" aria-label="收件箱板块">(.*?)</nav>', home, re.S)[1]
            self.assertIn('href="#overview-title">我的研究课题</a>', sidebar)
            index = get(re.search(r'href="([^"]+)">标准</a>', sidebar)[1])
            expected_links = [(path, label) for label, path, *_ in directions]
            for page in (sidebar, index):
                links = re.search(r'<ul[^>]*>(.*?)</ul>', page, re.S)[1]
                self.assertEqual(re.findall(r'<a href="([^"]+)">([^<]+)</a>', links), expected_links)
            for label, path, number, detail_path, expected in directions:
                with self.subTest(direction=label):
                    direction = get(re.search(r'href="([^"]+)">' + label + "</a>", sidebar)[1])
                    entries = re.search(r'<ul[^>]*>(.*?)</ul>', direction, re.S)[1]
                    self.assertEqual(re.findall(r'href="([^"]+)"', entries), [detail_path])
                    detail = get(re.search(r'href="([^"]+)">' + re.escape(number), direction)[1])
                    for value in (number, "发布日期", "核对日期", "2026-12-11", "适用范围", *expected):
                        self.assertIn(value, unescape(detail))
                    self.assertIn('href="/">返回收件箱</a>', detail)
                    self.assertNotIn("<form", detail)
                    for other in directions:
                        if other[2] != number:
                            self.assertNotIn(other[2], detail)
                    back = re.search(r'href="([^"]+)">' + label + "</a>", detail)[1]
                    self.assertEqual(back, path)
                    self.assertEqual(get(back), direction)
                    with self.assertRaises(HTTPError) as error:
                        get(detail_path + "/other")
                    with error.exception as response:
                        self.assertEqual(response.code, 404)
            self.assertEqual(get(DETAIL_PATH).count('<time datetime="2022-10-12">2022-10-12</time>'), 2)


    def test_publication_filters_and_detail_return_in_default_catalog(self):
        with TemporaryDirectory() as directory, offline_inbox(Path(directory) / "inbox.sqlite3") as base:
            browser = build_opener(ProxyHandler({}))

            def get(path, code=200):
                try:
                    response = browser.open(base + path, timeout=5)
                except HTTPError as error:
                    response = error
                with response:
                    self.assertEqual(response.code, code, path)
                    return response.read().decode()

            for path, label in STANDARD_DIRECTIONS:
                with self.subTest(direction=label):
                    default = get(path)
                    self.assertIn("共 1 项", default)
                    self.assertNotIn(DOCKET, default)
                    published_path = self.link(default, "已发布")
                    published = get(published_path)
                    self.assertIn("共 1 项", published)
                    self.assertIn('aria-current="true">已发布', published)
                    detail_path = re.search(r'<ul class="panel standards-list">\s*<li><a href="([^"]+)"', published)[1]
                    detail = get(unescape(detail_path))
                    for field in ("发布状态</dt><dd>已发布", "现行效力", "文件类别", "适用范围",
                                  "暂无有发布方依据的关联版本"):
                        self.assertIn(field, detail)
                    self.assertEqual(self.link(detail, label), published_path)
                    self.assertEqual(get(self.link(detail, label)), published)
                    consultation_path = self.link(published, "征求意见")
                    empty = get(consultation_path)
                    self.assertIn("共 0 项", empty)
                    self.assertIn("没有符合当前发布状态的文件", empty)
                    self.assertNotIn('class="panel standards-list"', empty)
                    self.assertIn('aria-current="true">征求意见', empty)
                    self.assertEqual(get(self.link(empty, "清除筛选")), default)
                    self.assertEqual(get(self.link(published, "清除筛选")), default)
                    for suffix in ("?status=unknown", "?status=", "?status=published&status=consultation"):
                        get(path + suffix, 400)
            for path in (PROPOSAL_PATH, FINAL_PATH):
                get(path, 404)
            self.assertIn("关联计划（非草案）", get(DETAIL_PATH))

    @staticmethod
    def link(page, label):
        return unescape(re.search(r'<a href="([^"]+)"[^>]*>' + re.escape(label) + r'</a>', page)[1])

    def test_historical_versions_follow_explicit_evidence_in_isolated_catalog(self):
        browser = build_opener(ProxyHandler({}))
        with version_fixture(standards_catalog=HISTORICAL_CATALOG) as (store, ids, bases, library):
            def get(base, path, code=200):
                try:
                    response = browser.open(base + path, timeout=5)
                except HTTPError as error:
                    response = error
                with response:
                    self.assertEqual(response.code, code, path)
                    return response.read().decode()

            # Prewarm the owner's existing automatic triage before checking no writes.
            for topic in (1, 2):
                get(bases[None], f"/?topic={topic}")
            with store.connection() as db:
                before = tuple(db.iterdump())
            public_pages = {}
            for scope, base in bases.items():
                with self.subTest(scope=scope):
                    for route in HISTORICAL_CATALOG.paths:
                        page = get(base, route)
                        # Only the role-specific header differs across servers.
                        header = re.search(r'<header class="masthead">.*?</header>', page, re.S)[0]
                        for entry in ("/monitoring", "/recommendations"):
                            self.assertEqual(entry in header, scope is None)
                        public = page.replace(header, "")
                        self.assertEqual(public, public_pages.setdefault(route, public))
                        self.assertNotIn("夹具课题", page)
                    listing = get(base, PROBIOTICS_PATH)
                    self.assertIn("共 3 项", listing)
                    published = get(base, self.link(listing, "已发布"))
                    consultation = get(base, self.link(listing, "征求意见"))
                    self.assertIn("共 2 项", published)
                    self.assertIn("共 1 项", consultation)
                    self.assertNotIn(PROPOSAL_PATH, published)
                    self.assertNotIn(FINAL_PATH, consultation)
                    final_path = self.link(published, FINAL.number + " " + FINAL.name)
                    final = get(base, final_path)
                    self.assertIn("文件类别</dt><dd>正式规则（Final rule）", final)
                    for value in (DOCKET, "2021-06-11", "2021-07-12", "历史发布文本", "今日完整有效条文未知",
                                  FINAL_SOURCE, FDA_UPDATE, "2022-12-15", "2023-04-14", "第三节 C", "74 FR 2443", "活菌标识"):
                        self.assertIn(value, final)
                    proposal_path = self.link(final, "关联提案 · " + PROPOSAL.number + " " + PROPOSAL.name)
                    proposal = get(base, proposal_path)
                    for value in (DOCKET, "2009-01-15", "2009-03-31", "提案（Proposed rule）", "非生效规则",
                                  PROPOSAL_SOURCE, FINAL_SOURCE, "第三节 C", "活菌标识", "非当前开放征求意见"):
                        self.assertIn(value, proposal)
                    self.assertEqual(self.link(proposal, "关联正式版 · " + FINAL.number + " " + FINAL.name), final_path)
                    self.assertEqual(get(base, self.link(proposal, "益生菌相关")), published)
                    proposal_from_list = get(base, self.link(consultation, PROPOSAL.number + " " + PROPOSAL.name))
                    self.assertEqual(get(base, self.link(proposal_from_list, "益生菌相关")), consultation)
                    self.assertEqual(get(base, self.link(consultation, "清除筛选")), listing)
                    if scope is not None:
                        peer = 3 - scope
                        for route in (PROBIOTICS_PATH, PROPOSAL_PATH, FINAL_PATH):
                            get(base, f"{route}?status=published&topic={peer}", 404)
                        get(base, f"/?topic={peer}", 404)
                        with self.assertRaises(HTTPError) as error:
                            browser.open(base + FINAL_PATH, data=b"fixture", timeout=5)
                        with error.exception as response:
                            self.assertEqual(response.code, 403)
                    if scope in (None, 1):
                        # Topic 1 is omitted from canonical inbox URLs; keep it
                        # explicitly on standards links across multiple pages.
                        detail = get(base, DETAIL_PATH + "?topic=1&type=standard")
                        original = self.link(detail, "返回原课题")
                        self.assertEqual(original, "/?filter=all&type=standard")
                        listing = get(base, self.link(detail, "粪菌移植相关"))
                        published = get(base, self.link(listing, "已发布"))
                        detail_again = get(base, self.link(published, NUMBER + " " + NAME))
                        self.assertEqual(self.link(detail_again, "返回原课题"), original)
                    if scope in (None, 2):
                        filtered = counts_and_links(get(base, "/?topic=2"))["标准"][1]
                        page = get(base, filtered)
                        detail = get(base, self.link(page, ENTRY_LABEL))
                        self.assertEqual(self.link(detail, "返回原课题"), filtered)
                        # Also preserve the authorized context if browsing onward.
                        direction = get(base, self.link(detail, "粪菌移植相关"))
                        published = get(base, self.link(direction, "已发布"))
                        self.assertEqual(self.link(published, "返回原课题"), filtered)
            self.assertTrue(all(method == "GET" for method, _ in library.calls))
            with store.connection() as db:
                self.assertEqual(tuple(db.iterdump()), before)
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_version_relation_requires_explicit_publisher_evidence(self):
        from .standards_web import standards_page

        unlinked = StandardsCatalog((PROPOSAL, FINAL))
        for record in unlinked.records:
            page = standards_page(record.path, catalog=unlinked)
            self.assertIn("暂无有发布方依据的关联版本", page)
            self.assertNotIn("发布方关联依据", page)
        for changes in ({"citation": ""}, {"source": ""}, {"revision_scope": ""},
                        {"final": PROPOSAL_PATH}, {"proposal": DETAIL_PATH}):
            with self.assertRaises(ValueError):
                StandardsCatalog(HISTORICAL_CATALOG.records, (replace(RELATION, **changes),))
        unknown = replace(PROPOSAL, publication="unknown", effectiveness="未知", category="未知", scope="未知")
        page = standards_page(unknown.path, catalog=StandardsCatalog((unknown,)))
        for field in ("发布状态", "现行效力", "文件类别", "适用范围"):
            self.assertIn(f"{field}</dt><dd>未知", page)

    def test_match_requires_effective_standard_and_explicit_identity(self):
        paper = {"literature_type": "standard", "classification_revision": 1, "identity": "resolved"}
        for title in (NUMBER, f"{NUMBER} {NAME}", f"{NAME}（ＧＢ／Ｔ ４１９１０－２０２２）",
                      f"国家标准 {NUMBER}：{NAME}"):
            self.assertTrue(matches_version(dict(paper, title=title)), title)
        for title in (NAME, PLAN, f"GB/T 41910-2021 {NAME}", f"{NUMBER}0", f"解读 {NUMBER} {NAME}",
                      f"{NAME}（{NUMBER} 征求意见稿）", f"专家共识：参考 {NUMBER}"):
            self.assertFalse(matches_version(dict(paper, title=title)), title)
        self.assertTrue(matches_version(dict(paper, title=f"国家标准 {NUMBER} {NAME}", classification_revision=None)))
        for changes in ({"literature_type": "consensus"},
                        {"identity": "review"}, {"reader_merge_review": True}):
            self.assertFalse(matches_version(dict(paper, title=NUMBER) | changes))

    def test_topic_version_navigation_roles_and_unchanged_data(self):
        browser = build_opener(ProxyHandler({}))
        with version_fixture() as (store, ids, bases, library):
            def get(base, path, status=200):
                try:
                    response = browser.open(base + path, timeout=5)
                except HTTPError as error:
                    response = error
                with response:
                    self.assertEqual(response.code, status)
                    return response.read()

            # Existing owner rendering populates automatic triage results on first view.
            get(bases[None], "/?topic=2")
            with store.connection() as db:
                before = tuple(db.iterdump())

            for scope in (None, 2):
                with self.subTest(scope=scope):
                    base = bases[scope]
                    topic = get(base, "/?topic=2").decode()
                    counts = counts_and_links(topic)
                    self.assertEqual((counts["标准"][0], counts["共识"][0]), (4, 1))
                    filtered = counts["标准"][1]
                    page = get(base, filtered).decode()
                    self.assertEqual(set(work_ids(page)), set(ids[:4]))
                    for work in ids[:4]:
                        article = page.split(f'id="work-{work}">', 1)[1].split("</li>", 1)[0]
                        self.assertEqual(ENTRY_LABEL in article, work == ids[0])
                    self.assertEqual(page.count(ENTRY_LABEL), 1)
                    self.assertNotIn(ENTRY_LABEL, get(base, counts["共识"][1]).decode())
                    self.assertIn("标准（题名及出版类型规则）", page)
                    self.assertIn("夹具人工理由", page)
                    self.assertIn(f'href="/fulltext/{ids[0]}"', page)
                    self.assertEqual(get(base, f"/fulltext/{ids[0]}"), PDF)
                    link = unescape(re.search(r'href="([^"]+)">' + re.escape(ENTRY_LABEL), page)[1])
                    detail = get(base, link).decode()
                    for expected in (NAME, NUMBER, OFFICIAL, PLAN):
                        self.assertIn(expected, detail)
                    back = unescape(re.search(r'href="([^"]+)">返回原课题', detail)[1])
                    self.assertEqual(back, filtered)
                    self.assertEqual(get(base, back).decode(), page)
                    historic = "/?filter=included&topic=2&scope=history&type=standard"
                    historic_page = get(base, historic).decode()
                    historic_link = unescape(re.search(r'href="([^"]+)">' + re.escape(ENTRY_LABEL),
                                                       historic_page)[1])
                    self.assertIn(f'href="{historic.replace("&", "&amp;")}">返回原课题',
                                  get(base, historic_link).decode())
                    self.assertIn("返回收件箱", get(base, DETAIL_PATH).decode())
                    self.assertNotIn("返回原课题", get(base, DETAIL_PATH).decode())
                    if scope == 2:
                        self.assertNotIn('method="post"', page)
                        get(base, DETAIL_PATH + "?topic=1", 404)

            other = bases[1]
            self.assertNotIn(ENTRY_LABEL, get(other, "/?type=standard").decode())
            get(other, "/?topic=2&type=standard", 404)
            get(other, link, 404)
            get(other, f"/fulltext/{ids[0]}", 404)
            self.assertIn(NUMBER, get(other, DETAIL_PATH).decode())
            get(bases[None], DETAIL_PATH + "?topic=999", 404)
            self.assertTrue(all(method == "GET" for method, _ in library.calls))
            with store.connection() as db:
                self.assertEqual(tuple(db.iterdump()), before)
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

            # A manual correction to consensus overrides the automatic standard.
            b = store.for_topic(2)
            row = next(row for row in b.catalog() if row["id"] == ids[0])
            b.revise_classification(ids[0], "consensus", (), expected_snapshot=classification_snapshot(row))
            for scope in (None, 2):
                page = get(bases[scope], "/?topic=2").decode()
                self.assertNotIn(ENTRY_LABEL, page)
                self.assertEqual(counts_and_links(page)["标准"][0], 3)
                self.assertEqual(counts_and_links(page)["共识"][0], 2)
                self.assertIn(f'href="/fulltext/{ids[0]}"', page)
            # Manually confirming the standard again restores the link and only
            # changes classification, never the reading decision or binding.
            row = next(row for row in b.catalog() if row["id"] == ids[0])
            b.revise_classification(ids[0], "standard", (), expected_snapshot=classification_snapshot(row))
            for scope in (None, 2):
                page = get(bases[scope], "/?topic=2&type=standard").decode()
                self.assertIn(ENTRY_LABEL, page)
                self.assertIn("标准（人工修订）", page)
                self.assertIn("夹具人工理由", page)
                self.assertIn('class="decision included">收录', page)
                self.assertEqual(get(bases[scope], f"/fulltext/{ids[0]}"), PDF)
