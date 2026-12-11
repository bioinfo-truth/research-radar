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

REVIEW_EN = r"(?:systematic|scoping|umbrella|narrative|literature) review"
REVIEW_ZH = r"(?:系统评价|系统综述|范围综述|叙述性综述)"
META_ANALYSIS_EN = r"meta[ -]?analy(?:sis|ses)"
META_ANALYSIS_ZH = r"(?:荟萃分析|Meta分析)"
RANDOMIZED_TRIAL = r"\brandomi[sz]ed(?:[ -]controlled)? (?:veterinary )?(?:clinical )?trials?\b|随机对照试验"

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
    "rct": RANDOMIZED_TRIAL,
    "meta_analysis": rf"\b{META_ANALYSIS_EN}\b|{META_ANALYSIS_ZH}",
}

TYPE_PATTERNS = {
    "standard": r"\b(?:international standard|technical standard|standard specification|ISO[/ -]\d+)\b|国际标准|国家标准|团体标准|技术标准",
    "synthesis": rf"\b(?:{REVIEW_EN}|a review)\b|^review of\b|{REVIEW_ZH}",
    "resource": r"\b(?:a (?:curated |public |reference )?database|data repository|reference dataset|data resource)\b|数据库|数据资源",
    "model": r"\b(?:prediction model|predictive model|machine learning model|deep learning model|matching algorithm|novel algorithm)\b|预测模型|匹配算法|深度学习模型",
    "technology": r"\b(?:novel (?:method|assay|platform|technique)|engineering approach|functional (?:[\w-]+ ){0,3}platform)\b|新方法|新技术|工程化",
    "mechanism": r"\b(?:mechanisms?|mechanistic|mediates?|signaling pathway)\b|机制|信号通路|介导",
    "clinical": r"\b(?:clinical (?:study|trial|outcomes?|efficacy)|(?:prospective|retrospective) cohort|case report|in patients)\b|临床研究|临床试验|临床疗效",
}

