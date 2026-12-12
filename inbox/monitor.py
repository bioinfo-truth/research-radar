"""Subscription admission, publication, profile evaluation, and reader actions."""

import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from http.client import HTTPException
from types import SimpleNamespace
from urllib.error import HTTPError

from .monitor_schema import identifier_disagreement, link_work_observations, profile_reason
from .monitor_sources import ISSN, SOURCE_ID, journal_window, text_field, utc_day, wechat_window
from .read_scope import NEXT_PUBLICATION_ORDER
from .store import topic_ids, normalize_doi
from .standards_review import SOURCES as STANDARD_SOURCES, check as check_standard, review_status

KINDS = ("journal", "wechat")
DAY = timedelta(days=1)
REVIEW_ACTIONS = ("retain", "remove", "restore")
INTERESTS = ("core", "exploratory")
ASSESSMENT_PAGE_SIZE = 100

FMT = re.compile(r"\b(?:(?:multi[-– ]donor )?fa?ecal microbiota transplant(?:ation|s)?|fmt)\b|粪菌移植|菌群移植", re.I)
NAMED_IBD = re.compile(
    r"\b(?:inflammatory bowel diseases?|ibd|ulcerative colitis|crohn(?:['’]s)?)\b|炎症性肠病|溃疡性结肠炎|克罗恩", re.I)
IBD = re.compile(rf"{NAMED_IBD.pattern}|\b(?:experimental )?colitis\b|结肠炎", re.I)
ICI_COLITIS = re.compile(
    r"\b(?:immune[- ]checkpoint[- ]inhibitors?(?: \(ici\))?|ici)[\s–-]+(?:associated|induced|mediated)[\s–-]+colitis\b|"
    r"免疫检查点抑制剂(?:相关|所致|诱发)(?:性)?结肠炎", re.I)
PAIRING = re.compile(
    r"\b(?:(?:patient|recipient)[\s/‐‑–—-]+donor|donor[\s/‐‑–—-]+(?:patient|recipient))\s+"
    r"(?:microbiome\s+)?(?:similarity|matching|complementarity)\b|供受体(?:相似性|配型|匹配|互补性)|"
    r"\b(?:strain engraftment|engraftment of (?:donor )?strains)\b|菌株定植", re.I)


def _profile(db):
    return db.execute("SELECT * FROM research_profile ORDER BY version DESC LIMIT 1").fetchone()


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _profile_view(row):
    return dict(row, rules=json.loads(row["rules"]), exclusions=json.loads(row["exclusions"]))


def _rules(rules, *, positive):
    minimum = 1 if positive else 0
    if not isinstance(rules, list) or not minimum <= len(rules) <= 40:
        raise ValueError("Supply 1–40 interest rules or 0–40 exclusion rules.")
    required = {"all", "reason"}
    allowed = required | {"category"} if positive else required
    cleaned = []
    for rule in rules:
        if not isinstance(rule, dict) or not required <= rule.keys() <= allowed:
            raise ValueError("Each rule requires terms and a reason. Interest rules can include a category.")
        if not isinstance(rule["all"], list) or not 1 <= len(rule["all"]) <= 12:
            raise ValueError("Supply 1–12 terms per rule.")
        terms = [" ".join(text_field(term, required=True, limit=160).casefold().split())
                 for term in rule["all"]]
        entry = {"all": list(dict.fromkeys(terms)),
                 "reason": text_field(rule["reason"], required=True, limit=400)}
        if "category" in rule:
            if rule["category"] not in INTERESTS:
                raise ValueError("Interest category must be core or exploratory.")
            entry["category"] = rule["category"]
        cleaned.append(entry)
    return cleaned


def _revision(row, field):
    return row[field] if row is not None else 0


def _review_state(events):
    review = [event["action"] for event in events if event["action"] in REVIEW_ACTIONS]
    if review and review[-1] == "remove":
        return "removed"
    return "retained" if "retain" in review else "pending"


def _evidence_term(pattern, fields, field_names):
    for field in field_names:
        match = pattern.search(fields[field])
        if match:
            return field, match.group()
    return None


