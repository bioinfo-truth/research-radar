"""Back up, upgrade, reconcile, restore, or update an inbox SQLite database offline."""

import argparse
import json
import os
import re
import sqlite3
import time
from collections import Counter
from contextlib import closing, contextmanager
from operator import itemgetter
from pathlib import Path
from tempfile import TemporaryDirectory

from .classification import normalize_publication_types
from .monitor_schema import (
    COMPATIBLE_OBSERVATION, SUPPORTED_OBSERVATION, match_origin, observation_identity,
    recommendation_match_evidence, run_assessment_evidence,
)
from .store import (
    CLASSIFICATION_RULE_SCHEMA, LEGACY_MEMBERSHIPS, LEGACY_MEMBERSHIP_COLUMNS, SCHEMA_VERSION, LEGACY_TOPIC_IDS, topic_ids,
    TRIAGE_RECENCY, Store, active_topic,
)
from .triage import VERSION, rule_triage, triage_payload

CORE = {"topic", "run", "checkpoint", "discovery", "batch", "staging"}
SIDECARS = ("-wal", "-shm", "-journal")
TRIAGE_KEY = ("work_id", "version", "engine", "title", "identity")
TRIAGE_PAYLOAD = ("tier", "relevance", "category", "reason", "basis", "error")


def source_connection(path):
    return sqlite3.connect(path.expanduser().resolve().as_uri() + "?mode=ro", uri=True)


