"""Exercise shared classification through the offline inbox and migration."""

import json
import re
import sqlite3
import subprocess
import sys
import unittest
from contextlib import contextmanager
from html import unescape
from pathlib import Path
from select import select
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from .classification import TYPES, classification_snapshot, infer
from .demo import DEMO
from .maintenance import SCHEMA_VERSION, apply_publication_types, copy_database, reconcile
from .pubmed import Paper
from .read_scope import READER_VIEWS
from .store import Store
from .test_citations import record

TITLES = (
    ("clinical", "A randomized controlled trial in patients"),
    ("mechanism", "Gene knockdown reveals a signaling mechanism in mice, organoids and in vitro"),
    ("technology", "A novel assay for sample preparation"),
    ("model", "A prediction model for outcomes"),
    ("resource", "A curated database of samples"),
    ("synthesis", "Clinical remission of ulcerative colitis after different modes of "
                  "faecal microbiota transplantation: a meta-analysis"),
    ("consensus", "An expert consensus on reporting"),
    ("standard", "An international standard for terminology"),
    ("unclassified", "Observations from an exploratory study"),
)
CONSENSUS_STATEMENT = "Expert consensus statement on exercise based on a systematic review"
GUIDELINE_REVIEW = "A systematic review of clinical practice guidelines and expert consensus statements"
VETERINARY_TRIAL = "A randomized clinical trial in dogs"
MOUSE_TRIAL_WITH_HUMAN_BACKGROUND = "A randomized controlled trial in mice using doses previously tested in older adults"
GUIDELINE_ADHERENCE = "Adherence to clinical practice guidelines in older adults"
HUMAN_TRIAL_WITH_CONDITION = "Exercise in older adults with hypertension: a randomized controlled trial"
CHINESE_CONSENSUS_WITH_BASIS = "老年高血压管理专家共识（基于系统综述）"
ENGLISH_CONSENSUS_WITH_BASIS = "Chinese expert consensus statement on hypertension (based on a systematic review)"
CHINESE_CONSENSUS_INTERPRETATION = "解读：" + CHINESE_CONSENSUS_WITH_BASIS


def publish(store, records):
    run = store.enqueue("backfill")
    if store.claim(topic_id=store.topic_id)["id"] != run:
        raise AssertionError("Synthetic backfill was not claimed")
    store.snapshot(run, [record.pmid for record in records], "fixture-search")
    store.stage(run, 0, records, "fixture-batch")
    store.complete(run)


