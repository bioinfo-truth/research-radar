"""Compare actual guest downloads on stdin against the offline Store export."""
import csv
import io
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from ..backfill_export import export_backfills
from ..store import Store
from ..test_backfill_export import Fixture, TOPIC
from ..worker import collect


def normalized(files):
    papers, runs = [list(csv.DictReader(io.StringIO(data))) for data in files]
    # IDs, version offsets and clocks belong to each independent environment.
    order = {run["batch_id"]: str(i) for i, run in enumerate(runs)}
    for run in runs:
        for key in ("topic_id", "version", "batch_id", "executed_at"):
            del run[key]
    for paper in papers:
        del paper["authors"]  # Not stored by the PubMed adapter.
        paper["batch_ids"] = [order[key] for key in paper["batch_ids"].split("|")]
    return papers, runs


def compare(downloads):
    with TemporaryDirectory() as directory:
        store = Store(Path(directory) / "exercise.db")
        receipt = store.register_topic("practice", TOPIC)
        topic = store.for_topic(receipt["topic_id"])
        batches = []
        for query in ("FMT", "随访"):
            version = topic.save(dict(TOPIC, query=query))
            batches.append(topic.enqueue("backfill", expected_version=version))
            collect(topic, Fixture(), topic.claim(topic_id=topic.topic_id))
        exports = export_backfills(topic, batches)
        if normalized(downloads) != normalized(data.decode() for data in exports):
            raise AssertionError("Guest downloads differ from offline collection")


if __name__ == "__main__":
    compare(json.load(sys.stdin))
