"""Publisher snapshot checks; independent of subscription day windows and profiles."""

import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, date
from functools import partial
from hashlib import sha256
from html.parser import HTMLParser
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from research.m0.collection.verify import NoRedirects

from .standards_web import (
    BSI_NUMBER, BSI_OFFICIAL, BSI_STATUS, CHECKED, DETAIL_PATH, GUT_TESTING_DETAIL_PATH,
    GUT_TESTING_NUMBER, GUT_TESTING_OFFICIAL, GUT_TESTING_STATUS, NAME, NUMBER, OFFICIAL,
    PROBIOTICS_DETAIL_PATH, PUBLISHED_AND_EFFECTIVE, PUBLISHERS, STATUS,
)

SOURCE_ID = "gb-t-41910-2022"
BSI_SOURCE_ID = "bs-iso-19344-2015"
GUT_TESTING_SOURCE_ID = "pd-cen-ts-17626-2021"
FORMAL = dict(number=NUMBER, name=NAME, status=STATUS, published=PUBLISHED_AND_EFFECTIVE,
              effective=PUBLISHED_AND_EFFECTIVE, publisher=PUBLISHERS)
FIELDS = {"number": "标准号", "name": "中文标准名称", "status": "标准状态",
          "published": "发布日期", "effective": "实施日期", "publisher": "发布单位"}
MAX_BYTES = 2 * 1024 * 1024


class MissingFields(ValueError):
    """The page does not establish a complete, unambiguous directory record."""


def normalized(value):
    return " ".join(unicodedata.normalize("NFKC", value).split())


