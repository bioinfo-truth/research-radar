"""Global literature types from title and publication-type evidence."""

import json
import re


TYPES = {
    "clinical": "临床研究",
    "mechanism": "机制研究",
    "technology": "技术与工程",
    "model": "算法模型",
    "resource": "数据库与资源",
    "synthesis": "综述与证据综合",
    "consensus": "共识",
    "standard": "标准",
    "unclassified": "分类待核",
}
TAGS = {
    "clinical": "临床",
    "animal": "动物实验",
    "in_vitro": "体外实验",
    "organoid": "类器官",
    "rct": "随机对照试验",
    "meta_analysis": "荟萃分析",
}

TAG_PATTERNS = {
    "clinical": r"\b(?:clinical|patients?|human subjects?|humans|healthy volunteers?|cohort study|case series)\b|临床|患者|队列研究",
    "animal": (
        r"\b(?:mice|mouse|rats?|murine|animal models?|zebrafish)\b"
        r"|\b(?:veterinary|canine|feline|equine) (?:clinical |controlled )?(?:trials?|stud(?:y|ies)|patients?)\b"
        r"|\b(?:in|among|on) (?:\d+ )?(?:(?:client-owned|companion|domestic|healthy|adult) )*"
        r"(?:animals?|dogs?|cats?|horses?|cattle|pigs?|sheep|goats?|rabbits?)\b(?!['’]|[ -]+(?:owners?|handlers?|bites?)\b)"
        r"|动物实验|动物模型|小鼠|大鼠|兽医(?:临床|试验)|在(?:犬|猫|马)中"
    ),
    "in_vitro": r"\b(?:in[ -]vitro|cell cultures?|cultured cells|cell lines?)\b|体外|细胞培养|细胞系",
    "organoid": r"\borganoids?\b|类器官",
    "rct": r"\brandomi[sz]ed(?:[ -]controlled)? (?:veterinary )?(?:clinical )?trials?\b|随机对照试验",
    "meta_analysis": r"\bmeta[ -]?analy(?:sis|ses)\b|荟萃分析|Meta分析",
}

TYPE_PATTERNS = {
    "standard": r"\b(?:international standard|technical standard|standard specification|ISO[/ -]\d+)\b|国际标准|国家标准|团体标准|技术标准",
    "consensus": (
        r"\b(?:consensus (?:statement|recommendations?|report)|expert consensus|(?:clinical|practice) guidelines?)\b"
        r"|专家共识|临床指南|共识声明"
    ),
    "synthesis": r"\b(?:systematic review|scoping review|umbrella review|narrative review|literature review|a review)\b|系统评价|系统综述|范围综述|叙述性综述",
    "resource": r"\b(?:a (?:curated |public |reference )?database|data repository|reference dataset|data resource)\b|数据库|数据资源",
    "model": r"\b(?:prediction model|predictive model|machine learning model|deep learning model|matching algorithm|novel algorithm)\b|预测模型|匹配算法|深度学习模型",
    "technology": r"\b(?:novel (?:method|assay|platform|technique)|engineering approach|functional (?:[\w-]+ ){0,3}platform)\b|新方法|新技术|工程化",
    "mechanism": r"\b(?:mechanisms?|mechanistic|mediates?|signaling pathway)\b|机制|信号通路|介导",
    "clinical": r"\b(?:clinical (?:study|trial|outcomes?|efficacy)|(?:prospective|retrospective) cohort|case report|in patients)\b|临床研究|临床试验|临床疗效",
}

CLINICAL_POPULATION = (
    r"\b(?:in|among) (?:adult |pediatric )?"
    r"(?:patients?(?![ -]derived)|human (?:subjects?|participants?)|humans|people|healthy volunteers?"
    r"|(?:(?:healthy|older|young) )?adults|children|women|men)\b"
    r"|在(?:成人|儿童)?患者中"
)
CONSENSUS_EVIDENCE_BASIS = (
    r"\b(?:based on|informed by|supported by|drawing on|underpinned by) (?:an? |the )?"
    r"(?:systematic review|meta[ -]?analysis)\b|(?:基于|依据)(?:系统综述|系统评价|荟萃分析)"
)
SYNTHESIS_PUBLICATION_TYPES = {"review", "systematic review", "scoping review", "meta-analysis"}
CONSENSUS_PUBLICATION_TYPES = {
    "guideline", "practice guideline", "consensus statement",
    "consensus development conference", "consensus development conference, nih",
}
MECHANISM_FINDING = (
    r"\b(?:mediates|reveals?|demonstrates?|knockout mice|gene knockdown)\b"
    r"|敲除后|敲低后|揭示.{0,12}机制"
)


def validate_tags(tags):
    values = set(tags)
    if values - TAGS.keys():
        raise ValueError("存在无效的文献标签。")
    return tuple(tag for tag in TAGS if tag in values)


def classification_snapshot(paper):
    return json.dumps((paper["classification_revision"], paper["literature_type"], paper["tags"]))


def normalize_publication_types(values):
    return tuple(sorted({value.strip().casefold() for value in values if value.strip()}))


def infer(title, identity, publication_types=()):
    """Classify explicit bibliographic evidence and leave ambiguous contributions for review."""
    if identity != "resolved":
        return "unclassified", ()
    title = re.sub(r"[‐‑–—]", "-", title or "")
    tags = {tag for tag, pattern in TAG_PATTERNS.items() if re.search(pattern, title, re.IGNORECASE)}
    publication_types = {value.casefold() for value in publication_types}
    if "meta-analysis" in publication_types:
        tags.add("meta_analysis")
    preclinical = tags.intersection(("animal", "in_vitro", "organoid"))
    clinical_study = bool(re.search(TYPE_PATTERNS["clinical"], title, re.IGNORECASE))
    if preclinical and not re.search(CLINICAL_POPULATION, title, re.IGNORECASE):
        tags.discard("clinical")
        clinical_study = False
    if "meta_analysis" in tags and not preclinical and re.search(
            r"\b(?:efficacy and safety|treatment outcomes?)\b|疗效和安全性", title, re.IGNORECASE):
        tags.add("clinical")
    labels = validate_tags(tags)
    basis = re.search(CONSENSUS_EVIDENCE_BASIS, title, re.IGNORECASE)
    if basis:
        contribution = title[:basis.start()]
        # A review may be evidence for the statement or the work being published.
        if (re.search(TYPE_PATTERNS["consensus"], contribution, re.IGNORECASE)
                and not re.search(f'{TYPE_PATTERNS["synthesis"]}|{TAG_PATTERNS["meta_analysis"]}',
                                  contribution, re.IGNORECASE)):
            return "consensus", labels
    if "meta_analysis" in tags:
        return "synthesis", labels
    for kind in ("synthesis", "standard", "consensus"):
        if re.search(TYPE_PATTERNS[kind], title, re.IGNORECASE):
            return kind, labels
    if publication_types & CONSENSUS_PUBLICATION_TYPES:
        return "consensus", labels
    if publication_types & SYNTHESIS_PUBLICATION_TYPES:
        return "synthesis", labels
    for kind in ("resource", "model", "technology"):
        if re.search(TYPE_PATTERNS[kind], title, re.IGNORECASE):
            return kind, labels
    mechanism = re.search(TYPE_PATTERNS["mechanism"], title, re.IGNORECASE)
    clinical = clinical_study or {"rct", "clinical"} <= tags
    if mechanism and (preclinical or not clinical) and (
            (preclinical and "rct" in tags) or re.search(MECHANISM_FINDING, title, re.IGNORECASE)):
        return "mechanism", labels
    if clinical:
        return "clinical", labels
    return "unclassified", labels