HUMAN_PARTICIPANTS = (
    r"(?:\d+ )?(?:(?:healthy|older|young|adult|pediatric) )*"
    r"(?:patients?(?![ -]derived)|human (?:subjects?|participants?)|humans|people|volunteers?"
    r"|adults|children|adolescents|women|men)\b"
)
HUMAN_POPULATION_ZH = r"在(?:(?:成人|儿童|老年)?患者|成人|儿童|老年人|健康志愿者)中"
CLINICAL_POPULATION = rf"\b(?:in|among) {HUMAN_PARTICIPANTS}|{HUMAN_POPULATION_ZH}"
PRECLINICAL_POPULATION = (
    r"\b(?:in|among|on|and|or|involving) (?:\d+ )?"
    r"(?:(?:client-owned|companion|domestic|healthy|adult) )*"
    r"(?:mice|rats?|animals?|animal models?|mouse models?|zebrafish|dogs?|cats?|horses?|cattle|pigs?|sheep|goats?"
    r"|rabbits?|(?:patient-derived )?organoids?)\b(?!['’]|[ -]+(?:owners?|handlers?|bites?)\b)"
    r"|\bin[ -]vitro\b|在(?:小鼠|大鼠|犬|猫|马|类器官)中"
)
HUMAN_TRIAL_POPULATION = re.compile(
    rf"{CLINICAL_POPULATION}|\b(?:and|or|involving|enroll(?:s|ed|ing)|recruit(?:s|ed|ing)) {HUMAN_PARTICIPANTS}",
    re.IGNORECASE,
)
TRIAL_CONTEXT = re.compile(
    r"[,;:()]|\b(?:using|with|based on|following|after|from|previously)\b"
    r"|\b(?:doses?|protocols?|regimens?) (?:tested|evaluated|studied)\b"
    r"|[，；：（）]|使用|采用|依据|基于|参考|既往|先前|此前", re.IGNORECASE,
)
TITLE_PARENTHETICAL = r"(?:\([^()（）]*\)|（[^()（）]*）)"
CONSENSUS_ANALYSIS_ZH = r"(?:解读|评述|评析|评价|评估|比较|对比)"
CONSENSUS_ANALYSIS_HEADING = re.compile(rf"^{CONSENSUS_ANALYSIS_ZH}\s*[:：]")
CONSENSUS_TITLE = re.compile(
    r"(?:^|[:：]|-\s+)\s*(?:an? |the )?"
    r"(?:(?:international|national|joint|updated|evidence-based|chinese|european|american|who|aha|acc|esc) )*"
    r"(?:(?:expert )?consensus (?:statement|recommendations?|report)|expert consensus|"
    r"(?:clinical (?:practice )?|practice )guidelines?)"
    r"(?=\s*(?:$|[,:;(.（])|\s+(?:on|for|about|from|by|of|to)\b)"
    rf"|(?:^|[:：])(?!\s*{CONSENSUS_ANALYSIS_ZH})"
    rf"(?:[^，。；：,;:()（）]|{TITLE_PARENTHETICAL})*?"
    r"(?:专家共识|临床(?:实践)?指南|共识声明)"
    rf"(?=\s*(?:{TITLE_PARENTHETICAL}\s*)*(?:$|[:：，。；]))",
    re.IGNORECASE,
)
EVIDENCE_METHOD_EN = rf"(?:{REVIEW_EN}s?|{META_ANALYSIS_EN})\b"
EVIDENCE_METHOD_ZH = rf"(?:{REVIEW_ZH}|{META_ANALYSIS_ZH})"
EVIDENCE_LIST_EN = rf"{EVIDENCE_METHOD_EN}(?: (?:and|with) (?:an? |the )?{EVIDENCE_METHOD_EN})*"
EVIDENCE_LIST_ZH = rf"{EVIDENCE_METHOD_ZH}(?:\s*(?:和|及|与|、)\s*{EVIDENCE_METHOD_ZH})*"
REVIEW_BASIS = re.compile(
    r"\b(?:based on|informed by|supported by|drawing on|underpinned by) "
    rf"(?:evidence from )?(?:an? |the )?{EVIDENCE_LIST_EN}"
    r"(?: (?:of|on) [^,:;()]+)?"
    rf"|\b{EVIDENCE_LIST_EN}[ -]based\b"
    rf"|(?:基于|依据|根据|参考|以|证据来自)\s*{EVIDENCE_LIST_ZH}\s*(?:为依据|为基础|的)?"
    rf"|{EVIDENCE_LIST_ZH}\s*(?:基础上的|支持下的)",
    re.IGNORECASE,
)
VETERINARY_PUBLICATION_TYPES = {"clinical trial, veterinary", "veterinary clinical trial"}
SPECIFIC_SYNTHESIS_TYPES = {"systematic review", "scoping review", "meta-analysis"}
CONSENSUS_PUBLICATION_TYPES = {
    "guideline", "practice guideline", "consensus statement",
    "consensus development conference", "consensus development conference, nih",
}
PRECLINICAL_TAGS = ("animal", "in_vitro", "organoid")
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