def _topic_priority(items):
    evidence_by_topic = {}
    for item in items:
        paper = item["payload"]
        if paper["kind"] != "paper":
            continue
        fields = {field: " ".join((paper.get(field) or "").split()) for field in ("title", "summary")}
        # An explicitly ICI-related colitis needs a separate IBD term to support this topic.
        ibd = NAMED_IBD if any(ICI_COLITIS.search(text) for text in fields.values()) else IBD
        for topic, signal in (("菌群移植与炎症性肠病", ibd), ("菌群移植供受体配型算法", PAIRING)):
            if topic in evidence_by_topic:
                continue
            # Prefer a complete rationale in the title, then the abstract, then both fields.
            for field_names in (("title",), ("summary",), ("title", "summary")):
                terms = tuple(_evidence_term(pattern, fields, field_names) for pattern in (FMT, signal))
                if all(terms):
                    evidence_by_topic[topic] = {
                        "topic": topic, "source": item["name"] or item["source_id"], "url": paper["url"],
                        "terms": terms, "title_only": not fields["summary"],
                    }
                    break
    return list(evidence_by_topic.values())


def _first_evidence(db, rec):
    observed = db.execute("""SELECT i.source_id,r.source_name AS name,i.received_at,i.first_run_id AS run_id
          FROM monitor_item i LEFT JOIN monitor_run r ON r.id=i.first_run_id
          WHERE i.recommendation_id=? ORDER BY (i.received_at IS NULL),i.received_at,i.id LIMIT 1""",
                          (rec["id"],)).fetchone()
    snapshot = db.execute("SELECT * FROM monitor_assessment_snapshot WHERE id=?", (rec["first_match_id"],)).fetchone()
    window = db.execute("SELECT id,start,end FROM monitor_run WHERE id=?", (rec["first_match_run_id"],)).fetchone()
    return {"first_observation": dict(observed), "first_found_at": rec["first_found_at"],
            "first_match_origin": rec["first_match_origin"],
            "first_match": dict(snapshot) if snapshot else None, "first_match_window": dict(window) if window else None}


def _assessment_token(items):
    references = [(item["id"], item["snapshot_id"]) for item in items]
    return sha256(_encoded(references).encode()).hexdigest()


def _save_item(db, source_id, run_id, record):
    """Treat omitted fields as unknown and keep the last known metadata."""
    key = record["external_id"]
    previous = db.execute("SELECT * FROM monitor_item WHERE source_id=? AND external_id=?",
                          (source_id, key)).fetchone()
    if previous:
        old = json.loads(previous["payload"])
        if record["kind"] != old["kind"]:
            raise ValueError("A source record changed content type.")
        merged = old | {key: value for key, value in record.items() if value}
        if record["kind"] == "paper":
            for field in ("online_date", "print_date"):
                previous_date, new_date = old.get(field, ""), record.get(field, "")
                if previous_date.startswith(new_date + "-") and new_date:
                    merged[field] = previous_date
            merged["stage"] = "issue" if merged.get("print_date") else "online"
            merged["date"] = merged.get("print_date") or merged.get("online_date") or merged["date"]
        db.execute("UPDATE monitor_item SET payload=? WHERE id=?", (_encoded(merged), previous["id"]))
        return previous["id"], merged
    item_id = db.execute("""INSERT INTO monitor_item(source_id,external_id,payload,first_run_id,received_at)
                            VALUES (?,?,?,?,strftime('%Y-%m-%d %H:%M:%f','now'))""",
                         (source_id, key, _encoded(record), run_id)).lastrowid
    return item_id, record


