"""Subscription admission, publication, profile evaluation, and reader actions."""

import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.error import HTTPError

from .monitor_sources import ISSN, SOURCE_ID, journal_window, text_field, utc_day, wechat_window
from .store import TOPIC_IDS, normalize_doi

KINDS = ("journal", "wechat")
DAY = timedelta(days=1)
REVIEW_ACTIONS = ("retain", "remove", "restore")


def _profile(db):
    return db.execute("SELECT * FROM research_profile ORDER BY version DESC LIMIT 1").fetchone()


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _revision(row, field):
    return row[field] if row is not None else 0


def _reason(record, rules):
    sample = " ".join(f"{record['title']} {record['summary']}".casefold().split())
    reasons = []
    for rule in rules:
        if all(re.search(
                (r"(?<![a-z0-9])" if term[0].isascii() and term[0].isalnum() else "")
                + re.escape(term)
                + (r"(?![a-z0-9])" if term[-1].isascii() and term[-1].isalnum() else ""),
                sample) for term in rule["all"]):
            reasons.append(f"{rule['reason']}（{' + '.join(rule['all'])}）")
    return "；".join(reasons)


def _review_state(events):
    review = [event["action"] for event in events if event["action"] in REVIEW_ACTIONS]
    if review and review[-1] == "remove":
        return "removed"
    return "retained" if "retain" in review else "pending"


