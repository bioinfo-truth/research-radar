"""Owner-side CSV export for synthetic PubMed backfills in an isolated Store.

Pass an already authorized, topic-scoped Store and explicit run IDs. A run
is one search, not an individual ESummary page. Search receipts are historical,
while bibliography and identifier review reflect current catalog corrections.
"""

import csv
import io
import json
import re
import unicodedata
from datetime import date, timedelta

from .pubmed import BATCH_SIZE

SOURCE = "合成 PubMed"
PAPERS = ("title", "authors", "year", "journal", "pmid", "doi", "source", "batch_ids")
SEARCHES = ("topic_id", "version", "batch_id", "source", "query", "date_basis",
            "start", "end", "executed_at", "state", "hit_count", "unique_count")


def _cell(value):
    if isinstance(value, str):
        for char in value:
            if char in "=+@-＝＋＠－" or char in "\t\r\n":
                return "'" + value
            if not char.isspace() and not unicodedata.category(char).startswith("C"):
                break
    return value


def _csv(header, rows):
    output = io.StringIO(newline="")
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    writer.writerow(header)
    for row in rows:
        writer.writerow(map(_cell, row))
    return output.getvalue().encode("utf-8")


def _published(db, run):
    """Check snapshot, page coverage and published membership before counting."""
    try:
        ids = json.loads(run["pmids"] or "null")
    except ValueError:
        return None
    if (not isinstance(ids, list) or not run["search_sha"] or not run["finished_at"]
            or run["next_offset"] != len(ids)
            or not all(isinstance(x, str) and re.fullmatch("[1-9][0-9]*", x) for x in ids)
            or len(set(ids)) != len(ids)):
        return None
    offsets = {row[0] for row in db.execute(
        "SELECT offset FROM batch WHERE run_id=? AND sha!=''", (run["id"],))}
    if offsets != set(range(0, len(ids), BATCH_SIZE)):
        return None
    rows = db.execute("""
        SELECT w.id,w.title,w.date,w.journal,w.identity,w.reader_merge_review,
               p.value AS pmid,d.value AS doi,e.confirmed AS doi_confirmed
        FROM discovery hit JOIN work w ON w.id=hit.work_id
        JOIN topic_work tw ON tw.work_id=w.id AND tw.topic_id=?
        JOIN identifier p ON p.work_id=w.id AND p.kind='pmid'
        LEFT JOIN identifier d ON d.work_id=w.id AND d.kind='doi'
        LEFT JOIN citation_identifier_evidence e ON e.kind='doi' AND e.value=d.value
        WHERE hit.run_id=? ORDER BY p.value
    """, (run["topic_id"], run["id"])).fetchall()
    if len(rows) == len(ids) and {row["pmid"] for row in rows} == set(ids):
        return rows
    return None


def export_backfills(store, batch_ids):
    """Return (papers_csv, searches_csv) as UTF-8 bytes for selected backfills.

    Failed or unfinished searches have blank counts. Only verified complete
    searches contribute papers. The existing PubMed adapter stores no authors.
    """
    if store.read_only:
        raise PermissionError("仅课题负责人可导出检索记录。")
    requested = list(batch_ids)
    if not requested or any(type(i) is not int or not 0 < i < 2**63 for i in requested):
        raise ValueError("请选择有效的回溯批次。")
    searches, works, batches = [], {}, {}
    with store.connection() as db:
        for batch in sorted(set(requested)):
            run = db.execute("""
                SELECT r.*,t.topic_id,t.query FROM run r JOIN topic t USING(version)
                WHERE t.topic_id=? AND r.kind='backfill' AND r.id=?
            """, (store.topic_id, batch)).fetchone()
            if run is None:
                raise ValueError("找不到所选课题的回溯批次。")
            state = run["state"]
            hits = unique = None
            if state == "complete":
                rows = _published(db, run)
                if rows is None:
                    state = "incomplete"
                else:
                    hits = len(rows)
                    unique = len({row["id"] for row in rows})
                    for row in rows:
                        works[row["id"]] = row
                        batches.setdefault(row["id"], []).append(str(batch))
            end = date.fromisoformat(run["end"]) - timedelta(days=1)
            finished = run["finished_at"]
            executed = finished.replace(" ", "T") + "Z" if finished else ""
            searches.append((store.topic_id, run["version"], batch, SOURCE, run["query"],
                             "crdt", run["start"], end, executed, state, hits, unique))

    papers = []
    for key, work in works.items():
        year = re.match(r"^([0-9]{4})(?![0-9])", work["date"])
        review = (work["identity"] == "review" or work["reader_merge_review"]
                  or work["doi_confirmed"] == 0)
        papers.append((work["title"], "", year[1] if year else "", work["journal"],
                       work["pmid"], "" if review else work["doi"],
                       SOURCE + ("（标识待核）" if review else ""), "|".join(batches[key])))
    return _csv(PAPERS, papers), _csv(SEARCHES, searches)