@contextmanager
def read_snapshot(path):
    with closing(source_connection(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        yield db


def schema(db):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
              if not row[0].startswith("sqlite_")}
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION or not CORE <= tables or len(tables & {"paper", "work"}) != 1:
        raise ValueError("Unsupported inbox database schema.")
    if "work" in tables and "identifier" not in tables:
        raise ValueError("Inbox database is missing its identifier table.")
    return ("legacy" if "paper" in tables else "integrated"), version, tables


def schema_definitions(db, *, normalize=False):
    rows = db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'")
    # The PMID-era DDL uses different indentation for the retained tables.
    return {(kind, name, table, " ".join(sql.split()) if normalize and sql else sql)
            for kind, name, table, sql in rows}


def current_schema():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        Store.migrate_schema(db)
        return schema_definitions(db, normalize=True)


@contextmanager
def comparison_baseline(before, *, migrate):
    if not migrate:
        yield before
        return
    # A private SQLite temporary database lets the migration establish the
    # expected values of new columns and the legacy work/discovery conversion.
    with closing(sqlite3.connect("")) as db:
        db.row_factory = sqlite3.Row
        before.backup(db)
        db.execute("PRAGMA foreign_keys=ON")
        Store.migrate_schema(db)
        verify_migration_facts(before, db)
        yield db


def checked(db):
    schema(db)
    checks = [row[0] for row in db.execute("PRAGMA integrity_check")]
    if checks != ["ok"] or db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("Inbox database failed its SQLite integrity or foreign-key check.")


def identifier(name):
    return '"' + name.replace('"', '""') + '"'


def table_rows(db, name, columns):
    fields = ", ".join(identifier(column) for column in columns)
    return Counter(tuple(row) for row in db.execute(f"SELECT {fields} FROM {identifier(name)}"))


def table_columns(db, name):
    return [row[1] for row in db.execute(f"PRAGMA table_info({identifier(name)})")]


def saved_model_choices(db):
    # Keep the last model per lookup key, as the view does without a configured
    # model. Include stored titles and versions that are currently out of view.
    rows = db.execute(
        f"""SELECT work_id,version,title,identity,engine FROM triage_result r
            WHERE engine!=? ORDER BY {TRIAGE_RECENCY}""", (VERSION,))
    return {(work_id, version, title, identity): engine for work_id, version, title, identity, engine in rows}


def migrated_pmid_rows(db, work_columns):
    fields = ", ".join(f"work.{identifier(column)}" for column in work_columns if column != "id")
    papers = f"""SELECT value,{fields} FROM work
                 LEFT JOIN identifier ON work_id=work.id AND kind='pmid'"""
    paths = """SELECT run_id,value FROM discovery LEFT JOIN identifier
               ON identifier.work_id=discovery.work_id AND kind='pmid'"""
    extra = "SELECT kind,value,work_id FROM identifier WHERE kind!='pmid'"
    return {"paper": Counter(map(tuple, db.execute(papers))),
            "discovery": Counter(map(tuple, db.execute(paths))),
            "additional_identifiers": Counter(map(tuple, db.execute(extra)))}


def verify_monitor_history(original, migrated, version):
    """Check recovered judgments against receipts and preserve already captured inputs."""
    snapshot_fields = """item_id,profile_version,reason,exclusion_reason,title,summary,
                         source_name,source_revision,evaluated_at"""
    actual = {row[0]: tuple(row[1:]) for row in migrated.execute(
        f"SELECT id,{snapshot_fields} FROM monitor_assessment_snapshot")}
    saved, saved_pointers, saved_matches, saved_projections = {}, {}, {}, {}
    if version >= 20:
        saved = {row[0]: tuple(row[1:]) for row in original.execute(
            f"SELECT id,{snapshot_fields} FROM monitor_assessment_snapshot")}
        saved_pointers = {(row[0], row[1]): row[2] for row in original.execute(
            "SELECT run_id,item_id,snapshot_id FROM monitor_run_item")}
        match_columns = ("first_match_id,first_match_origin,first_match_run_id" if version >= 23
                         else "first_match_id,NULL,NULL")
        saved_matches = {row[0]: tuple(row[1:]) for row in original.execute(
            f"SELECT id,{match_columns} FROM discovery_recommendation")}
        saved_projections = {(row[0], row[1]): row[2] for row in original.execute(
            "SELECT item_id,profile_version,snapshot_id FROM monitor_assessment")}

    used = set()
    latest = {}
    for row, evidence in run_assessment_evidence(migrated):
        key = (row["item_id"], row["profile_version"])
        snapshot = row["snapshot_id"]
        old_id = saved_pointers.get((row["run_id"], row["item_id"]))
        expected = (*key, *evidence, None)
        old = saved.get(old_id)
        if old is not None and old[-1] is not None:
            expected = old
        if actual.get(snapshot) != expected or (old == expected and snapshot != old_id):
            raise ValueError("The migration changed a subscription window judgment or invented historical inputs.")
        used.add(snapshot)
        latest[key] = (snapshot, old_id)

    for row in migrated.execute("SELECT * FROM monitor_assessment"):
        key = (row["item_id"], row["profile_version"])
        prefix = (*key, row["reason"], row["exclusion_reason"])
        snapshot = row["snapshot_id"]
        old_id = saved_projections.get(key)
        partial = (*prefix, None, None, None, None, None)
        latest_id, old_latest_id = latest.get(key, (None, None))
        if (latest_id is not None and actual[latest_id][:4] == prefix
                and (old_id is None or saved[old_id] == partial or old_id == old_latest_id)):
            expected = latest_id
        elif old_id is not None and saved[old_id] != partial:
            expected = old_id
            if actual.get(snapshot) != saved[old_id]:
                raise ValueError("The migration changed a saved subscription assessment.")
        else:
            expected = old_id if old_id is not None else snapshot
            if actual.get(snapshot) != partial:
                raise ValueError("The migration invented inputs for an assessment without a matching receipt.")
        if snapshot != expected or actual.get(snapshot, ())[:4] != prefix:
            raise ValueError("The migration changed the current subscription judgment.")
        used.add(snapshot)

    for rec in recommendation_match_evidence(migrated):
        snapshot = rec["first_match_id"]
        old_id, old_origin, old_run = saved_matches.get(rec["id"], (None, None, None))
        captured = old_id is not None and saved[old_id][-1] is not None
        # Derive provenance from the original captured pointer, never from a
        # snapshot a migration has just supplied.
        original_rec = dict(rec, first_match_id=old_id, first_match_origin=old_origin, first_match_run_id=old_run,
                            evaluated_at=saved[old_id][-1] if captured else None)
        evidence = match_origin(migrated, original_rec, keep_captured_origin=version >= 23)
        origin, run_id, window_snapshot, profile_inputs = evidence or (None, None, None, None)
        expected = old_id if captured else window_snapshot
        if profile_inputs is not None and not captured:
            if actual.get(snapshot) != (*profile_inputs, None):
                raise ValueError("The migration changed the first subscription profile evaluation.")
            expected = snapshot
        if (snapshot != expected
                or (rec["first_match_origin"], rec["first_match_run_id"]) != (origin, run_id)):
            raise ValueError("The migration changed or misattributed the first subscription match.")
        if snapshot is not None:
            used.add(snapshot)
    captured = {key for key, value in saved.items() if value[-1] is not None}
    if any(actual.get(key) != saved[key] for key in captured) or set(actual) - captured - used:
        raise ValueError("The migration changed or added unsupported subscription assessment evidence.")

    if version < 20:
        reception = {}
        for item, run, ended in original.execute("""SELECT ri.item_id,r.id,r.finished_at FROM monitor_run_item ri
                JOIN monitor_run r ON r.id=ri.run_id JOIN monitor_item i ON i.id=ri.item_id
                WHERE r.source_id=i.source_id AND r.state='succeeded' AND r.finished_at IS NOT NULL
                ORDER BY r.start,r.end,r.id"""):
            reception.setdefault(item, (run, ended))
        recovered = {item: (run, received) for item, run, received in migrated.execute(
            "SELECT id,first_run_id,received_at FROM monitor_item WHERE first_run_id IS NOT NULL OR received_at IS NOT NULL")}
        names = dict(original.execute("""SELECT r.id,s.name FROM monitor_run r LEFT JOIN monitor_source s
                                          ON s.id=r.source_id AND s.revision=r.source_revision"""))
        if recovered != reception or dict(migrated.execute("SELECT id,source_name FROM monitor_run")) != names:
            raise ValueError("The migration changed subscription reception times or source revisions.")

    if version >= 23:
        return

    originally_linked = dict(original.execute(
        "SELECT id,recommendation_id FROM monitor_item WHERE recommendation_id IS NOT NULL"))
    expected = dict(original.execute("""SELECT i.id,i.recommendation_id FROM monitor_item i
        JOIN discovery_recommendation r ON r.id=i.recommendation_id WHERE r.work_id IS NULL"""))
    identities = [observation_identity(migrated, work_id) for work_id, in migrated.execute(
        "SELECT work_id FROM discovery_recommendation WHERE work_id IS NOT NULL ORDER BY id")]
    for identity in identities:
        for item, in migrated.execute(f"SELECT i.id FROM monitor_item i WHERE {SUPPORTED_OBSERVATION}", identity):
            if originally_linked.get(item) == identity["rec"]:
                expected[item] = identity["rec"]
    for identity in identities:
        for item, in migrated.execute(f"SELECT i.id FROM monitor_item i WHERE {COMPATIBLE_OBSERVATION}", identity):
            expected.setdefault(item, identity["rec"])
    actual_links = dict(migrated.execute("SELECT id,recommendation_id FROM monitor_item WHERE recommendation_id IS NOT NULL"))
    if actual_links != expected:
        raise ValueError("The migration changed a subscription observation's established identity.")


def verify_migration_facts(original, migrated):
    """Keep the original business records authoritative for preserved fields."""
    layout, version, original_tables = schema(original)
    migrated_tables = schema(migrated)[2]
    reclassified = version < CLASSIFICATION_RULE_SCHEMA
    if reclassified:
        for title, identity, types, kind, tags in migrated.execute(
                "SELECT title,identity,publication_types,automatic_type,automatic_tags FROM work"):
            if (kind, tags) != Store._classification_values(title, identity, types):
                raise ValueError("The migration produced invalid automatic classifications.")
    if layout == "legacy":
        columns = [column for column in table_columns(original, "paper") if column != "pmid"]
        projection = migrated_pmid_rows(migrated, columns)
        if (projection["paper"] != table_rows(original, "paper", ["pmid", *columns])
                or projection["discovery"] != table_rows(original, "discovery", ("run_id", "pmid"))
                or projection["additional_identifiers"]):
            raise ValueError("The migration changed original PMID records or their discovery paths.")
        original_tables -= {"paper", "discovery"}
        migrated_tables -= {"work", "identifier", "discovery"}

    monitor_upgrade = version < 24 and "monitor_assessment" in original_tables
    derived_monitor_columns = {
        "monitor_item": ("recommendation_id",) if version < 23 else (),
        "monitor_run_item": ("snapshot_id",),
        "monitor_assessment": ("snapshot_id",),
        "discovery_recommendation": ("first_match_id", "first_match_origin", "first_match_run_id"),
    }
    for name in sorted(original_tables):
        if monitor_upgrade and name == "monitor_assessment_snapshot":
            continue
        columns = table_columns(original, name)
        if monitor_upgrade and name in derived_monitor_columns:
            columns = [column for column in columns if column not in derived_monitor_columns[name]]
        if name == "work" and reclassified:
            columns = [column for column in columns if column not in ("automatic_type", "automatic_tags")]
        if name == "citation_path" and version < 28:
            # The reader's derived flag is rebuilt from staging; the raw paths must match.
            columns = [column for column in columns if column != "confirmed"]
        if name == "citation_identifier_evidence" and version < 28:
            continue
        if (not set(columns) <= set(table_columns(migrated, name))
                or table_rows(original, name, columns) != table_rows(migrated, name, columns)):
            raise ValueError(f"The migration changed original records or columns: {name}")
    for name in sorted(migrated_tables - original_tables):
        if name == "topic_identity":
            if tuple(row[0] for row in migrated.execute("SELECT id FROM topic_identity ORDER BY id")) != LEGACY_TOPIC_IDS:
                raise ValueError("The migration changed the original topic identities.")
            continue
        if name == "topic_work":
            actual = table_rows(migrated, name, LEGACY_MEMBERSHIP_COLUMNS)
            expected = Counter(map(tuple, migrated.execute(LEGACY_MEMBERSHIPS)))
            if actual != expected:
                raise ValueError("The migration changed the original topic's memberships or decisions.")
            continue
        if (name == "monitor_assessment_snapshot" and monitor_upgrade
                or name == "citation_identifier_evidence" and version < 28):
            continue
        if migrated.execute(f"SELECT 1 FROM {identifier(name)} LIMIT 1").fetchone() is not None:
            raise ValueError(f"The migration added unexpected records: {name}")
    if monitor_upgrade:
        verify_monitor_history(original, migrated, version)
    if "triage_result" in original_tables and saved_model_choices(original) != saved_model_choices(migrated):
        raise ValueError("The migration changed the selected saved model judgments.")


def changes(before, after, *, derived=0):
    return {"before": before.total(), "after": after.total(),
            "removed": (before - after).total(), "added": (after - before).total() - derived,
            "derived_added": derived}


def compare_tables(before, after, *, legacy_upgrade, rule_topics, expected):
    before_tables, after_tables = schema(before)[2], schema(after)[2]
    tables = {}
    pmid_tables = {"work", "identifier", "discovery"}
    if legacy_upgrade and pmid_tables <= after_tables:
        columns = table_columns(before, "work")
        if all(set(table_columns(before, name)) <= set(table_columns(after, name)) for name in pmid_tables):
            left = migrated_pmid_rows(before, columns)
            right = migrated_pmid_rows(after, columns)
            tables.update({name: changes(left[name], right[name]) for name in left})
            before_tables -= pmid_tables
            after_tables -= pmid_tables
    for name in sorted(before_tables | after_tables):
        before_columns = table_columns(before, name)
        after_columns = table_columns(after, name)
        columns = before_columns or after_columns
        if after_columns and not set(columns) <= set(after_columns):
            # The schema comparison already rejects this incompatible table.
            continue
        left = table_rows(before, name, columns) if before_columns else Counter()
        right = table_rows(after, name, columns) if after_columns else Counter()
        derived = 0
        if name == "triage_result" and rule_topics:
            key = itemgetter(*(columns.index(column) for column in TRIAGE_KEY))
            payload = itemgetter(*(columns.index(column) for column in TRIAGE_PAYLOAD))
            allowed = expected - {key(row) for row in left}
            # Only newly inserted rules may have a different creation time.
            for row, count in (right - left).items():
                row_key = key(row)
                if row_key in allowed:
                    title, identity = row_key[-2:]
                    if payload(row) == triage_payload(*rule_triage(rule_topics[row_key[1]], title, identity)):
                        derived += count
        tables[name] = changes(left, right, derived=derived)
    return tables


def reconcile(before_path, after_path, *, upgrade=False):
    """Compare a restored snapshot or a copy prepared by the current upgrade."""
    with read_snapshot(before_path) as original, read_snapshot(after_path) as after:
        before_layout, before_version, _ = schema(original)
        after_layout, after_version, _ = schema(after)
        with comparison_baseline(original, migrate=upgrade and before_version != SCHEMA_VERSION) as before:
            schema_changes = schema_definitions(after) ^ schema_definitions(before)
            if after_version == SCHEMA_VERSION:
                schema_changes |= current_schema() - schema_definitions(after, normalize=True)
            required_version = SCHEMA_VERSION if upgrade else before_version
            schema_matches = not schema_changes and after_version == required_version
            topics = {topic["version"]: topic for topic in
                      (active_topic(after, topic_id) for topic_id in topic_ids(after)) if topic is not None}
            topic = active_topic(after)
            version = topic["version"] if topic is not None else None
            has_triage = set(TRIAGE_KEY) <= set(table_columns(after, "triage_result"))
            expected = set()
            if "topic_work" in schema(after)[2]:
                for current in topics.values():
                    expected.update(tuple(row) for row in after.execute(
                        """SELECT id,?,?,title,identity FROM work JOIN topic_work ON work_id=id
                           WHERE topic_id=?""", (current["version"], VERSION, current["topic_id"])))
            elif version is not None and {"id", "title", "identity"} <= set(table_columns(after, "work")):
                expected = {tuple(row) for row in after.execute(
                    "SELECT id, ?, ?, title, identity FROM work", (version, VERSION))}
            stored = {tuple(row) for row in after.execute(
                f"SELECT {', '.join(TRIAGE_KEY)} FROM triage_result")} if has_triage else set()
            missing = len(expected - stored)
            tables = compare_tables(before, after, legacy_upgrade=upgrade and before_layout == "legacy",
                                    rule_topics=topics if upgrade and schema_matches else None, expected=expected)
            model_selection_changes = None
            if schema_matches:
                model_selection_changes = 0
                if has_triage:
                    left, right = saved_model_choices(before), saved_model_choices(after)
                    model_selection_changes = sum(left.get(key) != right.get(key) for key in left.keys() | right.keys())
        coverage_ok = not upgrade or (has_triage and missing == 0)
        rows_match = all(not row["removed"] and not row["added"] for row in tables.values())
        matches = schema_matches and coverage_ok and rows_match and model_selection_changes == 0
        if matches:
            checked(after)
        return {"matches": matches, "schema_matches": schema_matches,
                "schema_changes": sorted({name for _, name, _, _ in schema_changes}),
                "before_layout": before_layout, "after_layout": after_layout,
                "before_user_version": before_version, "after_user_version": after_version,
                "triage_coverage": {"required": upgrade, "available": has_triage,
                                    "topic_version": version, "rule_version": VERSION,
                                    "expected": len(expected), "missing": missing},
                "model_selection_changes": model_selection_changes,
                "tables": tables}


def status(path, *, topic_id=1):
    """Report persisted state without exposing the topic or bibliographic text."""
    with read_snapshot(path) as db:
        layout, version, tables = schema(db)
        if topic_id not in topic_ids(db):
            raise ValueError("Unknown topic identity.")
        library = "paper" if layout == "legacy" else "work"
        multi = "topic_work" in tables
        topic_filter = "topic_id=?" if multi else "?=1"
        topic_versions = f"SELECT version FROM topic WHERE {topic_filter}"
        versions = [row[0] for row in db.execute(f"{topic_versions} ORDER BY version", (topic_id,))]
        active = versions[-1] if versions else None
        latest = db.execute(f"""SELECT id,version,kind,state,start,end,finished_at,pmids,next_offset AS fetched,
                                        new_count,changed_count FROM run WHERE version IN ({topic_versions})
                                 ORDER BY id DESC LIMIT 1""", (topic_id,)).fetchone()
        latest_run = dict(latest) if latest is not None else None
        if latest_run is not None:
            pmids = latest_run.pop("pmids")
            latest_run["hits"] = len(json.loads(pmids)) if pmids is not None else None
        tracked_seeds = []
        seed_count = 0
        seed_marking_supported = "seed" in tables and "tracking" in table_columns(db, "seed")
        if "seed" in tables:
            seed_count = db.execute("SELECT count(*) FROM seed WHERE version=?", (active,)).fetchone()[0]
        if seed_marking_supported:
            tracked_seeds = [dict(row) for row in db.execute(
                "SELECT id,pmid,doi FROM seed WHERE version=? AND tracking=1 ORDER BY id", (active,))]
        scheduled_runs_supported = "citation_run" in tables and "scheduled_at" in table_columns(db, "citation_run")
        schedule_supported = scheduled_runs_supported and "citation_schedule" in tables
        schedule = (db.execute("SELECT interval_seconds,next_due FROM citation_schedule WHERE id=?", (topic_id,)).fetchone()
                    if schedule_supported else None)
        latest_tracking = None
        if scheduled_runs_supported:
            last = db.execute(f"""SELECT id,version,state,scheduled_at,started_at,finished_at,new_count
                                  FROM citation_run WHERE scheduled_at IS NOT NULL
                                    AND version IN ({topic_versions}) ORDER BY id DESC LIMIT 1""",
                              (topic_id,)).fetchone()
            if last is not None:
                latest_tracking = dict(last)
                latest_tracking["frozen_seeds"] = [dict(row) for row in db.execute(
                    """SELECT DISTINCT seed.id,seed.pmid,seed.doi FROM seed
                       JOIN citation_task ON seed.id=citation_task.seed_id
                       WHERE citation_task.run_id=? ORDER BY seed.id""", (last["id"],))]
        decisions_from = "topic_work WHERE topic_id=?" if multi else f"{library} WHERE ?=1"
        decisions = dict(db.execute(f"SELECT decision,count(*) FROM {decisions_from} GROUP BY decision", (topic_id,)))
        return {"layout": layout, "user_version": version, "topic_id": topic_id, "topic_versions": versions,
                "active_topic_version": active,
                "works": sum(decisions.values()), "decisions": decisions,
                "global_works": db.execute(f"SELECT count(*) FROM {library}").fetchone()[0],
                "runs": db.execute(f"SELECT count(*) FROM run WHERE version IN ({topic_versions})",
                                   (topic_id,)).fetchone()[0],
                "latest_run": latest_run,
                "checkpoints": [dict(row) for row in db.execute(
                    f"SELECT * FROM checkpoint WHERE version IN ({topic_versions}) ORDER BY version", (topic_id,))],
                "tracking": {"seed_marking_supported": seed_marking_supported,
                             "schedule_supported": schedule_supported,
                             "runtime_enabled": None if schedule_supported else False,
                             "active_version_seed_count": seed_count,
                             "tracked_seeds": tracked_seeds,
                             "persisted_schedule": dict(schedule) if schedule is not None else None,
                             "latest_scheduled_run": latest_tracking}}


def sqlite_backup(source, destination):
    deadline = time.monotonic() + 30

    def progress(state, remaining, total):
        if state != sqlite3.SQLITE_DONE and time.monotonic() >= deadline:
            raise TimeoutError("SQLite backup did not finish within 30 seconds.")

    with closing(source_connection(source)) as original, closing(sqlite3.connect(destination)) as copy:
        original.backup(copy, pages=128, progress=progress)


def copy_database(source, destination, *, upgrade=False):
    """Publish a checked, standalone snapshot only into an unused destination."""
    source = source.expanduser().resolve()
    destination = destination.expanduser()
    if not destination.name:
        raise ValueError("Destination must be a new database file.")
    destination = destination.parent.resolve() / destination.name
    for suffix in SIDECARS:
        if not destination.name.endswith(suffix):
            continue
        base = destination.parent / destination.name.removesuffix(suffix)
        try:
            reserved = base == source or base.samefile(source)
        except FileNotFoundError:
            reserved = False
        if reserved:
            raise ValueError("Destination is a reserved SQLite sidecar of the source database.")
    occupied = [destination, *(Path(str(destination) + suffix) for suffix in SIDECARS)]
    if any(path.exists() or path.is_symlink() for path in occupied):
        raise FileExistsError("Destination database or SQLite sidecar already exists.")

    with TemporaryDirectory(prefix=".inbox-maintenance-", dir=destination.parent) as directory:
        staged = Path(directory) / "inbox.sqlite3"
        staged.touch(mode=0o600, exist_ok=False)
        sqlite_backup(source, staged)
        with closing(sqlite3.connect(staged)) as db:
            checked(db)
            db.execute("PRAGMA journal_mode=DELETE")
        report = {"integrity": "ok"}
        if upgrade:
            # Compare to the exact bytes snapshotted above, even if the source
            # is still being written by a separate inbox process.
            baseline = staged.with_name("before.sqlite3")
            sqlite_backup(staged, baseline)
            store = Store(staged)
            for topic_id in store.topic_ids():
                store.for_topic(topic_id).refresh_triage(history=True)
            report = reconcile(baseline, staged, upgrade=True)
            if not report["matches"]:
                raise ValueError("Upgraded snapshot did not match the original inbox records.")
            with closing(sqlite3.connect(staged)) as db:
                db.execute("PRAGMA journal_mode=DELETE")
            report.update(integrity="ok", rule_version=VERSION)
        with staged.open("rb") as file:
            os.fsync(file.fileno())
        if any(path.exists() or path.is_symlink() for path in occupied[1:]):
            raise FileExistsError("Destination SQLite sidecar already exists.")
        # A concurrent command cannot replace a destination that has appeared.
        os.link(staged, destination)
        dir_fd = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    return report


def apply_publication_types(path, metadata_path):
    """Read a local publication-type export and update an already upgraded copy."""
    raw = json.loads(metadata_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not raw:
        raise ValueError("Publication-type input must be a nonempty JSON array.")
    records = {}
    for row in raw:
        if not isinstance(row, dict) or set(row) != {"pmid", "publication_types"}:
            raise ValueError("Each record must have pmid and publication_types fields.")
        pmid, types = row["pmid"], row["publication_types"]
        if not isinstance(pmid, str) or not re.fullmatch(r"[1-9][0-9]*", pmid) or pmid in records:
            raise ValueError("PMIDs must be unique positive decimal strings.")
        if not isinstance(types, list) or any(not isinstance(value, str) or not value.strip() for value in types):
            raise ValueError("publication_types must be an array of nonblank strings.")
        records[pmid] = normalize_publication_types(types)
    uri = path.expanduser().resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        if schema(db)[1] != SCHEMA_VERSION:
            raise ValueError("Upgrade the inbox copy before applying publication types.")
        return Store.apply_publication_types(db, records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    actions = {"backup": "snapshot a database, including committed WAL transactions",
               "upgrade": "migrate and reconcile an isolated copy with title rules",
               "restore": "copy a verified backup into a new file",
               "reconcile": "compare an original snapshot and a prepared database",
               "status": "summarize the stored topic, run, watermark, and tracking state"}
    for name, explanation in actions.items():
        command = commands.add_parser(name, help=explanation)
        command.add_argument("source", type=Path)
        if name != "status":
            command.add_argument("destination", type=Path)
        if name == "reconcile":
            command.add_argument("--upgrade", action="store_true",
                                 help="require the current schema and complete current title-rule coverage")
        if name == "status":
            command.add_argument("--topic", type=int, default=1,
                                 help="select persistent topic identity")
    metadata = commands.add_parser("apply-publication-types", help="apply local publication types by exact PMID")
    metadata.add_argument("source", type=Path, help="upgraded SQLite copy to update")
    metadata.add_argument("metadata", type=Path, help="local JSON array of PMID and publication types")
    for name, explanation in (("snapshot-backup", "capture a dated online backup"),
                              ("snapshot-check", "verify the 24-hour recovery window in isolation")):
        command = commands.add_parser(name, help=explanation)
        command.add_argument("--config", required=True, type=Path, help="local snapshot settings JSON")
    options = parser.parse_args()
    try:
        if options.command in ("snapshot-backup", "snapshot-check"):
            from .snapshot_freshness import backup, check, load_config

            settings = load_config(options.config)
            report, exit_code = (backup if options.command == "snapshot-backup" else check)(*settings)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return exit_code
        if options.command == "status":
            report = status(options.source, topic_id=options.topic)
        elif options.command == "reconcile":
            report = reconcile(options.source, options.destination, upgrade=options.upgrade)
        elif options.command == "apply-publication-types":
            report = apply_publication_types(options.source, options.metadata)
        else:
            report = copy_database(options.source, options.destination, upgrade=options.command == "upgrade")
    except (sqlite3.Error, OSError, ValueError) as error:
        parser.exit(1, f"{options.command}: {error}\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(report.get("matches") is False)


if __name__ == "__main__":
    raise SystemExit(main())
