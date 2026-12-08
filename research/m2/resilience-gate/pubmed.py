from datetime import date, timedelta

from common import PROTOCOL, audit, events, require
from store import canonical_json, connect, digest
from verify import parse_page

ONE_DAY = timedelta(days=1)
CAP = PROTOCOL["pubmed"]["contract_cap"]


class IncompleteSearch(RuntimeError):
    pass


def period(case):
    start = date.fromisoformat(case["start"])
    return start, start + timedelta(days=len(case["daily_counts"]))


def request_params(start, end, offset, page_size):
    first = start.strftime("%Y/%m/%d")
    last = (end - ONE_DAY).strftime("%Y/%m/%d")
    return {"db": "pubmed", "retmode": "json", "term": f"public park bridge catalog AND {first}:{last}[crdt]",
            "retstart": offset, "retmax": page_size}


class ESearchFixture:
    def __init__(self, name, case):
        self.name = name
        self.days = {}
        start, _ = period(case)
        cursor = case["identity_origin"]
        for displacement, count in enumerate(case["daily_counts"]):
            self.days[start + timedelta(days=displacement)] = [str(value) for value in range(cursor, cursor + count)]
            cursor += count

    def call(self, args):
        topic, _, tagged_dates = args["term"].rpartition(" AND ")
        require(args["db"] == "pubmed" and topic == "public park bridge catalog" and tagged_dates.endswith("[crdt]"),
                "wrong fixture topic or date field")
        first, last = [date.fromisoformat(value.replace("/", "-")) for value in tagged_dates.removesuffix("[crdt]").split(":")]
        offset, size = args["retstart"], args["retmax"]
        require(0 <= offset < offset + size <= CAP, "request exceeds fixed ESearch retrieval budget")
        rows = [value for day, values in self.days.items() if first <= day <= last for value in values]
        if self.name == "overlap" and first == last == max(self.days):
            rows[0] = self.days[min(self.days)][-1]
        count = min(len(rows), CAP)
        page = rows[offset:offset + size]
        if self.name == "drift" and offset == size:
            count += 1
        if self.name == "truncated" and offset == size:
            page = page[:-1]
        return {"esearchresult": {"count": str(count), "retstart": str(offset), "idlist": page}}


def collect(fixture, start, end, page_size, trace):
    def read(first, last, offset):
        request = request_params(first, last, offset, page_size)
        payload = fixture.call(request)
        response_sha = digest(canonical_json(payload))
        count, rows, _ = parse_page("pubmed", payload, offset, response_sha)
        trace["requests"].append({"query": request["term"],
                                  "offset": offset, "returned": len(rows), "count": count, "sha256": response_sha})
        return count, rows

    def scan(first, last):
        count, rows = read(first, last, 0)
        if count < 0:
            raise IncompleteSearch("invalid_count")
        if count >= CAP:
            trace["splits"].append([str(first), str(last)])
            if last - first == ONE_DAY:
                raise IncompleteSearch("saturated_day")
            middle = first + timedelta(days=(last - first).days // 2)
            left = scan(first, middle)
            right = scan(middle, last)
            if left & right:
                raise IncompleteSearch("duplicate_across_windows")
            return left | right

        collected = set()
        for offset in range(0, count or 1, page_size):
            if offset:
                observed_count, rows = read(first, last, offset)
                if observed_count != count:
                    raise IncompleteSearch("count_drift")
            identifiers = {record.source_key for record in rows}
            if len(rows) != min(page_size, count - offset):
                raise IncompleteSearch("truncated_page")
            if len(identifiers) != len(rows) or identifiers & collected:
                raise IncompleteSearch("duplicate_within_window")
            collected.update(identifiers)
        trace["leaves"].append({"window": [str(first), str(last)], "complete_count": count})
        return collected

    return scan(start, end)


def snapshot(name):
    with connect() as conn:
        conn.read_only = True
        cursor = conn.execute("SELECT covered_until::text,generation FROM m2.search_cursor WHERE name=%s", (name,)).fetchone()
        ids = [row["pmid"] for row in conn.execute("SELECT pmid FROM m2.search_result WHERE name=%s ORDER BY pmid", (name,))]
    return cursor | {"count": len(ids), "ids_sha256": digest(canonical_json(ids))}


def publish(name, start, end, ids, fail_before_commit):
    with connect() as conn:
        cursor = conn.execute("SELECT * FROM m2.search_cursor WHERE name=%s FOR UPDATE", (name,)).fetchone()
        if cursor["covered_until"] == end:
            stored = {row["pmid"] for row in conn.execute("SELECT pmid FROM m2.search_result WHERE name=%s", (name,))}
            require(stored == ids, "replay changed the covered identifier set")
            audit(conn, "pubmed", "replay", name, {"count": len(ids)})
            return
        require(cursor["covered_until"] == start and cursor["generation"] == 0, "unexpected parent cursor state")
        conn.execute("INSERT INTO m2.search_result SELECT %s, unnest(%s::text[])", (name, sorted(ids)))
        conn.execute("UPDATE m2.search_cursor SET covered_until=%s,generation=generation+1 WHERE name=%s", (end, name))
        audit(conn, "pubmed", "complete", name, {"count": len(ids), "covered_until": str(end)})
        if fail_before_commit:
            raise IncompleteSearch("before_commit")


def attempt(name, case, fail_before_commit=False):
    start, end = period(case)
    trace = {"requests": [], "splits": [], "leaves": []}
    try:
        ids = collect(ESearchFixture(name, case), start, end, case["page_size"], trace)
        publish(name, start, end, ids, fail_before_commit)
        return trace | {"outcome": "complete"}
    except IncompleteSearch as error:
        with connect() as conn:
            audit(conn, "pubmed", "incomplete", name, {"reason": str(error), "window": [str(start), str(end)]})
        return trace | {"outcome": "incomplete", "reason": str(error)}


def verify_pubmed():
    receipts = {}
    for name, case in PROTOCOL["pubmed"]["cases"].items():
        start, end = period(case)
        with connect() as conn:
            conn.execute("INSERT INTO m2.search_cursor(name,covered_until) VALUES (%s,%s)", (name, start))
        before = snapshot(name)
        trial = attempt(name, case, fail_before_commit=name == "transaction")
        after = snapshot(name)
        result = {"before": before, "trial": trial, "after": after}
        if "failure" in case:
            require(trial["outcome"] == "incomplete" and trial["reason"] == case["failure"], f"wrong failure outcome for {name}")
            require(before == after, f"{name} published partial coverage")
        if "expected_count" in case:
            if name == "transaction":
                result["resume"] = attempt(name, case)
                require(result["resume"]["outcome"] == "complete", "rolled-back transaction did not resume")
                after = snapshot(name)
                result["after_resume"] = after
            count = case["expected_count"]
            expected_ids = sorted(str(case["identity_origin"] + sequence) for sequence in range(count))
            require(after == {"covered_until": str(end), "generation": 1, "count": count,
                              "ids_sha256": digest(canonical_json(expected_ids))}, f"independent identifier oracle failed for {name}")
            if "expected_leaves" in case:
                require([leaf["window"] for leaf in trial["leaves"]] == case["expected_leaves"], "date partition differs from oracle")
            result["replay"] = attempt(name, case)
            require(result["replay"]["outcome"] == "complete" and snapshot(name) == after, "duplicate search changed the durable result")
        receipts[name] = result
    return {"cases": receipts, "audit": events("pubmed"), "live_api_requests": 0}
