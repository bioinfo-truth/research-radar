"""Public, isolated trial configuration for one-hop citation discovery.

The three seeds are the trial PMIDs archived on research-radar#13. They are
provisional: the final milestone seeds and long-term tracking list come from #13.
No PubMed request is made by this module; citation collection uses Europe PMC
and OpenAlex only.
"""

import argparse
import fcntl
import json
import platform
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from .citations import CitationClient
from .store import Store
from .worker import Worker, collect_citations

ISSUE = "https://github.com/bioinfo-truth/research-radar/issues/19"
ARCHIVE = "https://github.com/bioinfo-truth/research-radar/issues/13#issuecomment-7544251458"

TRIAL_TOPIC = {
    "name": "菌群移植与炎症性肠病（隔离试用）",
    "scope": "粪菌移植（FMT）治疗克罗恩病与溃疡性结肠炎的临床研究，含随机试验、队列及定植/机制研究。",
    "criteria": ("收录 IBD 人群的 FMT 临床结局、定植与安全性研究；"
                 "略过非 IBD 适应症、纯方法学或无临床结局的文献。"),
    "query": ('("fecal microbiota transplantation"[tiab] OR "faecal microbiota transplantation"[tiab] '
              'OR "microbiota transplant"[tiab] OR FMT[tiab]) AND '
              '("inflammatory bowel disease"[tiab] OR "Crohn\'s disease"[tiab] '
              'OR "ulcerative colitis"[tiab])'),
    "start": "2026-01-01",
    "end": "2026-12-09",
}

TRIAL_SEEDS = (
    {
        "pmid": "42860401",
        "doi": "10.1038/s41467-026-77455-7",
        "title": ("Fecal microbiota transplantation for the decolonization of mucosal "
                  "adherent-invasive Escherichia coli in Crohn's disease: an open-label pilot study."),
        "direction": "克罗恩病 · FMT 去定植黏膜黏附性 AIEC（探索性开放标签 pilot）",
        "reason": ("#13 归档试用种子：评估 FMT 对克罗恩病患者黏膜 AIEC 定植的影响，"
                   "是课题的机制-干预基线证据。最终名单由 #13 补齐。"),
        "url": "https://pubmed.ncbi.nlm.nih.gov/42860401/",
        "tracking": 1,
        "tracking_reason": ("关键机制-干预证据；持续跟踪其前向引文以发现 AIEC 去定植的验证与联合策略研究。"),
    },
    {
        "pmid": "43034047",
        "doi": "10.1093/ibd/izag236",
        "title": ("Microbiota transplant therapy improves ulcerative colitis symptoms independent "
                  "of donor engraftment in a pilot randomized placebo-controlled trial."),
        "direction": "溃疡性结肠炎 · 微生物移植改善症状（pilot 随机安慰剂对照试验）",
        "reason": ("#13 归档试用种子：报告症状改善独立于供体定植，是疗效与定植机制的关键临床证据。"
                   "最终名单由 #13 补齐。"),
        "url": "https://pubmed.ncbi.nlm.nih.gov/43034047/",
        "tracking": 1,
        "tracking_reason": "关键临床证据；持续跟踪前向引文以核对疗效复现与定植机制。",
    },
    {
        "pmid": "43109530",
        "doi": "10.3349/ymj.2026.1301",
        "title": ("Gut Environmental Factors Associated with Clinical Outcomes after Fecal "
                  "Microbiota Transplantation in Patients with Ulcerative Colitis."),
        "direction": "溃疡性结肠炎 · FMT 后临床结局的肠道环境因素（前瞻队列）",
        "reason": ("#13 归档试用种子：分析 FMT 后结局相关的肠道环境因素，是课题的队列证据。"
                   "最终名单由 #13 补齐。"),
        "url": "https://pubmed.ncbi.nlm.nih.gov/43109530/",
        "tracking": 1,
        "tracking_reason": "关键队列证据；持续跟踪前向引文以补充结局预测因素。",
    },
)


