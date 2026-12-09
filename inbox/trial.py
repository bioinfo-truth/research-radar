"""Public, isolated trial configuration for one-hop citation discovery.

The three seeds are the trial PMIDs archived on research-radar#13. They are
provisional: the final milestone seeds and long-term tracking list come from #13.
No PubMed request is made by this module; citation collection uses Europe PMC
and OpenAlex only.
"""

import argparse
import json
from pathlib import Path

from .citations import CitationClient
from .store import Store
from .worker import collect_citations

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
    """Run one explicit citation round (or resume it) and return its receipt."""
    run = store.claim_citation()
    if run is None:
        store.enqueue_citation()
        run = store.claim_citation()
    collect_citations(store, CitationClient(), run)
    return store.citation_runs()[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="isolated trial database path")
    parser.add_argument("--collect", action="store_true",
                        help="run one citation round headlessly and print its receipt")
    options = parser.parse_args()
    options.db = options.db.expanduser().resolve()
    options.db.parent.mkdir(parents=True, exist_ok=True)
    store = Store(options.db)
    version, added = load(store)
    print(f"trial topic v{version}: {TRIAL_TOPIC['name']}")
    print(f"seeds added: {', '.join(added) if added else 'none (already present)'}")
    if options.collect:
        receipt = collect(store)
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return
    print(f"collect: python3 -m inbox.trial --db {options.db} --collect")
    print(f"browse:  python3 -m inbox --db {options.db}")


if __name__ == "__main__":
    main()
