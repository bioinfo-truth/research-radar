"""Explainable title-based screening for the inbox's saved PubMed concepts."""

import json
import re
import unicodedata

VERSION = "title-concepts-1"
TIERS = {"priority": "优先阅读", "background": "背景", "review": "待核"}
CATEGORIES = {
    "primary": "原始研究", "review": "综述或汇总", "guideline": "指南或共识",
    "preclinical": "临床前研究", "protocol": "方案或通讯", "unknown": "类别待核",
}
RELEVANCE = {"direct": "直接相关", "partial": "部分相关", "unknown": "相关度不确定", "outside": "范围外"}
SIGNALS = (
    ("protocol", r"\b(?:study protocol|trial protocol|protocol for|editorial|letter to the editor|correction|retraction)\b"),
    ("guideline", r"\b(?:guidelines?|consensus|practice update|position statement)\b"),
    ("review", r"\b(?:reviews?|meta[- ]analys\w*|bibliometric|pooled analysis|evidence synthesis)\b"),
    ("preclinical", r"\b(?:mouse|mice|murine|rats?|porcine|zebrafish|in vitro|animal model|experimental colitis|dss[- ])\b"),
    ("primary", r"\b(?:randomi[sz]\w*|clinical trial|controlled trial|pilot study|cohort|case reports?|"
                r"case series|cross.sectional|prospective|retrospective|field survey|field validation)\b"
                r"|\b(?:in|among) (?:adult |pediatric )?patients\b"),
)
HUMAN = re.compile(r"\b(?:patients?|participants?|humans?|clinical trial|placebo|double.blind|open.label)\b")
HUMAN_TOPIC = re.compile(r"人群|患者|临床|\b(?:human|patients?|clinical)\b", re.I)
TERM = re.compile(
    r"""\s*(?:(?P<op>\bAND\b|\bOR\b|\bNOT\b|[()])|"""
    r"""(?P<term>"[^"]+"|[\w*'-]+(?:[ ,]+(?!AND\b|OR\b|NOT\b)[\w*'-]+)*)"""
    r"""(?:\[(?P<field>[^\]]+)\])?)""", re.I,
)
FIELDS = {"", "tiab", "title/abstract", "ti", "title", "tw", "text word",
          "mh", "mesh", "mesh terms", "mesh:noexp"}


def _normalize(value):
    value = unicodedata.normalize("NFKC", value).casefold().replace("’", "'")
    return re.sub(r"(?<=\w)'s\b", "", value)


def _concepts(query):
    """Read a positive AND of OR concepts. Unsupported queries require review."""
    tokens = []
    offset = 0
    query = query.strip()
    while offset < len(query):
        token = TERM.match(query, offset)
        if not token or (token["field"] or "").lower() not in FIELDS:
            return []
        tokens.append((token["op"] or "").upper() or token["term"].strip('"'))
        offset = token.end()

    # Parenthesized groups may contain OR alternatives. Parentheses surrounding
    # the entire expression carry no extra meaning.
    def parse(start, nested=False):
        groups, terms = [], []
        expect_term = True
        operator = None
        while start < len(tokens):
            token = tokens[start]
            start += 1
            if token == ")" and nested and not expect_term:
                return groups + terms, start
            if expect_term:
                if token == "(":
                    sub, start = parse(start, True)
                    if len(sub) != 1 and (terms or (start < len(tokens) and tokens[start] == "OR")):
                        raise ValueError
                    terms = [terms[0] + sub[0]] if terms else sub
                elif token in ("AND", "OR", "NOT", ")"):
                    raise ValueError
                elif terms:
                    terms[0].append(token)
                else:
                    terms = [[token]]
                expect_term = False
            elif token in ("AND", "OR"):
                if operator and operator != token:
                    raise ValueError
                operator = token
                if token == "AND":
                    groups.extend(terms)
                    terms = []
                elif len(terms) != 1 or (start < len(tokens) and tokens[start] == "NOT"):
                    raise ValueError
                expect_term = True
            else:
                raise ValueError
        if nested or expect_term:
            raise ValueError
        return groups + terms, start

    try:
        return parse(0)[0]
    except ValueError:
        return []


def _match(term, text):
    term = _normalize(term)
    if not re.fullmatch(r"[\w'-]+\*?(?:[ ,-]+[\w'-]+\*?)*", term):
        return None
    parts = re.split(r"[ ,-]+", term)
    pattern = r"[\s‐‑–—-]+".join(
        re.escape(part.rstrip("*")) + (r"\w*" if part.endswith("*") else "") for part in parts)
    match = re.search(rf"(?<!\w){pattern}(?!\w)", text)
    return match[0] if match else None


def screen(topic, title, identity):
    """Return tier, relevance, category, reason, and the evidence behind them."""
    normalized = _normalize(title)
    concepts = _concepts(topic["query"])
    matches = [next((match for term in group if (match := _match(term, normalized))), None)
               for group in concepts]
    mentions = "、".join(f"「{match}」" for match in matches if match)
    found = [bool(match) for match in matches]
    relevance = "direct" if found and all(found) else "partial" if any(found) else "unknown"
    category, signal = "unknown", ""
    for kind, pattern in SIGNALS:
        if match := re.search(pattern, normalized):
            category, signal = kind, match[0]
            break
    human = HUMAN.search(normalized)
    requires_human = bool(HUMAN_TOPIC.search(topic["scope"] + " " + topic["criteria"]))
    basis = {"source": "title", "concepts": concepts, "matches": matches,
             "category_cue": signal, "population_cue": human[0] if human else "",
             "human_scope": requires_human, "abstract_available": False}
    context = f"题名提到{mentions}" if mentions else "题名尚无可确认的课题词"
    if identity == "review":
        tier, reason = "review", "书目标识有冲突，需先核对是否为同一篇文献。"
    elif not title:
        tier, reason = "review", "书目缺少题名和摘要，需补证据判断与课题的关系。"
    elif not concepts:
        tier, reason = "review", "当前检索式无法转换为题名概念组，需人工核对课题相关性。"
    elif mentions and category in ("review", "guideline"):
        tier, reason = "background", f"{context}及「{signal}」，可作背景阅读。"
    elif relevance == "direct" and category == "primary" and (human or not requires_human):
        tier, reason = "priority", f"{context}及「{signal}」，符合课题概念和原始研究线索。"
    elif category == "preclinical" and requires_human:
        tier, reason = "review", f"{context}，但「{signal}」提示临床前研究，需核对是否符合人群范围。"
    elif relevance != "direct":
        tier, reason = "review", f"{context}，题名未覆盖全部课题概念，需查摘要确认。"
    elif requires_human and not human:
        tier, reason = "review", f"{context}，研究人群不明，需查摘要。"
    else:
        tier, reason = "review", f"{context}，需查摘要确认研究类型和纳排条件。"
    return tier, relevance, category, reason, basis


def rule_triage(topic, title, identity):
    """Return the deterministic backfill result and its persisted error, if any."""
    try:
        return screen(topic, title, identity), ""
    except (ValueError, TypeError, re.error):
        error = "题名规则处理失败，可单独重试初筛。"
        return ("review", "unknown", "unknown", error, {"source": "title"}), error


def triage_payload(result, error):
    """Return the persisted business fields of a recommendation."""
    tier, relevance, category, reason, basis = result
    return tier, relevance, category, reason, json.dumps(basis, ensure_ascii=False), error