def load(store):
    """Save the trial topic and provisional seeds idempotently; return (version, added)."""
    with store.connection() as db:
        current = store.topic(db)
    if current and current["name"] != TRIAL_TOPIC["name"]:
        raise ValueError("该试用库已有其他主题。请使用新的 --db 路径，避免覆盖已有主题。")
    version = store.save(TRIAL_TOPIC, expected_version=current["version"] if current else 0)
    existing = {row["pmid"] for row in store.seeds()}
    added = []
    for seed in TRIAL_SEEDS:
        if seed["pmid"] in existing:
            continue
        store.add_seed(seed)
        added.append(seed["pmid"])
    return version, added


def collect(store):
    """Run one explicit all-direction round (or resume it) and return its receipt."""
    with store.connection() as db:
        if db.execute("""SELECT 1 FROM citation_run WHERE scheduled_at IS NOT NULL
                         AND state IN ('queued','running')""").fetchone():
            raise ValueError("已有定期引文任务，请先用 --track-once 继续。")
    run = store.claim_citation()
    if run is None:
        store.enqueue_citation()
        run = store.claim_citation()
    collect_citations(store, CitationClient(), run)
    return store.citation_runs(run_id=run["id"])[0]


def track_once(store, interval):
    """Wait for the inbox worker's timer in an isolated database, then report one round."""
    with store.connection() as db:
        if db.execute("""SELECT 1 FROM run WHERE state IN ('queued','running')
                         UNION ALL SELECT 1 FROM citation_run WHERE scheduled_at IS NULL
                         AND state IN ('queued','running')""").fetchone():
            raise ValueError("请先完成试用库中已有的手动采集。")
        topic = store.topic(db)
        pending = db.execute(
            "SELECT 1 FROM citation_run WHERE scheduled_at IS NOT NULL AND state IN ('queued','running')"
        ).fetchone()
        if not pending and (not topic or not db.execute(
            "SELECT 1 FROM seed WHERE version=? AND tracking=1", (topic["version"],)
        ).fetchone()):
            raise ValueError("请先标记至少一篇试用种子。")
        baseline = dict(zip(("topic_candidates", "citation_candidates", "unique_works"), db.execute(
            """SELECT (SELECT count(DISTINCT work_id) FROM discovery),
                      (SELECT count(DISTINCT work_id) FROM citation_path),
                      (SELECT count(*) FROM work)"""
        ).fetchone()))
    started = datetime.now(UTC).isoformat()
    worker = Worker(store, None, 0, tracking_interval=interval)
    run_id = worker.run(tracking_once=True)
    if run_id is None:
        raise RuntimeError("定时试用在取得回执前停止。")
    return {"issue": ISSUE, "archive": ARCHIVE, "timer_started_at": started,
            "interval_seconds": interval, "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
            "environment": f"{platform.system()} {platform.machine()}", "baseline": baseline,
            "run": store.citation_runs(run_id=run_id)[0]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="isolated trial database path")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--collect", action="store_true",
                      help="run one manual citation round headlessly and print its receipt")
    mode.add_argument("--track-once", action="store_true",
                      help="wait for the citation timer and print one scheduled round as JSON")
    parser.add_argument("--tracking-interval-seconds", type=int, default=2,
                        help="short timer for --track-once (default: 2 seconds)")
    options = parser.parse_args()
    if options.tracking_interval_seconds < 1:
        parser.error("tracking trial interval must be positive")
    options.db = options.db.expanduser().resolve()
    options.db.parent.mkdir(parents=True, exist_ok=True)
    with options.db.with_suffix(options.db.suffix + ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("another inbox process is using this database")
        store = Store(options.db)
        try:
            version, added = load(store)
            if options.track_once:
                result = track_once(store, options.tracking_interval_seconds)
                print(json.dumps(result, ensure_ascii=False, indent=2))
                if result["run"]["state"] != "complete":
                    raise SystemExit(1)
                return
            if options.collect:
                receipt = collect(store)
        except ValueError as error:
            parser.error(str(error))
        print(f"trial topic v{version}: {TRIAL_TOPIC['name']}")
        print(f"seeds added: {', '.join(added) if added else 'none (already present)'}")
        if options.collect:
            print(json.dumps(receipt, ensure_ascii=False, indent=2))
            return
        print(f"collect: python3 -m inbox.trial --db {options.db} --collect")
        print(f"track:   python3 -m inbox.trial --db {options.db} --track-once")
        print(f"browse:  python3 -m inbox --db {options.db}")


if __name__ == "__main__":
    main()