@contextmanager
def offline_inbox(db):
    with subprocess.Popen(
            [sys.executable, "-m", "inbox", "--offline", "--tracking-interval-seconds", "0",
             "--port", "0", "--db", str(db)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as app:
        try:
            if not select([app.stdout], [], [], 5)[0]:
                raise AssertionError("Offline inbox startup timed out")
            line = app.stdout.readline()
            if not line.startswith("Research Radar: "):
                raise AssertionError("Offline inbox failed to start")
            yield line.removeprefix("Research Radar: ").strip().rstrip("/")
        finally:
            app.terminate()
            app.wait(timeout=5)


def counts_and_links(html):
    nav = re.search(r'<nav class="classification-counts"[^>]*>(.*?)</nav>', html)[1]
    return {label: (int(number), unescape(url)) for url, label, number in re.findall(
        r'<a href="([^"]+)"[^>]*>([^<]+) <span>(\d+)</span></a>', nav)}


def work_ids(html):
    return [int(work) for work in re.findall(r'id="work-(\d+)"', html)]


def decision_revision(html, topic, work):
    return re.search(rf'name="revision" value="({topic}\.{work}\.[^"]+)"', html)[1]


def form_snapshot(html, work):
    editor = re.search(rf'<form action="/classification"[^>]*>(?:(?!</form>).)*'
                       rf'name="work" value="{work}"(.*?)</form>', html, re.S)[1]
    return unescape(re.search(r'name="classification_snapshot" value="([^"]+)"', editor)[1])


class ClassificationTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "inbox.sqlite3"
        self.store = Store(self.path)
        self.b = self.store.for_topic(2)
        self.store.save(dict(DEMO, name="Synthetic A"))
        self.b_version = self.b.save(dict(DEMO, name="Synthetic B"))
        self.records = [Paper(str(900_000_000 + i), title, "2024", "2024-01-01", "Fixture")
                        for i, (_, title) in enumerate(TITLES)]
        publish(self.store, self.records)
        publish(self.b, (self.records[5], self.records[8]))
        self.meta = self.store.work_id(self.records[5].pmid)
        self.unknown = self.store.work_id(self.records[8].pmid)
        self.browser = build_opener(ProxyHandler({}))

    def get(self, base, path):
        with self.browser.open(base + path, timeout=5) as response:
            return response.read().decode()

    def post(self, base, path, fields):
        with self.browser.open(Request(base + path, data=urlencode(fields, doseq=True).encode()),
                               timeout=5) as response:
            return urlsplit(response.url), response.read().decode()

    def test_types_tags_and_uncertain_title(self):
        for expected, title in TITLES:
            with self.subTest(expected=expected):
                self.assertEqual(infer(title, "resolved")[0], expected)
        self.assertEqual(infer(TITLES[1][1], "resolved"), ("mechanism", ("animal", "in_vitro", "organoid")))
        self.assertEqual(infer(TITLES[5][1], "resolved"), ("synthesis", ("clinical", "meta_analysis")))
        self.assertEqual(infer(TITLES[0][1], "resolved"), ("clinical", ("clinical", "rct")))
        self.assertEqual(infer(TITLES[5][1], "review"), ("unclassified", ()))
        self.assertEqual(infer("A randomized controlled trial", "resolved"), ("unclassified", ("rct",)))
        self.assertEqual(infer("A signaling pathway in a randomized controlled trial in mice", "resolved"),
                         ("mechanism", ("animal", "rct")))
        self.assertEqual(infer("A randomized controlled trial in healthy volunteers", "resolved"),
                         ("clinical", ("clinical", "rct")))
        self.assertEqual(infer("A randomized clinical trial in dog owners", "resolved"),
                         ("clinical", ("clinical", "rct")))
        self.assertEqual(infer("A meta-analysis of randomized controlled trials in patient-derived organoids", "resolved"),
                         ("synthesis", ("organoid", "rct", "meta_analysis")))

    def test_publication_type_distinguishes_reviews_and_primary_experiments(self):
        title = TITLES[1][1]
        self.assertEqual(infer(title, "resolved", ("Journal Article",))[0], "mechanism")
        self.assertEqual(infer(title, "resolved", ("Journal Article", "Review")),
                         ("synthesis", ("animal", "in_vitro", "organoid")))
        for types in ((), ("Journal Article",)):
            self.assertEqual(infer("Signaling mechanisms in mice", "resolved", types),
                             ("unclassified", ("animal",)))
        self.assertEqual(infer("A systematic review of signaling pathways", "resolved")[0], "synthesis")
        self.assertEqual(infer("Clinical effects in patients", "resolved", ("Meta-Analysis",)),
                         ("synthesis", ("clinical", "meta_analysis")))
        self.assertEqual(infer(title, "review", ("Review",)), ("unclassified", ()))

    def test_classifies_guidelines_and_their_reviews_by_primary_contribution(self):
        for title, types, expected in (
            ("Recommendations for reporting", ("Review", "Practice Guideline"), "consensus"),
            ("Recommendations for reporting", ("Review", "Consensus Development Conference"), "consensus"),
            ("Clinical practice guidelines for reporting", ("Review",), "consensus"),
            ("Clinical guideline on exercise based on a systematic review", ("Guideline", "Review"), "consensus"),
            ("A systematic review of clinical practice guidelines", ("Review",), "synthesis"),
            ("Clinical practice guidelines on exercise: a systematic review", ("Review",), "synthesis"),
            ("Clinical practice guidelines on exercise informed by a systematic review and meta-analysis",
             ("Practice Guideline", "Meta-Analysis"), "consensus"),
            ("Based on a scoping review of existing practice, expert consensus on reporting",
             ("Review",), "consensus"),
            ("A systematic review-based consensus statement on exercise", ("Review",), "consensus"),
            ("Systematic review and meta-analysis-based expert consensus", ("Review",), "consensus"),
            ("依据系统评价与荟萃分析制定的临床实践指南", ("Review", "Meta-Analysis"), "consensus"),
            ("共识声明（以系统综述为依据）", ("Review",), "consensus"),
            ("系统综述基础上的临床指南", ("Review",), "consensus"),
            ("对临床实践指南和专家共识的系统评价", ("Consensus Development Conference", "Review"), "synthesis"),
            ("A review of clinical guidelines informed by a meta-analysis", ("Guideline", "Review"), "synthesis"),
            (GUIDELINE_ADHERENCE, ("Systematic Review", "Meta-Analysis"), "synthesis"),
            (GUIDELINE_ADHERENCE, ("Practice Guideline", "Meta-Analysis"), "synthesis"),
            (GUIDELINE_ADHERENCE, ("Review",), "synthesis"),
            (GUIDELINE_ADHERENCE, ("Journal Article",), "unclassified"),
            ("Clinical practice guideline adherence in older adults", (), "unclassified"),
            ("老年患者临床实践指南依从性", ("Systematic Review",), "synthesis"),
            ("Effects of exercise: a clinical practice guideline", ("Review",), "consensus"),
            ("International expert consensus recommendations on exercise", ("Review",), "consensus"),
            ("WHO expert consensus statement (informed by a systematic review)", ("Review",), "consensus"),
            ("European consensus statement on exercise（based on a systematic review）", ("Review",), "consensus"),
            ("Assessment of the Chinese expert consensus statement (based on a systematic review)",
             ("Review",), "synthesis"),
            ("Chinese expert consensus statement on exercise: a meta-analysis of adherence",
             ("Practice Guideline", "Meta-Analysis"), "synthesis"),
            ("老年高血压管理专家共识（2025版）", ("Review",), "consensus"),
            ("关于高血压（老年人）的专家共识", ("Review",), "consensus"),
            ("共识声明（基于系统综述）（2025版）", ("Review",), "consensus"),
            ("解读老年高血压管理专家共识（基于系统综述）", ("Review",), "synthesis"),
            (CHINESE_CONSENSUS_INTERPRETATION, (), "unclassified"),
            (CHINESE_CONSENSUS_INTERPRETATION.replace("：", ":"), (), "unclassified"),
            (CHINESE_CONSENSUS_INTERPRETATION.replace("：", ""), (), "unclassified"),
            ("对老年高血压管理专家共识（基于系统综述）的评价", ("Review",), "synthesis"),
            ("老年高血压管理专家共识依从性", ("Meta-Analysis",), "synthesis"),
            ("An expert consensus informed by a systematic review", ("Systematic Review",), "consensus"),
            ("依据系统评价制定的临床实践指南", ("Practice Guideline", "Systematic Review"), "consensus"),
            ("An international standard for terminology", ("Review",), "standard"),
        ):
            with self.subTest(title=title, types=types):
                self.assertEqual(infer(title, "resolved", types)[0], expected)

    def test_study_population_and_publication_types_are_separate_evidence(self):
        for title, types, expected in (
            ("A randomized controlled trial among 60 older adults", (), ("clinical", ("clinical", "rct"))),
            ("Effects in adults", ("Randomized Controlled Trial",), ("clinical", ("clinical", "rct"))),
            ("Effects in mice using doses previously tested in adults", ("Randomized Controlled Trial",),
             ("unclassified", ("animal", "rct"))),
            ("Effects in older adults using doses previously tested in mice", ("Randomized Controlled Trial",),
             ("clinical", ("clinical", "animal", "rct"))),
            ("从小鼠模型到在老年人中的随机对照试验", (), ("clinical", ("clinical", "animal", "rct"))),
            (MOUSE_TRIAL_WITH_HUMAN_BACKGROUND, (), ("unclassified", ("animal", "rct"))),
            ("Using doses previously tested in older adults: a randomized controlled trial of exercise in mice",
             (), ("unclassified", ("animal", "rct"))),
            ("A randomized controlled trial in older adults using doses previously tested in mice",
             (), ("clinical", ("clinical", "animal", "rct"))),
            ("A randomized controlled trial in mice and in older adults", (), ("unclassified", ("animal", "rct"))),
            ("A randomized controlled trial in older adults and mice", (), ("unclassified", ("animal", "rct"))),
            ("Effects in older adults: a randomized controlled trial", (), ("clinical", ("clinical", "rct"))),
            ("Walking in 60 patients with hypertension: a randomized controlled trial", (),
             ("clinical", ("clinical", "rct"))),
            ("A randomized controlled trial among older adults with hypertension", (),
             ("clinical", ("clinical", "rct"))),
            ("Exercise with doses tested in older adults: a randomized controlled trial in mice", (),
             ("unclassified", ("animal", "rct"))),
            ("Exercise with doses tested in older adults: a randomized controlled trial", (),
             ("unclassified", ("rct",))),
            ("Exercise in older adults with hypertension: a randomized controlled trial in mice", (),
             ("unclassified", ("animal", "rct"))),
            ("A randomized controlled trial of doses previously tested in adults", (), ("unclassified", ("rct",))),
            ("Mouse models and clinical data in adults: a randomized controlled trial",
             (), ("unclassified", ("animal", "rct"))),
            ("Clinical outcomes", ("Clinical Trial, Veterinary", "Randomized Controlled Trial"),
             ("unclassified", ("animal", "rct"))),
            ("A randomized clinical trial in adults", ("Clinical Trial", "Clinical Trial, Veterinary"),
             ("unclassified", ("animal", "rct"))),
            ("Effects in patient-derived organoids", ("Randomized Controlled Trial",),
             ("unclassified", ("organoid", "rct"))),
            ("Treatment outcomes", ("Clinical Trial", "Randomized Controlled Trial"), ("unclassified", ("rct",))),
        ):
            with self.subTest(title=title, publication_types=types):
                self.assertEqual(infer(title, "resolved", types), expected)

    def test_preclinical_trials_and_meta_analyses_stay_out_of_clinical_filters(self):
        trial_titles = (
            "A randomized controlled trial in mice", VETERINARY_TRIAL, "A randomized veterinary clinical trial",
            "Veterinary clinical outcomes: a randomized controlled trial in 30 client-owned cats",
        )
        trial_records = [Paper(str(900_000_010 + i), title, "2024", "2024-01-01", "Fixture")
                         for i, title in enumerate(trial_titles)]
        meta = Paper("900000014", "A meta-analysis of randomized controlled trials in mice",
                     "2024", "2024-01-01", "Fixture")
        mixed = Paper("900000015", "Mouse-model findings and a randomized clinical trial in older adults",
                      "2024", "2024-01-01", "Fixture")
        for topic in (self.store, self.b):
            publish(topic, (*trial_records, meta, mixed, self.records[0]))
        trial_ids = {self.store.work_id(paper.pmid) for paper in trial_records}
        meta_id, mixed_id = [self.store.work_id(paper.pmid) for paper in (meta, mixed)]
        clinical_id = self.store.work_id(self.records[0].pmid)
        with offline_inbox(self.path) as base:
            for path in ("/catalog?", "/?scope=history&", "/?topic=2&scope=history&"):
                with self.subTest(path=path):
                    stats = counts_and_links(self.get(base, path))
                    count, href = stats["临床研究"]
                    self.assertEqual(count, 2)
                    self.assertCountEqual(work_ids(self.get(base, href)), (clinical_id, mixed_id))
                    self.assertCountEqual(work_ids(self.get(base, path + "tag=clinical&tag=rct")),
                                          (clinical_id, mixed_id))
                    self.assertEqual(work_ids(self.get(base, path + "tag=clinical&tag=meta_analysis")), [self.meta])
                    self.assertCountEqual(work_ids(self.get(base, path + "type=unclassified&tag=animal&tag=rct")),
                                          trial_ids)
                    self.assertEqual(work_ids(self.get(base, path + "type=synthesis&tag=animal&tag=meta_analysis")),
                                     [meta_id])

    def test_consensus_and_review_counts_match_their_details_after_offline_import(self):
        records = [Paper(str(900_000_010 + i), title, "2024", "2024-01-01", "Fixture")
                   for i, title in enumerate((CONSENSUS_STATEMENT, GUIDELINE_REVIEW))]
        for topic in (self.store, self.b):
            publish(topic, records)
        metadata = self.path.with_name("types.json")
        metadata.write_text(json.dumps([
            {"pmid": records[0].pmid, "publication_types": ["Review", "Consensus Development Conference"]},
            {"pmid": records[1].pmid, "publication_types": ["Review", "Practice Guideline"]},
        ]))
        self.assertEqual(apply_publication_types(self.path, metadata), {"matched": 2, "updated": 2})
        consensus, review = [self.store.work_id(paper.pmid) for paper in records]
        other_consensus = self.store.work_id(self.records[6].pmid)
        with offline_inbox(self.path) as base:
            for path, expected in (("/catalog", (consensus, other_consensus)),
                                   ("/?scope=history", (consensus, other_consensus)),
                                   ("/?topic=2&scope=history", (consensus,))):
                with self.subTest(path=path):
                    html = self.get(base, path)
                    stats = counts_and_links(html)
                    for label, ids in (("共识", expected), ("综述与证据综合", (review, self.meta))):
                        count, href = stats[label]
                        self.assertEqual(count, len(ids))
                        self.assertCountEqual(work_ids(self.get(base, href)), ids)
                    self.assertIn("题名及出版类型规则", html)

    def test_conflicting_publication_types_and_title_evidence_in_history(self):
        path = self.path.with_name("conflicts.sqlite3")
        store = Store(path)
        records = [Paper(str(900_000_010 + i), title, "2024", "2024-01-01", "Fixture")
                   for i, title in enumerate((
                       "Canine osteoarthritis: a randomized clinical trial",
                       "From mouse models to a randomized controlled trial in older adults",
                       "基于系统综述的专家共识",
                       "A systematic review of clinical practice guidelines",
                       MOUSE_TRIAL_WITH_HUMAN_BACKGROUND,
                       GUIDELINE_ADHERENCE,
                       HUMAN_TRIAL_WITH_CONDITION,
                       CHINESE_CONSENSUS_WITH_BASIS,
                       ENGLISH_CONSENSUS_WITH_BASIS,
                       CHINESE_CONSENSUS_INTERPRETATION.replace("：", ""),
                       CHINESE_CONSENSUS_INTERPRETATION.replace("：", ":"),
                       CHINESE_CONSENSUS_INTERPRETATION,
                       "评估：老年高血压管理临床实践指南（基于系统综述）",
                       "评估老年高血压风险：临床实践指南（基于系统综述）",
                       "老年患者的专家共识依从性：系统综述与荟萃分析",
                   ))]
        for topic in (store, store.for_topic(2)):
            topic.save(DEMO)
            publish(topic, records)
        metadata = path.with_name("types.json")
        metadata.write_text(json.dumps([
            {"pmid": records[index].pmid, "publication_types": types}
            for index, types in ((0, ["Clinical Trial, Veterinary"]),
                                 (2, ["Review", "Consensus Development Conference"]),
                                 (3, ["Review", "Practice Guideline"]),
                                 (5, ["Systematic Review", "Meta-Analysis"]),
                                 *((index, ["Review"]) for index in range(7, len(records))))
        ]))
        self.assertEqual(apply_publication_types(path, metadata), {"matched": 12, "updated": 12})
        (veterinary, human, consensus, review, mouse, adherence, human_with_condition, chinese, english,
         plain, ascii_colon, fullwidth_colon, assessment, declaration, consensus_review) = (
             store.work_id(paper.pmid) for paper in records
         )
        clinical = [human, human_with_condition]
        syntheses = [review, adherence, plain, ascii_colon, fullwidth_colon, assessment, consensus_review]
        with offline_inbox(path) as base:
            for scope in ("/catalog?", "/?scope=history&", "/?topic=2&scope=history&"):
                html = self.get(base, scope)
                stats = counts_and_links(html)
                with self.subTest(scope=scope, summary=True):
                    self.assertIn("全量 15 · 已分类 13 · 分类待核 2", html)
                for label, expected in (("临床研究", clinical), ("共识", [consensus, chinese, english, declaration]),
                                        ("综述与证据综合", syntheses), ("分类待核", [veterinary, mouse])):
                    with self.subTest(scope=scope, label=label):
                        count, href = stats[label]
                        self.assertEqual((count, sorted(work_ids(self.get(base, href)))),
                                         (len(expected), sorted(expected)))
                for filters, expected in (("tag=clinical&tag=rct", clinical),
                                          ("type=clinical&tag=clinical&tag=rct", clinical),
                                          ("type=unclassified&tag=animal&tag=rct", [veterinary, mouse]),
                                          ("type=consensus&tag=clinical", [declaration]),
                                          ("type=synthesis&tag=clinical", [review, adherence, assessment, consensus_review]),
                                          ("type=synthesis&tag=clinical&tag=meta_analysis", [adherence, consensus_review]),
                                          ("tag=clinical", [*clinical, review, adherence, assessment, declaration, consensus_review]),
                                          ("tag=animal", [veterinary, human, mouse]),
                                          ("tag=rct", [veterinary, *clinical, mouse]),
                                          ("tag=meta_analysis", [adherence, consensus_review])):
                    with self.subTest(scope=scope, filters=filters):
                        self.assertCountEqual(work_ids(self.get(base, scope + filters)), expected)

    def test_report_counts_match_every_drilldown_and_tag_intersection(self):
        self.store.decide(self.meta, "included")
        self.b.decide(self.meta, "skipped")
        with offline_inbox(self.path) as base:
            for url, total in (("/catalog", 9), ("/?scope=history", 9), ("/?topic=2&scope=history", 2),
                               ("/?topic=2&filter=skipped&arrival=period", 1), ("/?filter=included", 1)):
                with self.subTest(url=url):
                    html = self.get(base, url)
                    links = counts_and_links(html)
                    self.assertEqual(len(work_ids(html)), total)
                    classified = sum(links[label][0] for key, label in TYPES.items() if key != "unclassified")
                    self.assertEqual(classified + links["分类待核"][0], total)
                    self.assertIn(f"全量 {total} · 已分类 {classified} · 分类待核 {total - classified}", html)
                    for number, href in links.values():
                        ids = work_ids(self.get(base, href))
                        self.assertEqual(len(set(ids)), number, href)
                        self.assertEqual(len(ids), number, href)
            for url in ("/catalog?", "/?topic=2&scope=history&filter=skipped&"):
                html = self.get(base, url + "type=synthesis&tag=clinical&tag=meta_analysis")
                self.assertEqual(work_ids(html), [self.meta])
                self.assertIn("tag=clinical&amp;tag=meta_analysis", html)
            self.assertEqual(work_ids(self.get(base, "/?type=mechanism&tag=animal&tag=in_vitro&tag=organoid")),
                             [self.store.work_id(self.records[1].pmid)])
            self.assertEqual(work_ids(self.get(base, "/?type=mechanism&tag=animal&tag=clinical")), [])
            self.assertEqual(work_ids(self.get(base, "/catalog?type=unclassified")), [self.unknown])
            period = self.get(base, "/?topic=2&filter=skipped&arrival=period")
            self.assertIn("UTC", period)
            self.assertIn("本期新增 <span>1</span>", period)

    @unittest.skipUnless(sqlite3.sqlite_version_info >= (3, 35), "SQLite 3.35+ required to construct schema 8 fixture")
    def test_migrate_version_eight_with_automatic_types_and_tags(self):
        self.store.decide(self.meta, "included")
        self.b.decide(self.meta, "skipped")
        with self.store.connection(write=True) as db:
            # These early schemas predate the reader projection and its work flag.
            for view in reversed(READER_VIEWS):
                db.execute(f"DROP VIEW {view}")
            db.execute("ALTER TABLE work DROP COLUMN reader_merge_review")
            db.execute("DROP TABLE classification_revision")
            db.execute("ALTER TABLE work DROP COLUMN automatic_type")
            db.execute("ALTER TABLE work DROP COLUMN automatic_tags")
            db.execute("ALTER TABLE work DROP COLUMN publication_types")
            db.execute("PRAGMA user_version=8")
        original = self.path
        self.path = original.with_name("upgraded.sqlite3")
        copy_database(original, self.path, upgrade=True)
        self.store = Store(self.path)
        migrated = reconcile(original, self.path, upgrade=True)
        self.assertTrue(migrated["matches"])
        self.assertEqual((migrated["before_user_version"], migrated["after_user_version"]), (8, SCHEMA_VERSION))
        with self.store.connection() as db:
            self.assertEqual(dict(db.execute("SELECT automatic_type,count(*) FROM work GROUP BY automatic_type")),
                             dict.fromkeys(TYPES, 1))
            self.assertEqual(db.execute("SELECT automatic_tags FROM work WHERE id=?", (self.meta,)).fetchone()[0],
                             '["clinical", "meta_analysis"]')
            self.assertEqual(db.execute("SELECT count(*) FROM classification_revision").fetchone()[0], 0)
        self.assertEqual(self.store.view("all", history=True)[1], {"included": 1, "pending": 8})
        self.assertEqual(self.store.for_topic(2).view("all", history=True)[1], {"skipped": 1, "pending": 1})

    def test_migrate_version_nine_recomputes_automatic_results_and_keeps_manual_revision(self):
        trial = Paper("900000010", "A randomized controlled trial in mice", "2024", "2024-01-01", "Fixture")
        meta = Paper("900000011", "A meta-analysis of randomized controlled trials in mice",
                     "2024", "2024-01-01", "Fixture")
        publish(self.store, (trial, meta))
        trial_id, meta_id = [self.store.work_id(paper.pmid) for paper in (trial, meta)]
        with self.store.connection(write=True) as db:
            db.execute("PRAGMA user_version=9")
            db.executemany("UPDATE work SET automatic_type=?,automatic_tags=? WHERE id=?", (
                ("clinical", '["clinical", "animal", "rct"]', trial_id),
                ("synthesis", '["clinical", "animal", "rct", "meta_analysis"]', meta_id),
            ))
            db.execute("""INSERT INTO classification_revision(work_id,origin_id,literature_type,tags)
                          VALUES (?,?,?,?)""", (meta_id, meta_id, "mechanism", '["animal"]'))
            revision = tuple(db.execute("SELECT * FROM classification_revision").fetchone())
        original = self.path
        self.path = original.with_name("upgraded.sqlite3")
        copy_database(original, self.path, upgrade=True)
        migrated = reconcile(original, self.path, upgrade=True)
        self.assertTrue(migrated["matches"])
        self.assertEqual((migrated["before_user_version"], migrated["after_user_version"]), (9, SCHEMA_VERSION))
        self.store = Store(self.path)
        with self.store.connection() as db:
            self.assertEqual([tuple(row) for row in db.execute(
                "SELECT automatic_type,automatic_tags FROM work WHERE id IN (?,?) ORDER BY id", (trial_id, meta_id)
            )], [("unclassified", '["animal", "rct"]'), ("synthesis", '["animal", "rct", "meta_analysis"]')])
            self.assertEqual(tuple(db.execute("SELECT * FROM classification_revision").fetchone()), revision)
        meta_paper = next(paper for paper in self.store.catalog() if paper["id"] == meta_id)
        self.assertEqual((meta_paper["literature_type"], meta_paper["tags"]), ("mechanism", ("animal",)))
        with self.store.connection(write=True) as db:
            db.execute("UPDATE work SET automatic_type='clinical' WHERE id=?", (trial_id,))
        self.assertFalse(reconcile(original, self.path, upgrade=True)["matches"])

    @unittest.skipUnless(sqlite3.sqlite_version_info >= (3, 35), "SQLite 3.35+ required to construct schema 10 fixture")
    def test_migrate_version_ten_leaves_title_only_mechanism_pending(self):
        paper = Paper("900000010", "Signaling mechanisms in mice", "2024", "2024-01-01", "Fixture")
        publish(self.store, (paper,))
        work = self.store.work_id(paper.pmid)
        with self.store.connection(write=True) as db:
            for view in reversed(READER_VIEWS):
                db.execute(f"DROP VIEW {view}")
            db.execute("ALTER TABLE work DROP COLUMN reader_merge_review")
            db.execute("ALTER TABLE work DROP COLUMN publication_types")
            db.execute("PRAGMA user_version=10")
            db.execute("UPDATE work SET automatic_type='mechanism' WHERE id=?", (work,))
        upgraded = self.path.with_name("upgraded.sqlite3")
        self.assertTrue(copy_database(self.path, upgraded, upgrade=True)["matches"])
        with Store(upgraded).connection() as db:
            self.assertEqual(tuple(db.execute("SELECT automatic_type,automatic_tags,publication_types FROM work "
                                              "WHERE id=?", (work,)).fetchone()),
                             ("unclassified", '["animal"]', '[]'))

    @unittest.skipUnless(sqlite3.sqlite_version_info >= (3, 35), "SQLite 3.35+ required to construct schema 11 fixture")
    def test_migrate_version_eleven_resumes_staged_pubmed_batch_and_keeps_evidence(self):
        paper = self.records[-1]
        run_id = self.store.enqueue("backfill")
        self.store.claim()
        self.store.snapshot(run_id, [paper.pmid], "fixture-search")
        self.store.stage(run_id, 0, [paper], "fixture-batch")
        with self.store.connection(write=True) as db:
            db.execute("ALTER TABLE staging DROP COLUMN publication_types")
            db.execute("PRAGMA user_version=11")
            db.execute("UPDATE work SET publication_types=?,automatic_type='synthesis' WHERE id=?",
                       ('["practice guideline", "review"]', self.unknown))
        upgraded = self.path.with_name("upgraded.sqlite3")
        self.assertTrue(copy_database(self.path, upgraded, upgrade=True)["matches"])
        resumed = Store(upgraded)
        self.assertEqual(resumed.claim()["next_offset"], 1)
        resumed.complete(run_id)
        with resumed.connection() as db:
            row = db.execute("SELECT publication_types,automatic_type FROM work WHERE id=?", (self.unknown,)).fetchone()
            self.assertEqual(tuple(row), ('["practice guideline", "review"]', "consensus"))
            self.assertEqual(db.execute("SELECT changed_count FROM run WHERE id=?", (run_id,)).fetchone()[0], 0)

    def test_migrate_version_twelve_recomputes_both_rules_and_retains_shared_state(self):
        records = [Paper(str(900_000_010 + i), title, "2024", "2024-01-01", "Fixture")
                   for i, title in enumerate((VETERINARY_TRIAL, CONSENSUS_STATEMENT))]
        for topic in (self.store, self.b):
            publish(topic, records)
        trial, statement = [self.store.work_id(paper.pmid) for paper in records]
        paper = next(row for row in self.store.catalog() if row["id"] == trial)
        self.store.revise_classification(trial, "technology", ("animal",),
                                         expected_snapshot=classification_snapshot(paper))
        self.store.decide(trial, "included", zotero_library="fixture")
        self.b.decide(trial, "skipped")
        with self.store.connection(write=True) as db:
            db.execute("PRAGMA user_version=12")
            db.execute("UPDATE work SET automatic_type='clinical',automatic_tags=? WHERE id=?",
                       ('["clinical", "rct"]', trial))
            db.execute("UPDATE work SET automatic_type='synthesis',publication_types=? WHERE id=?",
                       ('["consensus development conference", "review"]', statement))
            db.execute("UPDATE zotero_sync SET state='ready',item_key='FIXTURE1',attachment_key='FIXTURE2'")
            original_binding = tuple(db.execute("SELECT * FROM zotero_sync WHERE work_id=?", (trial,)).fetchone())
            original_revision = db.execute("SELECT id FROM classification_revision WHERE work_id=?", (trial,)).fetchone()[0]

        upgraded = self.path.with_name("upgraded.sqlite3")
        command = [sys.executable, "-m", "inbox.maintenance"]
        self.assertTrue(json.loads(subprocess.check_output([*command, "upgrade", self.path, upgraded]))["matches"])
        report = json.loads(subprocess.check_output([*command, "reconcile", "--upgrade", self.path, upgraded]))
        self.assertTrue(report["matches"])
        self.assertEqual((report["before_user_version"], report["after_user_version"]), (12, SCHEMA_VERSION))
        reopened = Store(upgraded)
        with reopened.connection() as db:
            automatic = {row["id"]: (row["automatic_type"], json.loads(row["automatic_tags"]))
                         for row in db.execute("SELECT id,automatic_type,automatic_tags FROM work WHERE id IN (?,?)",
                                               (trial, statement))}
            self.assertEqual(automatic, {trial: ("unclassified", ["animal", "rct"]), statement: ("consensus", [])})
            self.assertEqual(tuple(db.execute("SELECT * FROM zotero_sync WHERE work_id=?", (trial,)).fetchone()),
                             original_binding)
        for topic, decision in ((reopened, "included"), (reopened.for_topic(2), "skipped")):
            paper = next(row for row in topic.view(decision, history=True)[2] if row["id"] == trial)
            self.assertEqual((paper["classification_revision"], paper["literature_type"], paper["tags"]),
                             (original_revision, "technology", ("animal",)))

    def test_migrate_version_thirteen_recomputes_and_resumes_committed_batch(self):
        trial = Paper("900000010", "Canine osteoarthritis: a randomized clinical trial", "2024", "2024-01-01",
                      "Fixture", publication_types=("clinical trial, veterinary",))
        human = Paper("900000011", "From mouse models to a randomized controlled trial in older adults",
                      "2024", "2024-01-01", "Fixture")
        statement = Paper("900000012", "基于系统综述的专家共识", "2024", "2024-01-01", "Fixture",
                          publication_types=("consensus development conference", "review"))
        records = (trial, human, statement)
        for topic in (self.store, self.b):
            publish(topic, records)
        ids = [self.store.work_id(paper.pmid) for paper in records]
        paper = next(row for row in self.store.catalog() if row["id"] == ids[0])
        self.store.revise_classification(ids[0], "technology", ("animal",),
                                         expected_snapshot=classification_snapshot(paper))
        self.store.decide(ids[0], "included", zotero_library="fixture")
        self.b.decide(ids[0], "skipped")
        pending = Paper("900000013", "Veterinary outcomes in a clinical trial", "2024", "2024-01-01", "Fixture",
                        publication_types=("clinical trial, veterinary", "randomized controlled trial"))
        run_id = self.b.enqueue("backfill")
        self.b.claim(topic_id=2)
        self.b.snapshot(run_id, [pending.pmid], "fixture-search")
        self.b.stage(run_id, 0, [pending], "fixture-batch")
        with self.store.connection(write=True) as db:
            db.execute("PRAGMA user_version=13")
            db.executemany("UPDATE work SET automatic_type=?,automatic_tags=? WHERE id=?", (
                ("clinical", '["clinical", "rct"]', ids[0]),
                ("unclassified", '["animal", "rct"]', ids[1]),
                ("synthesis", '[]', ids[2]),
            ))
            db.execute("UPDATE zotero_sync SET state='ready',item_key='FIXTURE1',attachment_key='FIXTURE2'")
            original_binding = tuple(db.execute("SELECT * FROM zotero_sync").fetchone())
            original_revision = tuple(db.execute("SELECT * FROM classification_revision").fetchone())
        upgraded = self.path.with_name("upgraded.sqlite3")
        command = [sys.executable, "-m", "inbox.maintenance"]
        self.assertTrue(json.loads(subprocess.check_output([*command, "upgrade", self.path, upgraded]))["matches"])
        report = json.loads(subprocess.check_output([*command, "reconcile", "--upgrade", self.path, upgraded]))
        self.assertTrue(report["matches"])
        self.assertEqual((report["before_user_version"], report["after_user_version"]), (13, SCHEMA_VERSION))
        reopened = Store(upgraded)
        other = reopened.for_topic(2)
        with reopened.connection() as db:
            automatic = {row["id"]: (row["automatic_type"], json.loads(row["automatic_tags"]))
                         for row in db.execute("SELECT id,automatic_type,automatic_tags FROM work")}
            self.assertEqual([automatic[work] for work in ids], [
                ("unclassified", ["animal", "rct"]), ("clinical", ["clinical", "animal", "rct"]), ("consensus", []),
            ])
            self.assertEqual(tuple(db.execute("SELECT * FROM zotero_sync").fetchone()), original_binding)
            self.assertEqual(tuple(db.execute("SELECT * FROM classification_revision").fetchone()), original_revision)
        for topic, decision in ((reopened, "included"), (other, "skipped")):
            paper = next(row for row in topic.view(decision, history=True)[2] if row["id"] == ids[0])
            self.assertEqual((paper["literature_type"], paper["tags"]), ("technology", ("animal",)))
        run = other.claim(topic_id=2)
        self.assertEqual((run["id"], run["next_offset"], run["search_sha"]), (run_id, 1, "fixture-search"))
        other.complete(run_id)
        staged_id = other.work_id(pending.pmid)
        paper = next(row for row in other.view("all", history=True)[2] if row["id"] == staged_id)
        self.assertEqual((paper["literature_type"], paper["tags"]), ("unclassified", ("animal", "rct")))

    def test_migrate_version_fourteen_recomputes_and_resumes_committed_batch(self):
        mouse = Paper("900000010", MOUSE_TRIAL_WITH_HUMAN_BACKGROUND, "2024", "2024-01-01", "Fixture")
        review = Paper("900000011", GUIDELINE_ADHERENCE, "2024", "2024-01-01", "Fixture",
                       publication_types=("meta-analysis", "systematic review"))
        for topic in (self.store, self.b):
            publish(topic, (mouse, review))
        mouse_id, review_id = (self.store.work_id(paper.pmid) for paper in (mouse, review))
        paper = next(row for row in self.store.catalog() if row["id"] == mouse_id)
        self.store.revise_classification(mouse_id, "technology", ("animal",),
                                         expected_snapshot=classification_snapshot(paper))
        self.store.decide(mouse_id, "included", zotero_library="fixture")
        self.b.decide(mouse_id, "skipped")
        staged = Paper("900000012", review.title, "2024", "2024-01-01", "Fixture",
                       publication_types=review.publication_types)
        run_id = self.b.enqueue("backfill")
        self.b.claim(topic_id=2)
        self.b.snapshot(run_id, [staged.pmid], "fixture-search")
        self.b.stage(run_id, 0, [staged], "fixture-batch")
        with self.store.connection(write=True) as db:
            db.execute("PRAGMA user_version=14")
            db.executemany("UPDATE work SET automatic_type=?,automatic_tags=? WHERE id=?", (
                ("clinical", '["clinical", "animal", "rct"]', mouse_id),
                ("consensus", '["clinical", "meta_analysis"]', review_id),
            ))
            db.execute("UPDATE zotero_sync SET state='ready',item_key='FIXTURE1',attachment_key='FIXTURE2'")
        upgraded = self.path.with_name("upgraded.sqlite3")
        command = [sys.executable, "-m", "inbox.maintenance"]
        self.assertTrue(json.loads(subprocess.check_output([*command, "upgrade", self.path, upgraded]))["matches"])
        report = json.loads(subprocess.check_output([*command, "reconcile", "--upgrade", self.path, upgraded]))
        self.assertTrue(report["matches"])
        self.assertEqual((report["before_user_version"], report["after_user_version"]), (14, SCHEMA_VERSION))
        reopened = Store(upgraded)
        other = reopened.for_topic(2)
        with reopened.connection() as db:
            automatic = {row["id"]: (row["automatic_type"], json.loads(row["automatic_tags"]))
                         for row in db.execute("SELECT id,automatic_type,automatic_tags FROM work WHERE id IN (?,?)",
                                               (mouse_id, review_id))}
        self.assertEqual(automatic, {mouse_id: ("unclassified", ["animal", "rct"]),
                                     review_id: ("synthesis", ["clinical", "meta_analysis"])})
        for topic, decision in ((reopened, "included"), (other, "skipped")):
            paper = next(row for row in topic.view(decision, history=True)[2] if row["id"] == mouse_id)
            self.assertEqual((paper["literature_type"], paper["tags"]), ("technology", ("animal",)))
        run = other.claim(topic_id=2)
        self.assertEqual((run["id"], run["next_offset"], run["search_sha"]), (run_id, 1, "fixture-search"))
        other.complete(run_id)
        paper = next(row for row in other.view("all", history=True)[2] if row["id"] == other.work_id(staged.pmid))
        self.assertEqual((paper["literature_type"], paper["tags"]), ("synthesis", ("clinical", "meta_analysis")))

    def test_migrate_version_fifteen_recomputes_automatic_values(self):
        records = [
            Paper("900000010", HUMAN_TRIAL_WITH_CONDITION, "2024", "2024-01-01", "Fixture"),
            Paper("900000011", CHINESE_CONSENSUS_WITH_BASIS, "2024", "2024-01-01", "Fixture",
                  publication_types=("review",)),
            Paper("900000012", ENGLISH_CONSENSUS_WITH_BASIS, "2024", "2024-01-01", "Fixture",
                  publication_types=("review",)),
        ]
        for topic in (self.store, self.b):
            publish(topic, records[:2])
        human, chinese = (self.store.work_id(paper.pmid) for paper in records[:2])
        paper = next(row for row in self.store.catalog() if row["id"] == chinese)
        self.store.revise_classification(chinese, "standard", ("clinical",),
                                         expected_snapshot=classification_snapshot(paper))
        self.store.decide(chinese, "included", zotero_library="fixture")
        self.b.decide(chinese, "skipped")
        run_id = self.b.enqueue("backfill")
        self.b.claim(topic_id=2)
        self.b.snapshot(run_id, [records[2].pmid], "fixture-search")
        self.b.stage(run_id, 0, records[2:], "fixture-batch")
        with self.store.connection(write=True) as db:
            db.execute("PRAGMA user_version=15")
            db.executemany("UPDATE work SET automatic_type=?,automatic_tags=? WHERE id=?", (
                ("unclassified", '["rct"]', human),
                ("synthesis", '[]', chinese),
            ))
            db.execute("UPDATE zotero_sync SET state='ready',item_key='FIXTURE1',attachment_key='FIXTURE2'")
        upgraded = self.path.with_name("upgraded.sqlite3")
        command = [sys.executable, "-m", "inbox.maintenance"]
        self.assertTrue(json.loads(subprocess.check_output([*command, "upgrade", self.path, upgraded]))["matches"])
        report = json.loads(subprocess.check_output([*command, "reconcile", "--upgrade", self.path, upgraded]))
        self.assertTrue(report["matches"])
        self.assertEqual((report["before_user_version"], report["after_user_version"]), (15, SCHEMA_VERSION))
        reopened = Store(upgraded)
        other = reopened.for_topic(2)
        with reopened.connection() as db:
            automatic = {row["id"]: (row["automatic_type"], json.loads(row["automatic_tags"]))
                         for row in db.execute("SELECT id,automatic_type,automatic_tags FROM work WHERE id IN (?,?)",
                                               (human, chinese))}
        self.assertEqual(automatic, {human: ("clinical", ["clinical", "rct"]), chinese: ("consensus", [])})
        for topic, decision in ((reopened, "included"), (other, "skipped")):
            paper = next(row for row in topic.view(decision, history=True)[2] if row["id"] == chinese)
            self.assertEqual((paper["literature_type"], paper["tags"]), ("standard", ("clinical",)))
        run = other.claim(topic_id=2)
        self.assertEqual((run["id"], run["next_offset"], run["search_sha"]), (run_id, 1, "fixture-search"))
        other.complete(run_id)
        english = other.work_id(records[2].pmid)
        paper = next(row for row in other.view("all", history=True)[2] if row["id"] == english)
        self.assertEqual((paper["literature_type"], paper["tags"]), ("consensus", ()))

    def test_migrate_version_sixteen_recomputes_consensus_interpretations(self):
        records = [
            Paper("900000010", CHINESE_CONSENSUS_INTERPRETATION, "2024", "2024-01-01", "Fixture",
                  publication_types=("review",)),
            Paper("900000011", CHINESE_CONSENSUS_INTERPRETATION.replace("：", ":"), "2024", "2024-01-01", "Fixture"),
        ]
        for topic in (self.store, self.b):
            publish(topic, records)
        automatic, edited = (self.store.work_id(paper.pmid) for paper in records)
        self.store.decide(edited, "included", zotero_library="fixture")
        self.b.decide(edited, "skipped")
        with self.store.connection(write=True) as db:
            db.executemany("UPDATE work SET automatic_type='consensus' WHERE id=?", ((automatic,), (edited,)))
            db.execute("UPDATE zotero_sync SET state='ready',item_key='FIXTURE1',attachment_key='FIXTURE2'")
        paper = next(row for row in self.store.catalog() if row["id"] == edited)
        self.store.revise_classification(edited, "technology", ("clinical",),
                                         expected_snapshot=classification_snapshot(paper))
        with self.store.connection(write=True) as db:
            db.execute("PRAGMA user_version=16")
            revision = tuple(db.execute("SELECT * FROM classification_revision").fetchone())
            binding = tuple(db.execute("SELECT * FROM zotero_sync").fetchone())

        upgraded = self.path.with_name("upgraded.sqlite3")
        self.assertTrue(copy_database(self.path, upgraded, upgrade=True)["matches"])
        report = reconcile(self.path, upgraded, upgrade=True)
        self.assertTrue(report["matches"])
        self.assertEqual((report["before_user_version"], report["after_user_version"]), (16, SCHEMA_VERSION))
        with Store(upgraded).connection() as db:
            self.assertEqual(dict(db.execute("SELECT id,automatic_type FROM work WHERE id IN (?,?)",
                                             (automatic, edited))),
                             {automatic: "synthesis", edited: "unclassified"})
            self.assertEqual(tuple(db.execute("SELECT * FROM classification_revision").fetchone()), revision)
            self.assertEqual(tuple(db.execute("SELECT * FROM zotero_sync").fetchone()), binding)
        with offline_inbox(upgraded) as base:
            for route in ("/catalog?", "/?topic=1&scope=history&filter=included&",
                          "/?topic=2&scope=history&filter=skipped&"):
                with self.subTest(route=route):
                    html = self.get(base, route + "type=technology&tag=clinical")
                    self.assertEqual(work_ids(html), [edited])

    def test_offline_import_is_atomic_repeatable_and_rejects_a_stale_form(self):
        source = self.records[8]
        metadata = self.path.with_name("types.json")
        result = [{"pmid": source.pmid, "publication_types": ["Review", "Journal Article"]}]
        with offline_inbox(self.path) as base:
            html = self.get(base, "/catalog")
            snapshot = form_snapshot(html, self.unknown)
            token = re.search(r'name="csrf" value="([^"]+)"', html)[1]
            metadata.write_text(json.dumps(result + [{"pmid": "999999999", "publication_types": ["Review"]}]))
            with self.assertRaisesRegex(ValueError, "cannot find PMID"):
                apply_publication_types(self.path, metadata)
            self.assertEqual(form_snapshot(self.get(base, "/catalog"), self.unknown), snapshot)
            metadata.write_text(json.dumps(result))
            command = [sys.executable, "-m", "inbox.maintenance", "apply-publication-types", str(self.path), str(metadata)]
            self.assertEqual(json.loads(subprocess.check_output(command)), {"matched": 1, "updated": 1})
            result[0]["publication_types"] = ["journal article", " Review ", "review"]
            metadata.write_text(json.dumps(result))
            self.assertEqual(apply_publication_types(self.path, metadata), {"matched": 1, "updated": 0})
            with self.assertRaises(HTTPError) as failed:
                self.post(base, "/classification", {"csrf": token, "catalog": 1, "work": self.unknown,
                                                     "classification_snapshot": snapshot, "literature_type": "mechanism"})
            with failed.exception as response:
                self.assertEqual(response.code, 400)
                self.assertIn("请重新打开后保存", response.read().decode())
            for path in ("/catalog?", "/?scope=history&", "/?topic=2&scope=history&"):
                self.assertIn(self.unknown, work_ids(self.get(base, path + "type=synthesis")))

    def test_publication_types_follow_pmid_through_merge_and_title_update(self):
        title = TITLES[1][1]
        doi_only = record("europepmc", "fixture-types", doi="10.5555/publication-types")
        with self.store.connection(write=True) as db:
            target, = self.b._resolve(db, doi_only)[0]
            self.b._attach(db, 2, target)
        paper = Paper("900000010", title, "2024", "2024-01-01", "Fixture")
        publish(self.store, (paper,))
        donor = self.store.work_id(paper.pmid)
        self.assertLess(target, donor)
        metadata = self.path.with_name("types.json")
        metadata.write_text(json.dumps([{"pmid": paper.pmid, "publication_types": ["Review"]}]))
        apply_publication_types(self.path, metadata)
        snapshot = classification_snapshot(next(row for row in self.store.catalog() if row["id"] == donor))
        self.store.revise_classification(donor, "technology", ("animal",), expected_snapshot=snapshot)
        publish(self.store, (Paper(paper.pmid, "A signaling mechanism in mice", paper.date, paper.sort_date,
                                   paper.journal, doi_only.doi),))
        self.assertEqual(self.store.work_id(paper.pmid), target)
        self.assertEqual(apply_publication_types(self.path, metadata), {"matched": 1, "updated": 0})
        with self.store.connection() as db:
            self.assertEqual(tuple(db.execute("SELECT publication_types,automatic_type FROM work WHERE id=?",
                                              (target,)).fetchone()), ('["review"]', "synthesis"))
        for store in (self.store, self.b):
            row = next(row for row in store.view("all", history=True)[2] if row["id"] == target)
            self.assertEqual((row["literature_type"], row["tags"]), ("technology", ("animal",)))

    def test_stale_automatic_form_is_rejected_on_type_or_tag_change(self):
        paper = self.records[8]
        catalog = "/catalog"
        topic = "/?topic=2&scope=history"
        with offline_inbox(self.path) as base:
            html = self.get(base, catalog)
            token = re.search(r'name="csrf" value="([^"]+)"', html)[1]
            payload = {"csrf": token, "work": self.unknown}
            for path, view_fields, old, new, edit, title in (
                    (catalog, {"catalog": 1}, [None, "unclassified", []],
                     [None, "synthesis", ["clinical", "meta_analysis"]], ["animal"], TITLES[5][1]),
                    (topic, {"topic": 2, "scope": "history"}, [None, "synthesis", ["clinical", "meta_analysis"]],
                     [None, "synthesis", ["animal", "meta_analysis"]], ["clinical", "meta_analysis", "rct"],
                     "A meta-analysis in mice")):
                with self.subTest(path=path):
                    snapshot = form_snapshot(self.get(base, path), self.unknown)
                    self.assertEqual(json.loads(snapshot), old)
                    publish(self.store, (Paper(paper.pmid, title, paper.date, paper.sort_date, paper.journal),))
                    with self.assertRaises(HTTPError) as failed:
                        self.post(base, "/classification", dict(
                            payload, **view_fields, classification_snapshot=snapshot,
                            literature_type=old[1], literature_tag=edit))
                    with failed.exception as response:
                        self.assertEqual(response.code, 400)
                        html = response.read().decode()
                    self.assertIn("请重新打开后保存", html)
                    self.assertEqual(json.loads(form_snapshot(html, self.unknown)), new)
            fresh = form_snapshot(self.get(base, topic), self.unknown)
            _, html = self.post(base, "/classification", dict(
                payload, topic=2, scope="history", classification_snapshot=fresh,
                literature_type="synthesis", literature_tag=["animal", "meta_analysis", "rct"]))
            revision, kind, tags = json.loads(form_snapshot(html, self.unknown))
            self.assertIsInstance(revision, int)
            self.assertEqual((kind, tags), ("synthesis", ["animal", "rct", "meta_analysis"]))

    def test_edit_rescreen_and_restart_preserve_topic_decisions(self):
        self.store.decide(self.meta, "included")
        self.b.decide(self.meta, "skipped")
        with offline_inbox(self.path) as base:
            html = self.get(base, "/?topic=2&scope=history&filter=skipped")
            token = re.search(r'name="csrf" value="([^"]+)"', html)[1]
            payload = {"csrf": token, "topic": 2, "scope": "history", "filter": "skipped", "work": self.meta,
                       "literature_type": "unclassified", "classification_snapshot": form_snapshot(html, self.meta),
                       "literature_tag": ["clinical", "meta_analysis"], "type": "unclassified",
                       "tag": ["meta_analysis", "clinical"]}
            url, html = self.post(base, "/classification", payload)
            self.assertEqual(parse_qs(url.query)["tag"], ["clinical", "meta_analysis"])
            self.assertIn("分类待核 · 临床 · 荟萃分析（人工修订）", html)
            self.post(base, "/classification", payload)
            for changes in ({"literature_type": "standard"}, {"literature_tag": ["invalid"]},
                            {"work": self.store.work_id(self.records[0].pmid)}):
                with self.assertRaises(HTTPError) as failed:
                    self.post(base, "/classification", dict(payload, **changes))
                self.assertEqual(failed.exception.code, 400)
                failed.exception.close()
            revision = json.loads(form_snapshot(html, self.meta))[0]
            snapshot = form_snapshot(self.get(base, "/catalog"), self.unknown)
            self.post(base, "/classification", {"csrf": token, "catalog": 1, "work": self.unknown,
                                               "classification_snapshot": snapshot, "literature_type": "standard"})
            self.assertEqual(work_ids(self.get(base, "/catalog?type=standard")), [
                self.unknown, self.store.work_id(self.records[7].pmid)])
            self.post(base, "/triage-retry", {"csrf": token, "topic": 2, "version": self.b_version,
                                             "scope": "history"})
            meta = self.records[5]
            publish(self.store, (Paper(meta.pmid, "A prospective cohort in patients", meta.date, meta.sort_date,
                                       meta.journal),))
            self.get(base, "/?topic=2&scope=history")
            self.get(base, "/?scope=history")

        with offline_inbox(self.path) as base:
            _, html = self.post(base, "/decision", {
                "csrf": re.search(r'name="csrf" value="([^"]+)"', self.get(base, "/"))[1],
                "revision": decision_revision(self.get(base, "/?topic=2&scope=history"), 2, self.meta),
                "topic": 2, "scope": "history", "work": self.meta, "decision": "pending"})
            self.assertIn("分类待核 · 临床 · 荟萃分析（人工修订）", html)
            for url in ("/?filter=included", "/?topic=2&filter=pending"):
                self.assertIn(self.meta, work_ids(self.get(base, url + "&type=unclassified&tag=meta_analysis")))
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM classification_revision").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT id FROM classification_revision WHERE work_id=?",
                                        (self.meta,)).fetchone()[0], revision)
            self.assertEqual(db.execute("SELECT count(*) FROM triage_result WHERE work_id=? AND title=?",
                                        (self.meta, "A prospective cohort in patients")).fetchone()[0], 2)
            self.assertEqual(tuple(db.execute("SELECT automatic_type,automatic_tags FROM work WHERE id=?",
                                              (self.meta,)).fetchone()), ("clinical", '["clinical"]'))
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_late_identity_merge_retains_both_manual_revisions_and_uses_latest(self):
        work = self.store.work_id(self.records[0].pmid)
        doi_only = record("europepmc", "fixture-classification", doi="10.5555/classification")
        with self.store.connection(write=True) as db:
            other, = self.b._resolve(db, doi_only)[0]
            self.b._attach(db, 2, other)
        a_snapshot = classification_snapshot(next(paper for paper in self.store.catalog() if paper["id"] == work))
        b_snapshot = classification_snapshot(next(paper for paper in self.store.catalog() if paper["id"] == other))
        self.store.revise_classification(work, "clinical", ("rct",), expected_snapshot=a_snapshot)
        self.b.revise_classification(other, "technology", ("in_vitro",), expected_snapshot=b_snapshot)
        paper = self.records[0]
        publish(self.store, (Paper(paper.pmid, paper.title, paper.date, paper.sort_date, paper.journal,
                                   doi_only.doi),))
        with self.assertRaisesRegex(ValueError, "书目已归并"):
            self.b.revise_classification(other, "standard", (), expected_snapshot=b_snapshot)
        a_paper = next(paper for paper in self.store.view("all", history=True)[2] if paper["id"] == work)
        b_paper = next(paper for paper in self.b.view("all", history=True)[2] if paper["id"] == work)
        for paper in (a_paper, b_paper):
            self.assertEqual((paper["literature_type"], paper["tags"]), ("technology", ("in_vitro",)))
        with self.store.connection() as db:
            self.assertEqual([tuple(row) for row in db.execute(
                "SELECT origin_id,literature_type FROM classification_revision WHERE work_id=? ORDER BY id", (work,)
            )], [(work, "clinical"), (other, "technology")])
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
