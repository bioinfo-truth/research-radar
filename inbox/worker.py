"""Collect PubMed windows and one-hop citations, resuming committed work."""

import json
import logging
import sqlite3
import time
from datetime import date
from threading import Event

from research.m0.collection.verify import IncompleteWindow

from .citations import MAX_RECORDS, CitationError, CitationClient
from .pubmed import BATCH_SIZE
from .store import FINISHED_TASKS, TOPIC_IDS, TRACKING_INTERVAL

MAX_PAGES = 100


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


def _outcome(state):
    if state.get("truncated"):
        return "truncated"
    if state.get("degraded"):
        return "incomplete"
    return "complete"


def _readonly(error):
    message = str(error).lower()
    return "readonly" in message or "read-only" in message


def collect_citations(store, client, run):
    """Run each (seed, source, direction) query; a failed query is recorded and skipped."""
    run_id = run["id"]
    stopped = set()
    for task in store.citation_tasks(run_id):
        source, direction = task["source"], task["direction"]
        if task["state"] in FINISHED_TASKS or task["state"] == "failed" or source in stopped:
            continue
        seed_id = task["seed_id"]
        state = json.loads(task["cursor"]) if task["cursor"] else None
        try:
            if state is None:
                seed = {"pmid": task["seed_pmid"], "doi": task["seed_doi"]}
                handle = client.handle(seed, source, direction)
                state = {"handle": handle, "next": None, "fetched": 0,
                         "total": None, "truncated": False, "done": False, "pages": 0}
                store.save_citation_cursor(run_id, seed_id, source, direction, state)
            if not state.get("done"):
                while True:
                    page = client.page(source, state["handle"], direction, state.get("next"))
                    state["pages"] = state.get("pages", 0) + 1
                    state["fetched"] += len(page.records)
                    if page.total is not None:
                        if state["total"] is not None and page.total != state["total"]:
                            state["degraded"] = True
                            state["note"] = "来源报告总数在分页期间变化，无法核对覆盖。"
                        state["total"] = page.total
                    if page.truncated:
                        state["truncated"] = True
                    if page.next_cursor is not None and page.next_cursor == state.get("next"):
                        state["truncated"] = True
                        state["note"] = "来源分页游标重复，已停止本组查询。"
                        state["done"] = True
                        state["next"] = None
                    elif state["pages"] >= MAX_PAGES and page.next_cursor is not None:
                        state["truncated"] = True
                        state["note"] = f"分页超过 {MAX_PAGES} 页上限，已停止本组查询。"
                        state["done"] = True
                        state["next"] = None
                    if page.degraded:
                        state["degraded"] = True
                        state["note"] = "书目补全未完成，部分候选缺少 DOI 或可核实日期。"
                    if not state["done"]:
                        if page.next_cursor is None or state["fetched"] >= MAX_RECORDS:
                            if page.next_cursor is not None:
                                state["truncated"] = True
                            state["done"] = True
                            state["next"] = None
                        else:
                            state["next"] = page.next_cursor
                    store.stage_citation(run_id, seed_id, source, direction, page.records, state)
                    if state["done"]:
                        break
            store.publish_citation_task(run_id, seed_id, source, direction, _outcome(state),
                                       state.get("note"))
        except CitationError as error:
            store.fail_citation_task(run_id, seed_id, source, direction, str(error))
            if error.kind == "auth":
                store.stop_citation_source(run_id, source, "来源拒绝访问，已停止同类请求。")
                stopped.add(source)
        except Exception as error:
            if isinstance(error, sqlite3.OperationalError) and _readonly(error):
                raise
            logging.exception("Citation task failed for run %s %s %s %s",
                              run_id, seed_id, source, direction)
            store.fail_citation_task(run_id, seed_id, source, direction,
                                     "引文采集出现内部错误，可继续此任务。")
    store.finish_citation(run_id)


class Worker:
    def __init__(self, store, client, interval, citations=None, *, model=None, offline=False,
                 tracking_interval=TRACKING_INTERVAL):
        self.store = store
        self.client = client
        self.citations = citations if offline else (citations or CitationClient())
        self.interval = interval
        self.tracking_interval = 0 if offline else tracking_interval
        self.model = model
        self.offline = offline
        self.wake = Event()
        self.stop = Event()

    def run(self, *, tracking_once=False):
        next_tick = time.monotonic() + self.interval
        scope = self.store.topic_id if tracking_once else None
        topic_ids = (scope,) if tracking_once else TOPIC_IDS
        next_tracking = dict.fromkeys(topic_ids, 0)
        topics = [self.store.for_topic(topic_id) for topic_id in topic_ids]
        next_screening = 0
        prefer_citation = False
        while not self.stop.is_set():
            self.wake.clear()
            try:
                if self.tracking_interval:
                    for topic in topics:
                        if time.time() >= next_tracking[topic.topic_id]:
                            next_tracking[topic.topic_id] = topic.schedule_tracking(self.tracking_interval)
                if not self.offline and self.interval and time.monotonic() >= next_tick:
                    for topic in topics:
                        topic.enqueue("incremental")
                    next_tick = time.monotonic() + self.interval
                citation = self.store.claim_citation(topic_id=scope) if not self.offline and prefer_citation else None
                job = self.store.claim(topic_id=scope) if not self.offline and not citation else None
                if not self.offline and not prefer_citation and not job:
                    citation = self.store.claim_citation(topic_id=scope)
            except sqlite3.OperationalError as error:
                if not _readonly(error):
                    raise
                logging.error("Database is read-only; stopping collection: %s", error)
                self.stop.set()
                break
            if job:
                try:
                    collect(self.store, self.client, job)
                except IncompleteWindow as error:
                    self.store.fail(job["id"], str(error))
                except sqlite3.OperationalError as error:
                    if _readonly(error):
                        logging.error("Database is read-only; stopping collection: %s", error)
                        self.stop.set()
                        break
                    logging.exception("Collection failed for run %s", job["id"])
                    self.store.fail(job["id"], "采集出现内部错误，可继续此任务。")
                except Exception:
                    logging.exception("Collection failed for run %s", job["id"])
                    self.store.fail(job["id"], "采集出现内部错误，可继续此任务。")
                self.store.for_topic(job["topic_id"]).refresh_triage()
                prefer_citation = True
                continue
            if citation:
                try:
                    collect_citations(self.store, self.citations, citation)
                except sqlite3.OperationalError as error:
                    if _readonly(error):
                        logging.error("Database is read-only; stopping collection: %s", error)
                        self.stop.set()
                        break
                    logging.exception("Citation run failed: %s", citation["id"])
                    self.store.fail_citation(citation["id"], "引文采集出现内部错误，可继续此任务。")
                except Exception:
                    logging.exception("Citation run failed: %s", citation["id"])
                    self.store.fail_citation(citation["id"], "引文采集出现内部错误，可继续此任务。")
                self.store.for_topic(citation["topic_id"]).refresh_triage()
                if tracking_once and citation["scheduled_at"]:
                    return citation["id"]
                prefer_citation = False
                continue
            screened = False
            if self.model:
                for offset in range(len(topics)):
                    index = (next_screening + offset) % len(topics)
                    if topics[index].screen_one(self.model):
                        next_screening = (index + 1) % len(topics)
                        screened = True
                        break
            if screened:
                continue
            waits = [1]
            if self.interval and not self.offline:
                waits.append(max(0, next_tick - time.monotonic()))
            if self.tracking_interval:
                waits.append(max(0, min(next_tracking.values()) - time.time()))
            self.wake.wait(min(waits))
