"""Freeze included topic evidence and deliver a reproducible analysis locally."""

import argparse
from collections import defaultdict
import fcntl
import hashlib
import json
import math
import sqlite3
from pathlib import Path
import time

from .analysis_evidence import freeze_input, group_keys
from .maintenance import read_snapshot, schema
from .store import Store, TOPIC_IDS


MODES = ("type", "source")
BATCH_SIZE = 100
COUNTING = {
    "type": "一级类型每篇计一次，分类待核单列。每个标签内按篇去重，多标签可跨组，无标签计入 unknown。",
    "source": "按课题内发现来源分组。同一来源多次发现只计一篇，多来源可跨组，无已核来源计入 unknown。",
}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def delivery_id_for(input_id, mode):
    return digest(["topic-analysis-v1", input_id, mode])


def freeze(store, library=None):
    if store.read_only:
        raise PermissionError("固定交付输入需要负责人权限。")
    with store.connection(write=True) as db:
        document = freeze_input(db, store, library)
        input_id = digest(document)
        db.execute("INSERT INTO analysis_input VALUES (?,?,?) ON CONFLICT(id) DO NOTHING",
                   (input_id, store.topic_id, canonical(document)))
    return input_id


def result_document(document, input_id, mode, members):
    groups = defaultdict(list)
    for dimension, key, work_id in members:
        groups[dimension, key].append(work_id)
    return {
        "schema": 1, "input_id": input_id, "delivery_id": delivery_id_for(input_id, mode),
        "topic_id": document["topic_id"], "topic_name": document["topic_name"],
        "topic_version": document["topic_version"], "mode": mode, "counting": COUNTING[mode],
        "work_count": len(document["works"]),
        "groups": [{"dimension": dim, "key": key, "count": len(ids), "work_ids": sorted(ids)}
                   for (dim, key), ids in sorted(groups.items())],
        "references": document["works"],
    }


def memberships(works, mode):
    for work in works:
        for dimension, key in group_keys(work, mode):
            yield dimension, key, work["work_id"]


def deliver(store, input_id, mode, *, timeout=None):
    """Commit each batch and its cursor together. A receipt also commits its local notice."""
    if store.read_only:
        raise PermissionError("处理交付需要负责人权限。")
    if mode not in MODES or timeout is not None and (not math.isfinite(timeout) or timeout < 0):
        raise ValueError("无效的分析方式或时限。")
    deadline = None if timeout is None else time.monotonic() + timeout
    delivery_id = delivery_id_for(input_id, mode)
    with store.connection() as db:
        row = db.execute("SELECT document FROM analysis_input WHERE topic_id=? AND id=?",
                         (store.topic_id, input_id)).fetchone()
        if row is None:
            raise LookupError("当前课题没有此输入。")
        document = json.loads(row["document"])
    works = document["works"]
    while True:
        with store.connection(write=True) as db:
            db.execute("""INSERT INTO analysis_delivery(id,input_id,mode) VALUES (?,?,?)
                          ON CONFLICT(input_id,mode) DO NOTHING""", (delivery_id, input_id, mode))
            row = db.execute("SELECT next_index,receipt FROM analysis_delivery WHERE id=?", (delivery_id,)).fetchone()
            if row["receipt"]:
                receipt = json.loads(row["receipt"])
                break
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("分析达到时限，使用相同输入和分析方式续跑。")
            start = row["next_index"]
            if start < len(works):
                batch = works[start:start + BATCH_SIZE]
                db.executemany("INSERT INTO analysis_group_member VALUES (?,?,?,?)",
                               ((delivery_id, *member) for member in memberships(batch, mode)))
                db.execute("UPDATE analysis_delivery SET next_index=? WHERE id=?", (start + len(batch), delivery_id))
            else:
                receipt = {"delivery_id": delivery_id, "input_id": input_id, "topic_id": store.topic_id,
                           "mode": mode, "work_count": len(works), "notification_id": delivery_id}
                db.execute("INSERT INTO analysis_notification(delivery_id) VALUES (?)", (delivery_id,))
                db.execute("UPDATE analysis_delivery SET receipt=? WHERE id=?", (canonical(receipt), delivery_id))
                break
    with store.connection() as db:
        rows = db.execute("SELECT dimension,label,work_id FROM analysis_group_member WHERE delivery_id=?", (delivery_id,))
        return result_document(document, input_id, mode, rows), receipt


def main():
    parser = argparse.ArgumentParser(description="固定并分析隔离收件箱中单课题已收录文献。")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--topic", type=int, choices=TOPIC_IDS, required=True)
    subs = parser.add_subparsers(dest="command", required=True)
    capture = subs.add_parser("freeze", help="固定证据，输出输入 ID")
    capture.add_argument("--library", help="当前 Zotero 库，例如 users/42，仅使用本地绑定")
    run = subs.add_parser("deliver", help="处理或恢复同一交付，以 JSON 输出结果与回执")
    run.add_argument("input_id")
    run.add_argument("mode", choices=MODES)
    run.add_argument("--timeout", type=float, help="每批开始前检查的总时限（秒）")
    args = parser.parse_args()
    path = args.db.expanduser().resolve()
    if not path.is_file():
        parser.error("找不到收件箱数据库。")
    try:
        with path.with_suffix(path.suffix + ".lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                parser.exit(1, "此数据库正由其他负责人进程使用。请在隔离副本上运行。\n")
            with read_snapshot(path) as db:
                schema(db)
            store = Store(path).for_topic(args.topic)
            if args.command == "freeze":
                print(freeze(store, args.library))
            else:
                result, receipt = deliver(store, args.input_id, args.mode, timeout=args.timeout)
                print(json.dumps({"result": result, "receipt": receipt}, indent=2, ensure_ascii=False, sort_keys=True))
    except (ValueError, LookupError, TimeoutError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
