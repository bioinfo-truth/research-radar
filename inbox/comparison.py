"""Directional questions over current, included works. No monitor or PDF access."""

from collections import OrderedDict
import re
from threading import Lock
import time

from .analysis import digest
from .analysis_evidence import freeze_input


def inputs(store, library):
    with store.connection() as db:
        document = freeze_input(db, store, library)
        # Only explicitly marked transcriptions in this topic's reading notes.
        # Keep the location and note ID. Never promote them to verified originals.
        notes = {}
        for row in db.execute(f"""
            SELECT n.work_id,n.id,n.body FROM {store._memberships} m
            JOIN reading_note n USING(topic_id,work_id)
            WHERE m.topic_id=? AND m.decision='included' AND NOT m.reading_conflict
              AND (n.body LIKE '摘要摘录｜%' OR n.body LIKE '全文摘录｜%')
            ORDER BY n.id""", (store.topic_id,)):
            parts = row["body"].split("｜", 2)
            if len(parts) == 3 and all(part.strip() for part in parts):
                level, location, text = parts
                notes.setdefault(row["work_id"], []).append(
                    dict(level=level, location=location, note_id=row["id"], text=text))
    return document, notes


DIRECTIONS = {
    "提高": ("提高", "增加", "increases", "increased", "raises", "raised"),
    "降低": ("降低", "减少", "decreases", "decreased", "reduces", "reduced"),
    "不提高": ("不提高", "未提高", "does not increase", "did not increase"),
    "不变": ("不改变", "未改变", "does not change", "did not change"),
}


def normalized(text):
    return " ".join(text.casefold().split())


def question(subject, outcome):
    terms = [normalized(term) for term in (subject, outcome)]
    if any(not re.fullmatch(r"[\w][\w +.()-]{0,79}", term) for term in terms):
        raise ValueError
    return tuple(terms)


def patterns(terms):
    subject, outcome = terms
    return {(f"{subject} {verb} {outcome}" if verb.isascii() else subject + verb + outcome): label
            for label, verbs in DIRECTIONS.items() for verb in verbs}


def inspect_work(work, notes, claims, terms):
    if work["reading_conflict"] or work["reader_merge_review"]:
        return None
    title = work["title"] or ""
    sources = [dict(level="题名原文", text=title, location="题名"), *notes]
    excerpts = []
    for source in sources:
        for match in re.finditer(r"[^。！？!?\n]+(?:[。！？!?]|$|(?=\n))", source["text"]):
            quote = match.group()
            for sentence in re.finditer(r".+?(?:\.(?=\s|$)|$)", quote):
                raw = sentence.group()
                phrase = normalized(raw).rstrip(".。")
                if not all(term in phrase for term in terms):
                    continue
                start = match.start() + sentence.start()
                excerpts.append(dict(source, start=start, end=start + len(raw), quote=raw,
                                     direction=claims.get(phrase)))
    if not excerpts:
        return None
    date = work["date"] or ""
    year = re.search(r"(?<!\d)([12]\d{3})(?!\d)", date)
    return dict(work_id=work["work_id"], title=title, date=date, date_basis=work["date_basis"],
                year=int(year[1]) if year else None, excerpts=excerpts)


def conclude(rows):
    timeline = sorted((row for row in rows if row),
                      key=lambda row: (row["year"] or 10000, row["work_id"]))
    groups = {}
    for row in timeline:
        for excerpt in row["excerpts"]:
            direction = excerpt["direction"]
            if direction:
                groups.setdefault(direction, set()).add(row["work_id"])
    ids = set().union(*groups.values())
    # The question is binary. A decrease and no change both oppose an increase,
    # but disagree on the actual direction.
    definite = set(groups) - {"不提高"}
    if len(ids) < 2:
        verdict = "证据不足"
        gap = "需至少两篇不同文献明确报告同一因素和指标的方向。"
    elif len(definite) > 1 or ("提高" in groups and len(groups) > 1):
        verdict = "分歧"
        gap = "需核对各文献的研究对象、测量时间和指标定义是否可比。"
    else:
        verdict = "一致"
        gap = "需核对研究设计与原始数据，不能据此断言因果。"
    answer = ("有提高和未提高的不同表述。" if "提高" in groups and len(groups) > 1
              else "明确表述指向提高。" if "提高" in groups else "明确表述均不支持提高。")
    if len(ids) < 2:
        answer = "无法作跨文献判断。"
    return dict(verdict=verdict, answer=answer, gap=gap, timeline=timeline,
                references={label: sorted(works) for label, works in groups.items()})


class Comparisons:
    """Bounded per-server progress. Revalidate the input before every replay."""

    def __init__(self):
        self.pending = OrderedDict()
        self.lock = Lock()

    def run(self, store, library, terms, expected=None, timeout=1.0):
        document, notes = inputs(store, library)
        key = digest(["comparison-v1", store.read_only, document, notes, terms])
        if expected is not None and expected != key:
            raise LookupError
        with self.lock:
            rows = list(self.pending.get(key, ()))
        claims = patterns(terms)
        deadline = time.monotonic() + timeout
        works = document["works"]
        for work in works[len(rows):]:
            rows.append(inspect_work(work, notes.get(work["work_id"], ()), claims, terms))
            if time.monotonic() >= deadline and len(rows) < len(works):
                with self.lock:
                    if len(rows) > len(self.pending.get(key, ())):
                        self.pending[key] = rows
                    if len(self.pending) > 16:
                        self.pending.popitem(last=False)
                return key, None, None
        result = dict(conclude(rows), topic_id=store.topic_id, terms=terms, result_id=key)
        with self.lock:
            self.pending.pop(key, None)
        if inputs(store, library) != (document, notes):
            raise LookupError
        return key, document, result
