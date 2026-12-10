"""Offline probe of the resident PubMed client at a fixed commit. No network requests.

Run against an extracted copy of the resident commit, for example:

    git archive 8f78cd2 | tar -x -C /tmp/rr-8f78cd2
    python3 probe_resident_pubmed.py --root /tmp/rr-8f78cd2 --out receipt.json

The probe drives the real ``inbox.pubmed.PubMed`` client, the real SQLite store and
the real worker through a synthetic transport. It records the exact ESearch and
ESummary parameters the client issues, then asserts what the durable state looks
like after a saturated window, a short page, a missing summary batch, and a
complete window.
"""

import argparse
import json
import platform
import socket
import sys
import tempfile
from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path


class NoNetwork(socket.socket):
    """Fail every outbound connection so the probe cannot reach a provider."""

    def connect(self, *args, **kwargs):
        raise AssertionError("network disabled: the probe must stay offline")

    def connect_ex(self, *args, **kwargs):
        raise AssertionError("network disabled: the probe must stay offline")


socket.socket = NoNetwork

FILES = ("inbox/pubmed.py", "inbox/store.py", "inbox/worker.py",
         "research/m0/collection/verify.py")
ONE_DAY = timedelta(days=1)


def file_digests(root):
    return {name: sha256((root / name).read_bytes()).hexdigest() for name in FILES}


def topic_end(store):
    with store.connection() as db:
        row = db.execute("SELECT end FROM topic ORDER BY version DESC LIMIT 1").fetchone()
    return str(date.fromisoformat(row["end"]) + ONE_DAY)


def durable(store):
    """Read the facts a reviewer needs directly from the database, not from the API."""
    with store.connection() as db:
        run = db.execute("SELECT state,error,pmids,next_offset FROM run ORDER BY id DESC LIMIT 1").fetchone()
        counts = {table: db.execute("SELECT count(*) FROM " + table).fetchone()[0]
                  for table in ("work", "identifier", "discovery", "staging", "batch", "checkpoint")}
        checkpoint = [dict(row) for row in db.execute("SELECT * FROM checkpoint ORDER BY version")]
    return {"run": {"state": run["state"], "error": run["error"], "has_pmids": run["pmids"] is not None,
                    "next_offset": run["next_offset"]},
            "counts": counts, "checkpoint": checkpoint}


def requests_of(calls, endpoint):
    return [call for call in calls if call["endpoint"] == endpoint]


def page_params(call):
    params = call["params"]
    return {"retstart": params.get("retstart"), "retmax": params.get("retmax"),
            "ids": len(params["id"].split(",")) if "id" in params else None}


class Transport:
    """Synthetic E-utilities transport that keeps every request parameter."""

    def __init__(self, ids, reported=None, drop=()):
        self.ids = list(ids)
        self.reported = len(self.ids) if reported is None else reported
        self.calls = []
        self.drop = set(drop)

    def request(self, endpoint, params):
        self.calls.append({"endpoint": endpoint, "params": dict(params)})
        if endpoint == "esearch.fcgi":
            assert params["retstart"] == 0, "probe only covers the resident single-request path"
            return {"esearchresult": {"count": str(self.reported),
                                      "retstart": str(params["retstart"]),
                                      "idlist": list(self.ids)}}, "synthetic-esearch"
        ids = [pmid for pmid in params["id"].split(",") if pmid not in self.drop]
        rows = {pmid: {"uid": pmid, "title": f"Synthetic article {pmid}", "pubdate": "2025",
                       "sortpubdate": "2025/01/01 00:00", "source": "Synthetic"}
                for pmid in ids}
        return {"result": {"uids": ids, **rows}}, "synthetic-esummary"


def run_case(root, name, ids, reported=None, drop=(), retry=False):
    from inbox.demo import DEMO
    from inbox.pubmed import BATCH_SIZE, MAX_HITS, PubMed
    from inbox.store import Store
    from inbox.worker import collect
    from research.m0.collection.verify import IncompleteWindow

    class Client(PubMed):
        """Resident client with the transport replaced; request signatures are unchanged."""

        def __init__(self):
            PubMed.__init__(self)
            self.transport = Transport(ids, reported, drop)
            self.calls = self.transport.calls
            self.reported = self.transport.reported
            self.ids = self.transport.ids

        def request(self, endpoint, params):
            return self.transport.request(endpoint, params)

    directory = tempfile.TemporaryDirectory()
    store = Store(Path(directory.name) / "probe.sqlite3")
    store.save(DEMO)
    client = Client()
    result = {"case": name, "reported_count": client.reported, "identifiers": len(client.ids),
              "page_size": BATCH_SIZE, "max_hits": MAX_HITS}
    attempts = []

    def attempt():
        run_id = store.enqueue("backfill")
        job = store.claim()
        error = None
        try:
            collect(store, client, job)
        except IncompleteWindow as exception:
            error = str(exception)
        except Exception as exception:  # recorded, never silently swallowed
            error = f"{type(exception).__name__}: {exception}"
        before = len(attempts)
        if error is not None:
            store.fail(run_id, error)
        attempts.append({"run": run_id, "error": error,
                         "esearch": [page_params(call) for call in requests_of(client.calls, "esearch.fcgi")],
                         "esummary": [page_params(call) for call in requests_of(client.calls, "esummary.fcgi")]})
        client.transport.calls.clear()
        assert len(attempts) == before + 1
        return error

    attempt()
    if retry:
        attempt()
    result["attempts"] = attempts
    result["durable"] = durable(store)
    result["topic_end"] = topic_end(store)
    directory.cleanup()
    return result