def _save_item(db, source_id, record):
    """Treat omitted fields as unknown and keep the last known metadata."""
    key = record["external_id"]
    previous = db.execute("SELECT * FROM monitor_item WHERE source_id=? AND external_id=?",
                          (source_id, key)).fetchone()
    if previous:
        old = json.loads(previous["payload"])
        if record["kind"] != old["kind"]:
            raise ValueError("A source record changed content type.")
        merged = old | {key: value for key, value in record.items() if value}
        if old.get("stage") == "issue" and record.get("stage") == "online":
            merged["stage"], merged["date"] = old["stage"], old["date"]
        if merged.get("print_date"):
            merged["date"] = merged["print_date"]
        db.execute("UPDATE monitor_item SET payload=? WHERE id=?", (_encoded(merged), previous["id"]))
        return previous["id"], merged
    item_id = db.execute("INSERT INTO monitor_item(source_id,external_id,payload) VALUES (?,?,?)",
                         (source_id, key, _encoded(record))).lastrowid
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

    def save_profile(self, *, name, rules, expected_version):
        name = text_field(name, required=True, limit=200)
        if not isinstance(rules, list) or not 1 <= len(rules) <= 40:
            raise ValueError("Supply 1–40 profile rules.")
        cleaned = []
        for rule in rules:
            if not isinstance(rule, dict) or set(rule) != {"all", "reason"}:
                raise ValueError("Each rule requires terms and a reason.")
            if not isinstance(rule["all"], list) or not 1 <= len(rule["all"]) <= 12:
                raise ValueError("Supply 1–12 terms per rule.")
            terms = [" ".join(text_field(term, required=True, limit=160).casefold().split())
                     for term in rule["all"]]
            cleaned.append({"all": list(dict.fromkeys(terms)),
                            "reason": text_field(rule["reason"], required=True, limit=400)})
        encoded = _encoded(cleaned)
        with self.store.connection(write=True) as db:
            old = _profile(db)
            if type(expected_version) is not int or expected_version != _revision(old, "version"):
                raise ValueError("Profile changed. Read the current version before saving.")
            if old and (name, encoded) == (old["name"], old["rules"]):
                return {"version": old["version"], "reevaluated": 0}
            version = db.execute("INSERT INTO research_profile(name,rules) VALUES (?,?)", (name, encoded)).lastrowid
            items = db.execute("SELECT id,source_id,payload FROM monitor_item ORDER BY id").fetchall()
            for item in items:
                self._assess(db, item["id"], item["source_id"], json.loads(item["payload"]), version, cleaned)
            return {"version": version, "reevaluated": len(items)}

    def _assess(self, db, item_id, source_id, record, version, rules):
        reason = _reason(record, rules)
        db.execute("""INSERT INTO monitor_assessment VALUES (?,?,?)
                      ON CONFLICT(item_id,profile_version) DO UPDATE SET reason=excluded.reason""",
                   (item_id, version, reason))
        rec = db.execute("SELECT recommendation_id FROM monitor_item WHERE id=?", (item_id,)).fetchone()[0]
        work_id = None
        if record["kind"] == "paper" and (reason or rec is not None):
            work_id = self._resolve_paper(db, source_id, record)
            # Resolving new aliases may already have folded the recommendation.
            rec = db.execute("SELECT recommendation_id FROM monitor_item WHERE id=?", (item_id,)).fetchone()[0]
            if work_id is not None:
                shared = db.execute("SELECT id FROM discovery_recommendation WHERE work_id=?",
                                    (work_id,)).fetchone()
                if shared:
                    rec = shared["id"]
        if reason and rec is None and (record["kind"] == "post" or work_id is not None):
            rec = db.execute("""INSERT INTO discovery_recommendation(work_id,first_item_id,first_profile,first_reason)
                                VALUES (?,?,?,?)""", (work_id, item_id, version, reason)).lastrowid
        if rec is not None:
            db.execute("UPDATE monitor_item SET recommendation_id=? WHERE id=?", (rec, item_id))
        return reason

    def _resolve_paper(self, db, source_id, record):
        doi = normalize_doi(record.get("doi", ""))
        pmid = record.get("pmid") or None
        entry = SimpleNamespace(
            doi=doi, pmid=pmid, source="subscription", source_key=f"{source_id}:{record['external_id']}",
            title=record["title"], date=record["date"],
            date_basis=f"subscription:{record['stage']}", sort_date=record["date"],
            journal=record["journal"], url=record["url"])
        ids, _ = self.store._resolve(db, entry)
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
            run_id = db.execute("""INSERT INTO monitor_run(source_id,source_revision,profile_version,start,end,state)
                                   VALUES (?,?,?,?,?,'running')""",
                                (id, source["revision"], profile["version"], start, end)).lastrowid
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
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, sqlite3.IntegrityError) as error:
            if isinstance(error, HTTPError):
                detail = f"Source HTTP {error.code}."
            elif isinstance(error, OSError):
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
            rules = json.loads(profile["rules"])
            matched = 0
            for record in records:
                item_id, payload = _save_item(db, source["id"], record)
                reason = self._assess(db, item_id, source["id"], payload, profile["version"], rules)
                db.execute("INSERT INTO monitor_run_item VALUES (?,?,?,?)", (run_id, item_id, reason, _encoded(record)))
                matched += bool(reason)
            self._finish(db, run_id, "succeeded", checked=len(records), matched=matched)
            db.execute("""UPDATE monitor_run SET state='superseded',finished_at=CURRENT_TIMESTAMP,
                          error='Another run committed this window.'
                          WHERE source_id=? AND start=? AND state='running' AND id!=?""",
                       (source["id"], start, run_id))

    @staticmethod
    def _finish(db, run_id, state, *, checked=None, matched=None, error=None):
        db.execute("""UPDATE monitor_run SET state=?,checked=?,matched=?,error=?,finished_at=CURRENT_TIMESTAMP
                      WHERE id=? AND state='running'""", (state, checked, matched, error, run_id))

    @staticmethod
    def _receipt(db, row):
        events = {}
        for event in db.execute("""SELECT discovery_action.* FROM discovery_action WHERE recommendation_id IN (
                                      SELECT i.recommendation_id FROM monitor_run_item r
                                      JOIN monitor_item i ON i.id=r.item_id WHERE r.run_id=? AND r.reason!='')
                                   ORDER BY id""", (row["id"],)):
            events.setdefault(event["recommendation_id"], []).append(event)
        return dict(row, reviewed=sum(any(event["action"] in REVIEW_ACTIONS for event in item_events)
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

    def status(self):
        with self.store.connection() as db:
            profile = _profile(db)
            sources = []
            for source in db.execute("SELECT * FROM monitor_source ORDER BY kind,name,id"):
                runs = [self._receipt(db, row) for row in db.execute(
                    "SELECT * FROM monitor_run WHERE source_id=? ORDER BY id DESC LIMIT 12", (source["id"],))]
                sources.append(dict(source, runs=runs))
            return {"profile": dict(profile, rules=json.loads(profile["rules"])) if profile else None,
                    "sources": sources}

    def act(self, rec_id, action, *, expected_event, expected_profile, topic_id=None):
        if not 0 < rec_id < 2**63 or action not in (*REVIEW_ACTIONS, "select"):
            raise ValueError("无效推荐操作。")
        with self.store.connection(write=True) as db:
            rec = db.execute("SELECT * FROM discovery_recommendation WHERE id=?", (rec_id,)).fetchone()
            profile = _profile(db)
            events = self._events(db, rec_id)
            if rec is None or expected_event != (events[-1]["id"] if events else 0) or (
                    profile is None or expected_profile != profile["version"]):
                raise ValueError("推荐已更新，请刷新后再操作。")
            if not events and not db.execute(
                    """SELECT 1 FROM monitor_item i JOIN monitor_assessment a ON a.item_id=i.id
                       WHERE i.recommendation_id=? AND a.profile_version=? AND a.reason!=''""",
                    (rec_id, expected_profile)).fetchone():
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
        if work_id is None or topic_id not in TOPIC_IDS or self.store.for_topic(topic_id).topic(db) is None:
            raise ValueError("请选择已建立的课题。")
        work = self.store._work(db, work_id)
        if work["identity"] != "resolved":
            raise ValueError("书目标识待核，暂不能选入课题。")
        self.store._attach(db, topic_id, work_id)
        return db.execute("INSERT OR IGNORE INTO topic_selection(topic_id,work_id) VALUES (?,?)",
                          (topic_id, work_id)).rowcount

    @staticmethod
    def _events(db, rec_id):
        return [dict(row) for row in db.execute(
            "SELECT * FROM discovery_action WHERE recommendation_id=? ORDER BY id", (rec_id,))]

    def recommendations(self):
        with self.store.connection() as db:
            profile = _profile(db)
            if profile is None:
                return [], {}
            topics = {}
            for topic_id in TOPIC_IDS:
                topic = self.store.for_topic(topic_id).topic(db)
                if topic:
                    topics[topic_id] = topic["name"]
            results = []
            for rec in db.execute("SELECT * FROM discovery_recommendation ORDER BY id DESC"):
                events = self._events(db, rec["id"])
                items = [dict(row, payload=json.loads(row["payload"])) for row in db.execute(
                    """SELECT i.*,s.name,s.kind,a.reason FROM monitor_item i JOIN monitor_source s ON s.id=i.source_id
                       LEFT JOIN monitor_assessment a ON a.item_id=i.id AND a.profile_version=?
                       WHERE i.recommendation_id=? ORDER BY i.id""", (profile["version"], rec["id"]))]
                if not any(item["reason"] for item in items) and not events:
                    continue
                first = next(item for item in items if item["id"] == rec["first_item_id"])
                work_id = rec["work_id"]
                memberships = {row["topic_id"]: dict(row) for row in db.execute(
                    """SELECT tw.*, s.selected_at FROM topic_work tw LEFT JOIN topic_selection s USING(topic_id,work_id)
                       WHERE tw.work_id=?""", (work_id,))}
                results.append(dict(rec, first=first, items=items, events=events, state=_review_state(events),
                                    profile_version=profile["version"], memberships=memberships,
                                    work_identity=self.store._work(db, work_id)["identity"] if work_id else None,
                                    topic_discovered=bool(db.execute("""SELECT 1 FROM discovery WHERE work_id=?
                                        UNION ALL SELECT 1 FROM citation_path WHERE work_id=?""",
                                                                     (work_id, work_id)).fetchone())))
            return results, topics
