"""Collect and resume a pinned PubMed window, with an optional wall-clock tick."""

import json
import logging
import time
from datetime import date
from threading import Event

from research.m0.collection.verify import IncompleteWindow

from .pubmed import BATCH_SIZE


def collect(store, client, job):
    run_id = job["id"]
    if job["pmids"] is None:
        pmids, sha = client.search(
            job["query"], date.fromisoformat(job["start"]), date.fromisoformat(job["end"]), job["kind"],
        )
        store.snapshot(run_id, pmids, sha)
    else:
        pmids = json.loads(job["pmids"])
    for offset in range(job["next_offset"], len(pmids), BATCH_SIZE):
        papers, sha = client.summaries(pmids[offset:offset + BATCH_SIZE])
        store.stage(run_id, offset, papers, sha)
    store.complete(run_id)


class Worker:
    def __init__(self, store, client, interval):
        self.store = store
        self.client = client
        self.interval = interval
        self.wake = Event()
        self.stop = Event()

    def run(self):
        next_tick = time.monotonic() + self.interval
        while not self.stop.is_set():
            self.wake.clear()
            if self.interval and time.monotonic() >= next_tick:
                self.store.enqueue("incremental")
                next_tick = time.monotonic() + self.interval
            job = self.store.claim()
            if not job:
                self.wake.wait(min(1, max(0, next_tick - time.monotonic())) if self.interval else 1)
                continue
            try:
                collect(self.store, self.client, job)
            except IncompleteWindow as error:
                self.store.fail(job["id"], str(error))
            except Exception:
                logging.exception("Collection failed for run %s", job["id"])
                self.store.fail(job["id"], "采集出现内部错误，可继续此任务。")
