"""Replay two completed snapshot databases in a fresh inbox without network collection."""

import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from .store import FIELDS, Store
from .triage_model import LocalModel
from .web import effective_tier


def copy_snapshot(source, target):
    if Path(str(source) + "-wal").exists() and Path(str(source) + "-wal").stat().st_size:
        raise ValueError("冻结快照仍有 WAL 内容，请先提供已检查点的只读副本。")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro&immutable=1", uri=True)) as original:
        with closing(sqlite3.connect(target)) as output:
            original.backup(output)


def import_search(store, search):
    """Give the PubMed revision a new ID and keep the original search evidence."""
    with search.connection() as source, store.connection(write=True) as target:
        topic = search.topic(source)
        version = target.execute(
            "INSERT INTO topic(name,scope,criteria,query,start,end) VALUES (?,?,?,?,?,?)",
            tuple(topic[field] for field in FIELDS),
        ).lastrowid
        if source.execute("SELECT 1 FROM run WHERE state!='complete' OR version!=?", (topic["version"],)).fetchone():
            raise ValueError("PubMed 快照需为单版本，且所有轮次均已完成。")
        run_ids = {}
        for run in source.execute("SELECT * FROM run ORDER BY id"):
            row = dict(run)
            old_id = row.pop("id")
            row["version"] = version
            columns = ",".join(row)
            values = ",".join("?" for _ in row)
            run_id = target.execute(f"INSERT INTO run({columns}) VALUES ({values})", tuple(row.values())).lastrowid
            run_ids[old_id] = run_id
            target.executemany("INSERT INTO batch(run_id,offset,sha) VALUES (?,?,?)", (
                (run_id, batch["offset"], batch["sha"])
                for batch in source.execute("SELECT offset,sha FROM batch WHERE run_id=?", (old_id,))
            ))
        for row in source.execute("SELECT * FROM checkpoint WHERE version=?", (topic["version"],)):
            target.execute("INSERT INTO checkpoint VALUES (?,?)", (version, row["end"]))
        for paper in source.execute("SELECT * FROM work ORDER BY id"):
            ids = search._identifiers(source, paper["id"])
            record = SimpleNamespace(source="pubmed", source_key=None, pmid=ids["pmid"], doi=ids.get("doi"),
                                     title=paper["title"], date=paper["date"], date_basis=paper["date_basis"],
                                     sort_date=paper["sort_date"], journal=paper["journal"], url=paper["url"])
            linked, _, _ = store._resolve(target, record)
            work = store._find_work(target, "pmid", record.pmid)
            if work is None or len(linked) != 1:
                raise ValueError("离线回放发现跨快照标识冲突，需核对输入。")
            work_id = work["id"]
            store._merge_metadata(target, work, record)
            store._attach(target, 1, work_id)
            if paper["first_observation_unknown"]:
                target.execute("UPDATE topic_work SET observation_unknown=1 WHERE topic_id=1 AND work_id=?",
                               (work_id,))
            if paper["decision"] != "pending":
                membership = store._membership(target, work_id)
                store._remember_reading(target, membership)
                target.execute("INSERT INTO reading_event(work_id,origin_id,decision) VALUES (?,?,?)",
                               (work_id, work_id, paper["decision"]))
                if membership["decision"] == "pending":
                    target.execute("UPDATE topic_work SET decision=? WHERE topic_id=1 AND work_id=?",
                                   (paper["decision"], work_id))
                elif membership["decision"] != paper["decision"]:
                    target.execute("UPDATE topic_work SET reading_conflict=1 WHERE topic_id=1 AND work_id=?",
                                   (work_id,))
            store._sync_legacy_a(target, work_id)
            target.executemany("INSERT INTO discovery(run_id,work_id) VALUES (?,?)", (
                (run_ids[path["run_id"]], work_id)
                for path in source.execute("SELECT run_id FROM discovery WHERE work_id=?", (paper["id"],))
            ))
    return version