def check(value, message):
    if not value:
        raise AssertionError(message)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, help="extracted tree of the resident commit")
    parser.add_argument("--commit", default="", help="40-character commit the tree was extracted from")
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    sys.path.insert(0, str(root))

    from inbox.pubmed import BATCH_SIZE, MAX_HITS

    scenarios = {}
    ids = [str(960000000 + offset) for offset in range(MAX_HITS + 1)]

    scenarios["saturated_window"] = run_case(root, "saturated_window", ids[:MAX_HITS], reported=MAX_HITS + 1)
    scenarios["short_page"] = run_case(root, "short_page", ids[:MAX_HITS - 1], reported=MAX_HITS)
    scenarios["complete_window"] = run_case(root, "complete_window", ids[:120], reported=120)
    scenarios["summary_batch_missing"] = run_case(root, "summary_batch_missing", ids[:120], reported=120,
                                                  drop={ids[60]})
    scenarios["retry_after_saturation"] = run_case(root, "retry_after_saturation", ids[:MAX_HITS],
                                                   reported=MAX_HITS + 1, retry=True)

    saturated = scenarios["saturated_window"]
    check("上限" in saturated["attempts"][0]["error"], "saturated window did not fail on the fixed cap")
    check(len(saturated["attempts"][0]["esearch"]) == 1, "resident client issued more than one ESearch")
    check(saturated["attempts"][0]["esearch"][0] == {"retstart": 0, "retmax": MAX_HITS, "ids": None},
          "resident ESearch parameters changed")
    check(not saturated["attempts"][0]["esummary"], "resident client fetched summaries for a saturated window")
    check(saturated["durable"]["counts"]["work"] == 0, "saturated window published works")
    check(saturated["durable"]["counts"]["checkpoint"] == 0, "saturated window advanced the watermark")

    short = scenarios["short_page"]
    check("未返回全部" in short["attempts"][0]["error"], "short page did not fail the completeness check")
    check(short["durable"]["counts"]["staging"] == 0, "short page staged partial results")
    check(short["durable"]["counts"]["checkpoint"] == 0, "short page advanced the watermark")

    complete = scenarios["complete_window"]
    check(complete["attempts"][0]["error"] is None, "complete window failed")
    check(len(complete["attempts"][0]["esearch"]) == 1, "complete window issued more than one ESearch")
    check([page["ids"] for page in complete["attempts"][0]["esummary"]] == [BATCH_SIZE, BATCH_SIZE, 20],
          "summary batches differ from the fixed batch size")
    check(complete["durable"]["counts"]["work"] == 120, "complete window did not publish every work")
    check(complete["durable"]["counts"]["discovery"] == 120, "complete window did not record every path")
    check(complete["durable"]["checkpoint"] == [{"version": complete["durable"]["checkpoint"][0]["version"],
                                                 "end": complete["topic_end"]}],
          "complete window did not advance the watermark to the exclusive end")

    missing = scenarios["summary_batch_missing"]
    check("书目批次缺失或重复" in missing["attempts"][0]["error"], "missing summary row was not detected")
    check(missing["durable"]["counts"]["staging"] == BATCH_SIZE, "first summary batch was not staged")
    check(missing["durable"]["counts"]["work"] == 0, "missing summary row published works")
    check(missing["durable"]["counts"]["checkpoint"] == 0, "missing summary row advanced the watermark")

    retried = scenarios["retry_after_saturation"]
    check([attempt["error"] for attempt in retried["attempts"]]
          == [saturated["attempts"][0]["error"]] * 2, "retry did not repeat the same closed outcome")
    check([len(attempt["esearch"]) for attempt in retried["attempts"]] == [1, 1],
          "retry did not issue exactly one fresh ESearch")
    check(retried["durable"]["counts"]["checkpoint"] == 0, "retry advanced the watermark")
    check(retried["durable"]["counts"]["work"] == 0, "retry published works")

    esearch = [page for case in scenarios.values() for attempt in case["attempts"]
               for page in attempt["esearch"]]
    receipt = {
        "checked_commit": args.commit,
        "root_files_sha256": file_digests(root),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "max_hits": MAX_HITS,
        "batch_size": BATCH_SIZE,
        "esearch_requests": len(esearch),
        "esearch_offsets": sorted({page["retstart"] for page in esearch}),
        "esearch_retmax": sorted({page["retmax"] for page in esearch}),
        "scenarios": scenarios,
        "assertions": "passed",
        "network_requests": 0,
    }
    text = json.dumps(receipt, ensure_ascii=False, indent=1, sort_keys=True)
    if args.out:
        Path(args.out).write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