class DirectoryParser(HTMLParser):
    """Extract the publisher's labelled heading, table cells and title/content pairs."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.active = []
        self.cells = []
        self.ignored = None

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.ignored = tag
        if self.ignored:
            return
        role = self.role(tag, dict(attrs))
        for entry in self.active:
            if entry[0] == tag:
                entry[3] += 1
        if role:
            self.active.append([tag, role, [], 1])

    def role(self, tag, attrs):
        if tag == "div":
            classes = (attrs.get("class") or "").split()
            return next((name for name in ("title", "content") if name in classes), None)
        return tag if tag in ("h1", "td") else None

    def handle_data(self, data):
        if not self.ignored:
            for _, _, parts, _ in self.active:
                parts.append(data)

    def handle_endtag(self, tag):
        if self.ignored:
            if tag == self.ignored:
                self.ignored = None
            return
        for entry in self.active[:]:
            if entry[0] == tag:
                entry[3] -= 1
                if entry[3] == 0:
                    self.active.remove(entry)
                    self.cells.append((entry[1], normalized("".join(entry[2]))))


def parse_directory(raw):
    parser = DirectoryParser()
    parser.feed(raw.decode("utf-8-sig"))
    parser.close()
    values = {key: set() for key in FIELDS}
    for index, (role, value) in enumerate(parser.cells):
        for key, label in FIELDS.items():
            # The heading is nested in a table cell that also contains
            # presentation controls. Only the heading identifies the number.
            expected_role = "h1" if key == "number" else "td"
            if role == expected_role and value.startswith(label + ":"):
                values[key].add(value[len(label) + 1:].strip())
            elif role == "title" and value == label and index + 1 < len(parser.cells):
                next_role, next_value = parser.cells[index + 1]
                if next_role == "content":
                    values[key].add(next_value)
    invalid = [FIELDS[key] for key, entries in values.items() if len(entries) != 1 or not next(iter(entries), "")
               or len(next(iter(entries), "")) > 400]
    if invalid:
        raise MissingFields("缺少或无法唯一确定字段：" + "、".join(invalid))
    record = {key: entries.pop() for key, entries in values.items()}
    record["number"] = re.sub(r"\s+", "", record["number"]).upper()
    if not re.fullmatch(r"GB/T41910-[0-9]{4}", record["number"]):
        raise MissingFields("标准号不属于已登记的目录记录。")
    record["number"] = record["number"].replace("GB/T", "GB/T ")
    for key in ("published", "effective"):
        try:
            if str(date.fromisoformat(record[key])) != record[key]:
                raise ValueError()
        except ValueError:
            raise MissingFields("无效日期：" + FIELDS[key]) from None
    return record


class BSIDirectoryParser(DirectoryParser):
    """Read headings from the product header that encloses the designator."""

    def __init__(self):
        super().__init__()
        self.div_depth = 0
        self.header_depth = None
        self.designators = 0

    def role(self, tag, attrs):
        if tag == "div":
            self.div_depth += 1
        if tag == "h1" and attrs.get("data-testid") == "standard-designator":
            self.designators += 1
            self.header_depth = self.div_depth or None
        if self.header_depth is not None and tag in ("h1", "h2", "h3"):
            return tag
        return None

    def handle_endtag(self, tag):
        if tag == "div" and not self.ignored:
            if self.header_depth == self.div_depth:
                self.header_depth = None
            self.div_depth -= 1
        super().handle_endtag(tag)


BSI_FIELDS = {"number": "英国版编号", "name": "目录题名", "status": "英国版状态"}
BSI_FORMAL = dict(
    number=BSI_NUMBER,
    name="Milk and milk products. Starter cultures, probiotics and fermented products. "
         "Quantification of lactic acid bacteria by flow cytometry",
    status=BSI_STATUS,
)
GUT_TESTING_FORMAL = dict(
    number=GUT_TESTING_NUMBER,
    name="Molecular in vitro diagnostic examinations. Specifications for pre-examination processes for human "
         "specimen. Isolated microbiome DNA",
    status=GUT_TESTING_STATUS,
)
BSI_STATUSES = {label.casefold(): label for label in ("Current", "Current, Under Review", "Withdrawn")}


def parse_bsi_directory(raw, *, expected_number=BSI_NUMBER):
    """Require the exact UK designator from the selected source."""
    parser = BSIDirectoryParser()
    parser.feed(raw.decode("utf-8-sig"))
    parser.close()
    if (parser.designators != 1 or parser.header_depth is not None
            or [value for tag, value in parser.cells if tag == "h1"] != [expected_number]):
        raise MissingFields("缺少或无法唯一确定已登记的英国版编号。")
    names = [value for tag, value in parser.cells if tag == "h2"]
    if len(names) != 1 or not 0 < len(names[0]) <= 400:
        raise MissingFields("缺少或无法唯一确定 BSI 目录题名。")
    headings = [value.casefold() for tag, value in parser.cells if tag == "h3"]
    statuses = [heading for heading in headings if heading in BSI_STATUSES]
    if len(statuses) != 1 or headings[0] != statuses[0]:
        raise MissingFields("缺少或无法唯一确定 BSI 英国版状态。")
    return dict(number=expected_number, name=names[0], status=BSI_STATUSES[statuses[0]])


@dataclass(frozen=True)
class DirectorySource:
    url: str
    detail_path: str
    formal: dict[str, str]
    fields: dict[str, str]
    formal_checked: str
    parse: Callable[[bytes], dict[str, str]]


SOURCES = {
    SOURCE_ID: DirectorySource(OFFICIAL, DETAIL_PATH, FORMAL, FIELDS, CHECKED, parse_directory),
    BSI_SOURCE_ID: DirectorySource(
        BSI_OFFICIAL, PROBIOTICS_DETAIL_PATH, BSI_FORMAL, BSI_FIELDS, CHECKED,
        partial(parse_bsi_directory, expected_number=BSI_FORMAL["number"]),
    ),
    GUT_TESTING_SOURCE_ID: DirectorySource(
        GUT_TESTING_OFFICIAL, GUT_TESTING_DETAIL_PATH, GUT_TESTING_FORMAL, BSI_FIELDS, CHECKED,
        partial(parse_bsi_directory, expected_number=GUT_TESTING_FORMAL["number"]),
    ),
}


def source_id_for_detail(path):
    return next((source_id for source_id, source in SOURCES.items() if source.detail_path == path), None)


def fetch_directory(url=OFFICIAL):
    request = Request(url, headers={"User-Agent": "ResearchRadar/1.0 (public standard directory check)"})
    with build_opener(NoRedirects()).open(request, timeout=20) as response:
        if response.geturl() != url or response.status != 200:
            raise OSError("Unexpected publisher response URL or status.")
        raw = response.read(MAX_BYTES + 1)
        length = response.headers.get("Content-Length") if not response.headers.get("Transfer-Encoding") else None
    if len(raw) > MAX_BYTES or (length is not None and len(raw) != int(length)):
        raise OSError("Publisher response exceeded the limit or was incomplete.")
    return raw


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def now():
    return datetime.now(UTC).isoformat(timespec="microseconds")


def receipt(row):
    if row is None:
        return None
    return dict(row, observed=json.loads(row["observed"]) if row["observed"] else None)


def review_status(db, source_id=SOURCE_ID):
    """One consistent read snapshot, usable by both owner and reader routes."""
    source = SOURCES[source_id]

    def latest(predicate="1"):
        return receipt(db.execute(f"""SELECT * FROM standard_check
            WHERE source_id=? AND {predicate} ORDER BY id DESC LIMIT 1""", (source_id,)).fetchone())

    changes = [dict(row, previous=json.loads(row["previous"]), observed=json.loads(row["observed"]))
               for row in db.execute("""SELECT c.*, r.finished_at AS first_observed_at,
                                               r.raw_sha256 AS first_sha256, r.source_url AS source_url
                                        FROM standard_change c JOIN standard_check r
                                          ON r.id=c.first_check_id AND r.source_id=c.source_id
                                        WHERE c.source_id=? ORDER BY c.id DESC""", (source_id,))]
    return dict(source_id=source_id, source_url=source.url, detail_path=source.detail_path,
                formal=dict(source.formal), formal_checked=source.formal_checked, latest_attempt=latest(),
                last_success=latest("state IN ('baseline','unchanged','changed')"),
                last_match=latest("state IN ('baseline','unchanged')"), changes=changes)


def check(store, source_id, *, replay_fetch=None):
    """Run a repeatable snapshot check, storing only public metadata and evidence.

    The replay adapter is for isolated tests, not exposed to live CLI/workflows.
    A database with replay receipts cannot be used for live checks or vice versa.
    """
    if source_id not in SOURCES or store.read_only:
        raise ValueError("Expected a registered standard source and owner database.")
    source = SOURCES[source_id]
    mode = "replay" if replay_fetch is not None else "live"
    with store.connection(write=True) as db:
        previous = db.execute("SELECT mode FROM standard_check ORDER BY id LIMIT 1").fetchone()
        if previous and previous["mode"] != mode:
            raise ValueError("Live checks and replay require separate databases.")
        db.execute("""UPDATE standard_check SET state='superseded', finished_at=?, error='被后续检查取代'
                      WHERE source_id=? AND state='running'""", (now(), source_id))
        run_id = db.execute("""INSERT INTO standard_check(source_id,source_url,mode,state,started_at)
                    VALUES (?,?,?,'running',?)""", (source_id, source.url, mode, now())).lastrowid
    raw_sha = observed = error = None
    try:
        raw = replay_fetch() if replay_fetch is not None else fetch_directory(source.url)
        if len(raw) > MAX_BYTES:
            raise OSError("Publisher response exceeded the limit.")
        raw_sha = sha256(raw).hexdigest()
        observed = source.parse(raw)
        state = "changed" if observed != source.formal else "unchanged"
    except (MissingFields, UnicodeError) as exc:
        state = "missing_fields"
        error = str(exc)[:400] if isinstance(exc, MissingFields) else "目录文本编码无效"
    except (OSError, HTTPException, ValueError) as exc:
        state = "read_failed"
        # Do not publish proxy URLs, credentials, paths or arbitrary exception text.
        if isinstance(exc, HTTPError):
            error = f"HTTP {exc.code}"
        elif isinstance(exc, URLError):
            reason = exc.reason
            error = f"URLError: {type(reason).__name__}"
            if getattr(reason, "errno", None) is not None:
                error += f" (errno={reason.errno})"
        else:
            error = type(exc).__name__
            if getattr(exc, "errno", None) is not None:
                error += f" (errno={exc.errno})"
    with store.connection(write=True) as db:
        row = db.execute("SELECT state FROM standard_check WHERE id=?", (run_id,)).fetchone()
        if row["state"] == "running":
            if state == "unchanged" and not db.execute("""SELECT 1 FROM standard_check
                     WHERE source_id=? AND state IN ('baseline','unchanged','changed')""", (source_id,)).fetchone():
                state = "baseline"
            change_id = None
            if state == "changed":
                previous_json, observed_json = encoded(source.formal), encoded(observed)
                db.execute("""INSERT INTO standard_change(source_id,previous,observed,first_check_id)
                              VALUES (?,?,?,?) ON CONFLICT(source_id,previous,observed) DO NOTHING""",
                           (source_id, previous_json, observed_json, run_id))
                change_id = db.execute("""SELECT id FROM standard_change WHERE source_id=?
                                      AND previous=? AND observed=?""",
                                       (source_id, previous_json, observed_json)).fetchone()[0]
            db.execute("""UPDATE standard_check SET state=?,finished_at=?,raw_sha256=?,observed=?,error=?,change_id=?
                          WHERE id=?""", (state, now(), raw_sha, encoded(observed) if observed else None,
                                          error, change_id, run_id))
        result = receipt(db.execute("SELECT * FROM standard_check WHERE id=?", (run_id,)).fetchone())
        status = review_status(db, source_id)
        return dict(result, last_success=status["last_success"], last_match=status["last_match"])