class Monitor:
    def __init__(self, store):
        self.store = store

    def save_source(self, *, id, kind, name, locator, start, enabled=True, expected_revision):
        id = text_field(id, required=True, limit=64)
        name = text_field(name, required=True, limit=200)
        locator = text_field(locator, required=True, limit=64)
        start = str(utc_day(start))
        if not SOURCE_ID.fullmatch(id) or kind not in KINDS or type(enabled) is not bool:
            raise ValueError("Invalid source ID, type, or enabled flag.")
        if kind == "journal":
            locator = locator.upper()
            if not ISSN.fullmatch(locator):
                raise ValueError("Journal locator must be an ISSN.")
            locator = locator.replace("-", "")
            locator = f"{locator[:4]}-{locator[4:]}"
        elif not SOURCE_ID.fullmatch(locator):
            raise ValueError("WeChat locator must identify an approved export directory.")
        with self.store.connection(write=True) as db:
            existing = db.execute("SELECT * FROM monitor_source WHERE id=?", (id,)).fetchone()
            if type(expected_revision) is not int or expected_revision != _revision(existing, "revision"):
                raise ValueError("Source revision changed. Read the current source before saving.")
            if existing:
                if (kind, locator, start) != (existing["kind"], existing["locator"], existing["initial_start"]):
                    raise ValueError("Source type, locator and initial start are fixed after registration.")
                if (name, enabled) != (existing["name"], existing["enabled"]):
                    db.execute("UPDATE monitor_source SET name=?,enabled=?,revision=revision+1 WHERE id=?",
                               (name, enabled, id))
            else:
                if db.execute("SELECT 1 FROM monitor_source WHERE kind=? AND locator=?",
                              (kind, locator)).fetchone():
                    raise ValueError("This source is already registered.")
                db.execute("""INSERT INTO monitor_source(id,kind,name,locator,enabled,revision,initial_start)
                              VALUES (?,?,?,?,?,1,?)""", (id, kind, name, locator, enabled, start))
            return dict(db.execute("SELECT * FROM monitor_source WHERE id=?", (id,)).fetchone())

    def save_profile(self, *, name, rules, expected_version, exclusions=None):
        name = text_field(name, required=True, limit=200)
        cleaned = _rules(rules, positive=True)
        encoded_rules = _encoded(cleaned)
        encoded_exclusions = _encoded(_rules(exclusions, positive=False)) if exclusions is not None else None
        with self.store.connection(write=True) as db:
            old = _profile(db)
            if type(expected_version) is not int or expected_version != _revision(old, "version"):
                raise ValueError("Profile changed. Read the current version before saving.")
            if encoded_exclusions is None:
                encoded_exclusions = old["exclusions"] if old else "[]"
            if old and (name, encoded_rules, encoded_exclusions) == (old["name"], old["rules"], old["exclusions"]):
                return {"version": old["version"], "reevaluated": 0}
            version = db.execute("INSERT INTO research_profile(name,rules,exclusions) VALUES (?,?,?)",
                                 (name, encoded_rules, encoded_exclusions)).lastrowid
            blocked = json.loads(encoded_exclusions)
            items = db.execute("""SELECT i.*, s.name, s.revision FROM monitor_item i
                                  JOIN monitor_source s ON s.id=i.source_id ORDER BY i.id""").fetchall()
            for item in items:
                self._assess(db, item["id"], dict(id=item["source_id"], name=item["name"], revision=item["revision"]),
                             json.loads(item["payload"]), version, cleaned, blocked)
            return {"version": version, "reevaluated": len(items)}

    @staticmethod
    def _save_assessment(db, item_id, version, reason, exclusion, source, record):
        evidence = (reason, exclusion, record["title"], record["summary"], source["name"], source["revision"])
        previous = db.execute("""SELECT s.id,s.reason,s.exclusion_reason,s.title,s.summary,s.source_name,s.source_revision
                                 FROM monitor_assessment a JOIN monitor_assessment_snapshot s ON s.id=a.snapshot_id
                                 WHERE a.item_id=? AND a.profile_version=?""", (item_id, version)).fetchone()
        if previous is not None and tuple(previous)[1:] == evidence:
            return previous["id"]
        snapshot = db.execute("""INSERT INTO monitor_assessment_snapshot
                                (item_id,profile_version,reason,exclusion_reason,title,summary,source_name,source_revision)
                                VALUES (?,?,?,?,?,?,?,?)""", (item_id, version, *evidence)).lastrowid
        db.execute("""INSERT INTO monitor_assessment(item_id,profile_version,reason,exclusion_reason,snapshot_id)
                      VALUES (?,?,?,?,?) ON CONFLICT(item_id,profile_version) DO UPDATE SET
                      reason=excluded.reason,exclusion_reason=excluded.exclusion_reason,snapshot_id=excluded.snapshot_id""",
                   (item_id, version, reason, exclusion, snapshot))
        return snapshot

    def _assess(self, db, item_id, source, record, version, rules, exclusions, *, run_id=None):
        sample = " ".join(f"{record['title']} {record['summary']}".casefold().split())
        reason, exclusion = profile_reason(sample, rules), profile_reason(sample, exclusions)
        matched = bool(reason and not exclusion)
        snapshot = self._save_assessment(db, item_id, version, reason, exclusion, source, record)
        rec = db.execute("SELECT recommendation_id FROM monitor_item WHERE id=?", (item_id,)).fetchone()[0]
        work_id = None
        if record["kind"] == "paper" and (matched or rec is not None):
            work_id = self._resolve_paper(db, item_id, source["id"], record)
            if work_id is None:
                db.execute("""UPDATE monitor_item SET recommendation_id=NULL WHERE id=?
                    AND NOT EXISTS (SELECT 1 FROM discovery_recommendation
                        WHERE id=monitor_item.recommendation_id AND first_item_id=monitor_item.id)""", (item_id,))
                return reason, exclusion, snapshot
            # Resolving new aliases may already have folded the recommendation.
            rec = db.execute("SELECT recommendation_id FROM monitor_item WHERE id=?", (item_id,)).fetchone()[0]
            if work_id is not None:
                shared = db.execute("SELECT id FROM discovery_recommendation WHERE work_id=?",
                                    (work_id,)).fetchone()
                if shared:
                    rec = shared["id"]
        if matched and rec is None and (record["kind"] == "post" or work_id is not None):
            rec = db.execute("""INSERT INTO discovery_recommendation
                                (work_id,first_item_id,first_profile,first_reason,first_match_id,first_match_origin,
                                 first_match_run_id,first_found_at)
                                VALUES (?,?,?,?,?,?,?,strftime('%Y-%m-%d %H:%M:%f','now'))""",
                             (work_id, item_id, version, reason, snapshot,
                              "window" if run_id is not None else "profile", run_id)).lastrowid
        if rec is not None:
            db.execute("UPDATE monitor_item SET recommendation_id=? WHERE id=?", (rec, item_id))
        if work_id is not None:
            link_work_observations(db, work_id)
        return reason, exclusion, snapshot

    def _resolve_paper(self, db, item_id, source_id, record):
        doi = normalize_doi(record.get("doi", ""))
        pmid = record.get("pmid") or None
        basis = ("print" if record.get("print_date") else "online" if record.get("online_date") else "reported")
        entry = SimpleNamespace(
            doi=doi, pmid=pmid, source="subscription", source_key=f"{source_id}:{record['external_id']}",
            title=record["title"], date=record["date"],
            date_basis=f"subscription:{basis}", sort_date=record["date"],
            journal=record["journal"], url=record["url"])
        history = {"doi": set(), "pmid": set()}
        for old_doi, old_pmid in db.execute("""SELECT DISTINCT json_extract(ri.payload,'$.doi'),
                json_extract(ri.payload,'$.pmid') FROM monitor_run_item ri JOIN monitor_run r ON r.id=ri.run_id
                WHERE ri.item_id=? AND r.source_id=? AND r.state='succeeded'""", (item_id, source_id)):
            if old_doi:
                history["doi"].add(old_doi)
            if old_pmid:
                history["pmid"].add(old_pmid)
        ids, _, _ = self.store._resolve(db, entry, subscription_history=history)
        return ids[0] if len(ids) == 1 else None

    def run_source(self, id, *, until=None, wechat_root=None, fetch=None, today=None):
        today = today or datetime.now(UTC).date()
        through = utc_day(until) if until is not None else today
        if through > today:
            raise ValueError("Only closed UTC days can be checked.")
        with self.store.connection(write=True) as db:
            source = db.execute("SELECT * FROM monitor_source WHERE id=?", (id,)).fetchone()
            if source is None or not source["enabled"]:
                raise ValueError("Source is missing or disabled.")
            profile = _profile(db)
            if profile is None:
                raise ValueError("Register a research profile before checking sources.")
            start = utc_day(source["watermark"] or source["initial_start"])
            if start >= through:
                return {"source_id": id, "state": "up_to_date", "watermark": source["watermark"]}
            end = str(start + DAY)
            start = str(start)
            run_id = db.execute("""INSERT INTO monitor_run(source_id,source_revision,source_name,profile_version,start,end,state)
                                   VALUES (?,?,?,?,?,?,'running')""",
                                (id, source["revision"], source["name"], profile["version"], start, end)).lastrowid
        try:
            if fetch is not None:
                records = fetch(source, start, end)
            elif source["kind"] == "journal":
                records = journal_window(source["locator"], start, end)
            else:
                records = wechat_window(wechat_root, source["locator"], start, end)
            keys = [record["external_id"] for record in records]
            if len(set(keys)) != len(keys):
                raise ValueError("Repeated source record ID within the same window.")
            self._publish(run_id, source, profile, start, end, records)
        except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, IndexError,
                sqlite3.IntegrityError) as error:
            if isinstance(error, HTTPError):
                detail = f"Source HTTP {error.code}."
            elif isinstance(error, (OSError, HTTPException)):
                detail = "Source transport or local export read failed."
            elif isinstance(error, sqlite3.IntegrityError):
                detail = "Publication violated a database constraint and was rolled back."
            else:
                detail = str(error)[:400]
            with self.store.connection(write=True) as db:
                current = db.execute("SELECT * FROM monitor_source WHERE id=?", (source["id"],)).fetchone()
                live = (current["revision"] == source["revision"] and
                        (current["watermark"] or current["initial_start"]) == start and
                        _profile(db)["version"] == profile["version"])
                self._finish(db, run_id, "failed" if live else "superseded", error=detail)
        with self.store.connection() as db:
            return self._receipt(db, db.execute("SELECT * FROM monitor_run WHERE id=?", (run_id,)).fetchone())

    def _publish(self, run_id, source, profile, start, end, records):
        with self.store.connection(write=True) as db:
            advanced = db.execute("""UPDATE monitor_source SET watermark=? WHERE id=? AND revision=?
                                     AND enabled=1 AND coalesce(watermark,initial_start)=?
                                     AND ?=(SELECT max(version) FROM research_profile)""",
                                  (end, source["id"], source["revision"], start, profile["version"]))
            if not advanced.rowcount:
                self._finish(db, run_id, "superseded", error="Source, watermark or profile changed during the check.")
                return
            rules, exclusions = json.loads(profile["rules"]), json.loads(profile["exclusions"])
            matched = 0
            for record in records:
                item_id, payload = _save_item(db, source["id"], run_id, record)
                reason, exclusion, snapshot = self._assess(
                    db, item_id, source, payload, profile["version"], rules, exclusions, run_id=run_id)
                db.execute("""INSERT INTO monitor_run_item(run_id,item_id,reason,payload,exclusion_reason,snapshot_id)
                              VALUES (?,?,?,?,?,?)""", (run_id, item_id, reason, _encoded(record), exclusion, snapshot))
                matched += bool(reason and not exclusion)
            self._finish(db, run_id, "succeeded", checked=len(records), matched=matched)
            db.execute("""UPDATE monitor_run SET state='superseded',finished_at=CURRENT_TIMESTAMP,
                          error='Another run committed this window.'
                          WHERE source_id=? AND start=? AND end=? AND state='running' AND id!=?""",
                       (source["id"], start, end, run_id))

    @staticmethod
    def _finish(db, run_id, state, *, checked=None, matched=None, error=None):
        db.execute("""UPDATE monitor_run SET state=?,checked=?,matched=?,error=?,finished_at=CURRENT_TIMESTAMP
                      WHERE id=? AND state='running'""", (state, checked, matched, error, run_id))

    @staticmethod
    def _receipt(db, row):
        events = {}
        # A later conflict can detach the current item. A source alias still
        # lets its compatible earlier windows report their own decisions.
        doi, pmid = "coalesce(doi.value,'')", "coalesce(pmid.value,'')"
        for event in db.execute(f"""SELECT discovery_action.* FROM discovery_action WHERE recommendation_id IN (
            SELECT rec.id FROM monitor_run_item ri JOIN monitor_item i ON i.id=ri.item_id
            LEFT JOIN identifier src ON src.kind='source' AND src.value='subscription:' || i.source_id || ':' || i.external_id
            JOIN discovery_recommendation rec ON rec.id=i.recommendation_id OR rec.work_id=src.work_id
            LEFT JOIN identifier doi ON doi.kind='doi' AND doi.work_id=rec.work_id
            LEFT JOIN identifier pmid ON pmid.kind='pmid' AND pmid.work_id=rec.work_id
            WHERE ri.run_id=? AND ri.reason!='' AND ri.exclusion_reason=''
              AND NOT EXISTS (
                  SELECT 1 FROM monitor_run_item prior JOIN monitor_run publication ON publication.id=prior.run_id
                  WHERE prior.item_id=i.id AND publication.start<=?
                    AND publication.source_id=i.source_id AND publication.state='succeeded'
                    AND {identifier_disagreement("prior.payload", doi, pmid)}))
            ORDER BY id""", (row["id"], row["start"])):
            events.setdefault(event["recommendation_id"], []).append(event)
        excluded = db.execute("SELECT count(*) FROM monitor_run_item WHERE run_id=? AND exclusion_reason!=''",
                              (row["id"],)).fetchone()[0] if row["checked"] is not None else None
        committed = db.execute("""SELECT id FROM monitor_run WHERE source_id=? AND start=? AND end=?
                                  AND state='succeeded'""", (row["source_id"], row["start"], row["end"])).fetchone()
        watermark = db.execute("SELECT watermark FROM monitor_source WHERE id=?", (row["source_id"],)).fetchone()[0]
        return dict(row, committed_run_id=committed["id"] if committed else None, watermark=watermark,
                    excluded=excluded, reviewed=sum(any(event["action"] in REVIEW_ACTIONS for event in item_events)
                                      for item_events in events.values()),
                    retained=sum(_review_state(item_events) == "retained" for item_events in events.values()))

    def run_kind(self, kind, *, wechat_root=None):
        with self.store.connection() as db:
            ids = [s["id"] for s in db.execute("SELECT id FROM monitor_source WHERE kind=? AND enabled=1 ORDER BY id",
                                              (kind,))]
        results = []
        for id in ids:
            try:
                results.append(self.run_source(id, wechat_root=wechat_root))
            except ValueError as error:
                results.append({"source_id": id, "state": "not_checked", "error": str(error)})
        return results

    def run_standard(self, id, *, replay_fetch=None):
        return check_standard(self.store, id, replay_fetch=replay_fetch)

    def status(self):
        with self.store.connection() as db:
            return self._status(db)

    def _status(self, db):
        profiles = [_profile_view(row) for row in db.execute("SELECT * FROM research_profile ORDER BY version DESC")]
        sources = []
        for source in db.execute("SELECT * FROM monitor_source ORDER BY kind,name,id"):
            runs = [self._receipt(db, row) for row in db.execute(
                "SELECT * FROM monitor_run WHERE source_id=? ORDER BY id DESC LIMIT 12", (source["id"],))]
            sources.append(dict(source, runs=runs))
        return {"profile": profiles[0] if profiles else None, "profile_history": profiles[1:], "sources": sources,
                "standard_sources": [review_status(db, source_id) for source_id in STANDARD_SOURCES]}

    def assessments(self, *, version=None, before_id=None, excluded_only=False):
        for value in (version, before_id):
            if value is not None and (type(value) is not int or not 0 < value < 2**63):
                raise ValueError("Use a positive profile version or item ID.")
        if type(excluded_only) is not bool:
            raise ValueError("excluded_only must be a boolean.")
        with self.store.connection() as db:
            profile = _profile(db) if version is None else db.execute(
                "SELECT * FROM research_profile WHERE version=?", (version,)).fetchone()
            if profile is None:
                if version is not None:
                    raise ValueError("Profile version does not exist.")
                return {"version": None, "items": [], "next_before_id": None}
            return self._assessments(db, profile["version"], before_id=before_id, excluded_only=excluded_only)

    @staticmethod
    def _assessments(db, version, *, before_id=None, excluded_only=False, limit=ASSESSMENT_PAGE_SIZE):
        rows = db.execute("""SELECT s.*,s.source_name AS name,i.external_id,i.recommendation_id,i.source_id
                             FROM monitor_assessment a JOIN monitor_item i ON i.id=a.item_id
                             JOIN monitor_assessment_snapshot s ON s.id=a.snapshot_id
                             WHERE a.profile_version=? AND (? IS NULL OR a.item_id<?)
                               AND (NOT ? OR a.exclusion_reason!='')
                             ORDER BY a.item_id DESC LIMIT ?""",
                          (version, before_id, before_id, excluded_only, limit + 1)).fetchall()
        items = [dict(row, history=[dict(snapshot) for snapshot in db.execute(
            """SELECT s.*,s.source_name AS name,i.source_id FROM monitor_assessment_snapshot s
               JOIN monitor_item i ON i.id=s.item_id
               WHERE s.item_id=? AND s.profile_version=? AND s.id!=?
               ORDER BY (s.evaluated_at IS NOT NULL) DESC,s.id DESC""",
            (row["item_id"], version, row["id"]))]) for row in rows[:limit]]
        for item in items:
            rec = db.execute("""SELECT * FROM discovery_recommendation WHERE id=?
                                AND first_item_id=? AND first_profile=?""",
                             (item["recommendation_id"], item["item_id"], version)).fetchone()
            if rec is not None:
                item.update(_first_evidence(db, rec))
        return {"version": version, "items": items, "next_before_id": items[-1]["item_id"] if len(rows) > limit else None}

    def recommendation_page_data(self):
        with self.store.connection() as db:
            status = self._status(db)
            profile = status["profile"]
            if profile is None:
                return status, [], {}, [], []
            version = profile["version"]
            exclusions = self._assessments(db, version, excluded_only=True, limit=20)["items"]
            recs, topics = self._recommendations(db, version)
            # Include saved decisions for records that never became recommendations, or are no longer visible.
            history = [dict(row) for row in db.execute("""SELECT s.*,s.source_name AS name,i.source_id FROM monitor_assessment_snapshot s
                JOIN monitor_assessment a USING(item_id,profile_version)
                JOIN monitor_item i ON i.id=s.item_id
                WHERE (s.id!=a.snapshot_id OR s.profile_version<?) AND (s.reason!='' OR s.exclusion_reason!='')
                ORDER BY s.profile_version DESC,(s.evaluated_at IS NOT NULL) DESC,s.id DESC LIMIT 20""", (version,))]
            return status, recs, topics, exclusions, history

    def act(self, rec_id, action, *, expected_event, expected_profile, expected_assessment, topic_id=None):
        if not 0 < rec_id < 2**63 or action not in (*REVIEW_ACTIONS, "select"):
            raise ValueError("无效推荐操作。")
        with self.store.connection(write=True) as db:
            rec = db.execute("SELECT * FROM discovery_recommendation WHERE id=?", (rec_id,)).fetchone()
            profile = _profile(db)
            events = self._events(db, rec_id)
            if rec is None or expected_event != (events[-1]["id"] if events else 0) or (
                    profile is None or expected_profile != profile["version"]):
                raise ValueError("推荐已更新，请刷新后再操作。")
            items = db.execute("""SELECT i.id,a.snapshot_id,a.reason,a.exclusion_reason FROM monitor_item i
                LEFT JOIN monitor_assessment a ON a.item_id=i.id AND a.profile_version=?
                WHERE i.recommendation_id=? ORDER BY i.id""", (expected_profile, rec_id)).fetchall()
            if (expected_assessment != _assessment_token(items) or
                    not events and not any(item["reason"] and not item["exclusion_reason"] for item in items)):
                raise ValueError("推荐依据已更新，请刷新后再操作。")
            state = _review_state(events)
            if action == "select":
                if state == "removed" or not self._select(db, rec["work_id"], topic_id):
                    return
            elif ((action == "retain" and state != "pending") or
                  (action == "remove" and state == "removed") or
                  (action == "restore" and state != "removed")):
                return
            db.execute("INSERT INTO discovery_action(recommendation_id,action,topic_id) VALUES (?,?,?)",
                       (rec_id, action, topic_id if action == "select" else None))

    def _select(self, db, work_id, topic_id):
        if work_id is None or topic_id not in topic_ids(db) or self.store.for_topic(topic_id, db=db).topic(db) is None:
            raise ValueError("请选择已建立的课题。")
        work = self.store._work(db, work_id)
        if work["identity"] != "resolved":
            raise ValueError("书目标识待核，暂不能选入课题。")
        self.store._attach(db, topic_id, work_id)
        return db.execute(f"""INSERT OR IGNORE INTO topic_selection(topic_id,work_id,publication_order)
                              VALUES (?,?,{NEXT_PUBLICATION_ORDER})""", (topic_id, work_id)).rowcount

    @staticmethod
    def _events(db, rec_id):
        return [dict(row) for row in db.execute(
            "SELECT * FROM discovery_action WHERE recommendation_id=? ORDER BY id", (rec_id,))]

    def recommendations(self):
        with self.store.connection() as db:
            profile = _profile(db)
            return self._recommendations(db, profile["version"]) if profile else ([], {})

    def _recommendations(self, db, version):
        topics = {}
        for topic_id in topic_ids(db):
            topic = self.store.for_topic(topic_id, db=db).topic(db)
            if topic:
                topics[topic_id] = topic["name"]
        results = []
        for rec in db.execute("SELECT * FROM discovery_recommendation ORDER BY id DESC"):
            events = self._events(db, rec["id"])
            items = [dict(row, payload=json.loads(row["payload"])) for row in db.execute(
                """SELECT i.*,s.kind,a.source_name AS name,a.title,a.reason,a.exclusion_reason,
                          r.source_name AS received_source_name,ma.snapshot_id
                   FROM monitor_item i JOIN monitor_source s ON s.id=i.source_id
                   LEFT JOIN monitor_run r ON r.id=i.first_run_id
                   LEFT JOIN monitor_assessment ma ON ma.item_id=i.id AND ma.profile_version=?
                   LEFT JOIN monitor_assessment_snapshot a ON a.id=ma.snapshot_id
                   WHERE i.recommendation_id=? ORDER BY i.id""", (version, rec["id"]))]
            matched_items = [item for item in items if item["reason"] and not item["exclusion_reason"]]
            matched = bool(matched_items)
            if not matched and not events:
                continue
            history = [dict(row) for row in db.execute("""SELECT s.*,s.source_name AS name,i.source_id FROM monitor_assessment_snapshot s
                JOIN monitor_item i ON i.id=s.item_id JOIN monitor_assessment a USING(item_id,profile_version)
                WHERE i.recommendation_id=? AND (s.profile_version<? OR s.id!=a.snapshot_id)
                ORDER BY s.profile_version DESC,(s.evaluated_at IS NOT NULL) DESC,s.id DESC""", (rec["id"], version))]
            first = next(item for item in items if item["id"] == rec["first_item_id"])
            work_id = rec["work_id"]
            memberships = {row["topic_id"]: dict(row) for row in db.execute(
                """SELECT tw.*, s.selected_at FROM topic_work tw LEFT JOIN topic_selection s USING(topic_id,work_id)
                   WHERE tw.work_id=?""", (work_id,))}
            state = _review_state(events)
            priority = _topic_priority(matched_items) if state != "removed" else []
            results.append(dict(rec, first=first,
                                **_first_evidence(db, rec), items=items, history=history,
                                matched=matched, events=events, state=state, topic_priority=priority,
                                profile_version=version, assessment_token=_assessment_token(items), memberships=memberships,
                                work_identity=self.store._work(db, work_id)["identity"] if work_id else None,
                                topic_discovered=bool(db.execute("""SELECT 1 FROM discovery WHERE work_id=?
                                    UNION ALL SELECT 1 FROM citation_path WHERE work_id=?""",
                                                                 (work_id, work_id)).fetchone())))
        results.sort(key=lambda rec: not rec["topic_priority"])
        return results, topics