def trial_population(title, trials):
    """Read populations attached to the trial or its enrollment clause."""
    scopes = [] if trials else [TRIAL_CONTEXT.split(title, maxsplit=1)[0]]
    for trial in trials:
        scope = TRIAL_CONTEXT.split(title[trial.end():], maxsplit=1)[0]
        prefix = title[:trial.start()]
        if trial.group() == "随机对照试验":
            relative_population = re.search(r"在[^，。；：]{1,16}中(?:的|进行的|开展的)?\s*$", prefix)
            if relative_population:
                scope = relative_population[0] + " " + scope
        elif re.search(r"[:\-]\s*(?:an? |the )?$", prefix, re.IGNORECASE):
            # A trial subtitle can inherit participants from the main clause.
            # Keep an adjacent "with" modifier outside that population span.
            main = re.sub(r"[:\-]\s*(?:an? |the )?$", "", prefix, flags=re.IGNORECASE)
            context = TRIAL_CONTEXT.search(main)
            participants = main[:context.start()].rstrip() if context else main
            population_modifier = context and context[0].casefold() == "with" and any(
                population.end() == len(participants) for population in HUMAN_TRIAL_POPULATION.finditer(participants)
            )
            if (not context or population_modifier) and not any(
                    re.search(TAG_PATTERNS[tag], main, re.IGNORECASE) for tag in PRECLINICAL_TAGS):
                scope = participants + " " + scope
        scopes.append(scope)
    human = any(HUMAN_TRIAL_POPULATION.search(scope) for scope in scopes)
    preclinical = any(re.search(PRECLINICAL_POPULATION, scope, re.IGNORECASE) for scope in scopes)
    return human and not preclinical, preclinical


def infer(title, identity, publication_types=()):
    """Classify explicit bibliographic evidence and leave ambiguous contributions for review."""
    if identity != "resolved":
        return "unclassified", ()
    title = re.sub(r"[‐‑–—]", "-", title or "")
    tags = {tag for tag, pattern in TAG_PATTERNS.items() if re.search(pattern, title, re.IGNORECASE)}
    publication_types = set(normalize_publication_types(publication_types))
    if "meta-analysis" in publication_types:
        tags.add("meta_analysis")
    if "randomized controlled trial" in publication_types:
        tags.add("rct")
    veterinary = bool(publication_types & VETERINARY_PUBLICATION_TYPES)
    if veterinary:
        tags.add("animal")
    preclinical = tags.intersection(PRECLINICAL_TAGS)
    human_population = bool(re.search(CLINICAL_POPULATION, title, re.IGNORECASE))
    clinical_study = bool(re.search(TYPE_PATTERNS["clinical"], title, re.IGNORECASE))
    trials = list(re.finditer(RANDOMIZED_TRIAL, title, re.IGNORECASE))
    scoped_preclinical = False
    if "rct" in tags:
        human_population, scoped_preclinical = trial_population(title, trials)
        clinical_study = human_population or any("clinical trial" in trial[0].casefold() for trial in trials)
        if not clinical_study:
            tags.discard("clinical")
    if veterinary or scoped_preclinical or (preclinical and not human_population):
        tags.discard("clinical")
        clinical_study = False
    elif human_population:
        tags.add("clinical")
    elif "meta_analysis" in tags and re.search(
            r"\b(?:efficacy and safety|treatment outcomes?)\b|疗效和安全性", title, re.IGNORECASE):
        tags.add("clinical")
    labels = validate_tags(tags)
    # Match the publication's contribution outside clauses that cite a review
    # as its evidence. A review of guidelines still has its own review cue.
    contribution, review_basis = REVIEW_BASIS.subn(" ", title)
    contribution = " ".join(contribution.split()).lstrip(",，:：- ")
    if re.search(TAG_PATTERNS["meta_analysis"], contribution, re.IGNORECASE):
        return "synthesis", labels
    for kind in ("synthesis", "standard"):
        if re.search(TYPE_PATTERNS[kind], contribution, re.IGNORECASE):
            return kind, labels
    # A leading analysis heading makes the named consensus its subject.
    consensus_title = not CONSENSUS_ANALYSIS_HEADING.match(contribution) and CONSENSUS_TITLE.search(contribution)
    consensus_type = publication_types & CONSENSUS_PUBLICATION_TYPES
    synthesis_type = publication_types & SPECIFIC_SYNTHESIS_TYPES
    if consensus_title and (review_basis or consensus_type or not synthesis_type):
        return "consensus", labels
    if synthesis_type:
        return "synthesis", labels
    if consensus_type:
        return "consensus", labels
    if "review" in publication_types:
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