def prepare(db, pubmed, citations):
    if db in (pubmed, citations) or (db.exists() and any(db.samefile(p) for p in (pubmed, citations))):
        raise ValueError("输出库必须与两个输入快照分开。")
    receipt = {key: snapshot_digest(path) for key, path in (("pubmed", pubmed), ("citations", citations))}
    db.parent.mkdir(parents=True, exist_ok=True)
    if not db.exists():
        with tempfile.TemporaryDirectory(dir=db.parent) as temporary:
            imported = Path(temporary) / "combined.sqlite3"
            search = Path(temporary) / "pubmed.sqlite3"
            copy_snapshot(citations, imported)
            copy_snapshot(pubmed, search)
            store = Store(imported)
            version = import_search(store, Store(search))
            with store.connection(write=True) as connection:
                if connection.execute("SELECT 1 FROM citation_run WHERE state IN ('queued','running')").fetchone():
                    raise ValueError("引文快照需结束所有轮次。")
                connection.execute("CREATE TABLE offline_snapshot(receipt TEXT NOT NULL, active_version INTEGER)")
                connection.execute("INSERT INTO offline_snapshot VALUES (?,?)", (json.dumps(receipt), version))
            os.link(imported, db)
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
        saved = connection.execute("SELECT * FROM offline_snapshot").fetchone()
        current = connection.execute("SELECT max(version) FROM topic").fetchone()[0]
    if not saved or json.loads(saved[0]) != receipt or saved[1] != current:
        raise ValueError("当前试用库与冻结输入或回放课题版本不符。")
    return Store(db), receipt


def snapshot_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def summarize(store, model_version, receipt):
    topic, _, papers, _, paths, _ = store.view("all", history=True, model_version=model_version)
    candidates, engines, failures = Counter(), Counter(), Counter()
    layers = {key: Counter() for key in ("rules", "model_raw", "model_grounded", "visible")}
    for paper in papers:
        path = paths.get(paper["id"], ())
        candidates.update({row.get("source", "pubmed") for row in path})
        candidates.update({"citations"} if any(row["kind"] == "citation" for row in path) else set())
        screening = paper["triage"]
        layers["rules"][screening["rule"]["tier"]] += 1
        if model := screening.get("model"):
            if raw := json.loads(model["basis"]).get("model_judgment"):
                layers["model_raw"][raw["tier"]] += 1
                layers["model_grounded"][model["tier"]] += 1
        layers["visible"][effective_tier(paper)] += 1
        engines[screening["auto"]["engine"]] += 1
        if failure := screening["error"]:
            failures[failure] += 1
    with store.connection() as connection:
        row_counts = {table: connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                      for table in ("discovery", "citation_path")}
    return {"sha256": receipt, "active_version": topic["version"], "candidates": dict(candidates),
            "merged": len(papers), "paths": row_counts, "tiers": layers,
            "engines": dict(engines), "failures": dict(failures)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pubmed-snapshot", type=Path, required=True)
    parser.add_argument("--citation-snapshot", type=Path, required=True)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--model-url")
    parser.add_argument("--model-name")
    parser.add_argument("--retry", action="store_true")
    options = parser.parse_args()
    try:
        if bool(options.model_url) != bool(options.model_name):
            raise ValueError("--model-url 和 --model-name 需同时指定。")
        model = LocalModel(options.model_url, options.model_name) if options.model_url else None
        store, receipt = prepare(options.db.resolve(), options.pubmed_snapshot.resolve(),
                                 options.citation_snapshot.resolve())
        version = store.view("all", history=True)[0]["version"]
        model_version = model.version if model else None
        if options.retry:
            store.retry_triage(version, model_version)
        if model:
            while store.screen_one(model, version=version):
                pass
        print(json.dumps(summarize(store, model_version, receipt), ensure_ascii=False, indent=2))
    except (ValueError, sqlite3.Error, OSError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
