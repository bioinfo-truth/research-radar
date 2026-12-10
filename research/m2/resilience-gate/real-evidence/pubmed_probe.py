import argparse
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


ENDPOINT = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
TOPIC = '(bibliometric*[Title/Abstract] OR "citation analysis"[Title/Abstract])'
CAP = 10_000
SPACING = 1.25
MAX_BYTES = 65_536
TIMEOUT = 12
WIDE = ("1990/01/01", "2025/12/31")
A = ("2025/10/01", "2025/10/02")
B = ("2025/10/03", "2025/10/04")
COMBINED = (A[0], B[1])


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Probe:
    def __init__(self, receipt):
        self.opener = build_opener(NoRedirects)
        self.receipt = receipt
        self.contact = os.getenv("RR_EUTILS_CONTACT_EMAIL")
        self.prior_start = None

    def sample(self, name, window, offset, limit):
        if not 0 <= offset < offset + limit <= CAP:
            raise ValueError("probe request would exceed the documented retrieval boundary")
        args = {"db": "pubmed", "retmode": "json", "usehistory": "n", "retstart": offset, "retmax": limit,
                "tool": "ResearchRadarContractProbe", "term": f"{TOPIC} AND {window[0]}:{window[1]}[crdt]"}
        if self.contact:
            args["email"] = self.contact
        request = Request(ENDPOINT + "?" + urlencode(args), headers={"User-Agent": "ResearchRadarContractProbe/1.0"})
        if self.prior_start is not None:
            time.sleep(max(0, SPACING - (time.monotonic() - self.prior_start)))
        started = time.monotonic()
        item = {"name": name, "date_field": "crdt", "inclusive_dates": list(window), "retstart": offset,
                "retmax": limit, "started_at_utc": now()}
        if self.prior_start is not None:
            item["start_spacing_s"] = round(started - self.prior_start, 4)
        self.prior_start = started
        self.receipt["samples"].append(item)
        try:
            with self.opener.open(request, timeout=TIMEOUT) as response:
                item["http"] = response.status
                raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("response exceeded the bounded read limit")
            item["response_bytes"] = len(raw)
            item["response_sha256"] = hashlib.sha256(raw).hexdigest()
            payload = json.loads(raw)
            record = payload["esearchresult"]
            if int(record["retstart"]) != offset:
                raise ValueError("ESearch echoed a different retstart")
            ids = record["idlist"]
            if not isinstance(ids, list) or len(ids) > limit or not all(isinstance(x, str) and x.isascii() and x.isdigit() for x in ids):
                raise ValueError("unexpected ESearch identifier list")
            reported_count = int(record["count"])
            if reported_count < 0:
                raise ValueError("negative ESearch count")
            item.update(outcome="observed", reported_count=reported_count, returned=len(ids), pmids=ids,
                        provider_warning=bool(record.get("warninglist")),
                        provider_error=bool(record.get("errorlist") or record.get("ERROR") or payload.get("error")))
            if item["provider_error"]:
                item["outcome"] = "provider_error"
                return None
            return item
        except HTTPError as exc:
            item.update(outcome="http_error", http=exc.code)
        except URLError as exc:
            item.update(outcome="transport_error", error_class=type(exc.reason).__name__, reason=str(exc.reason)[:400])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            item.update(outcome="error", error_class=type(exc).__name__, reason=str(exc)[:400])
        finally:
            item["elapsed_s"] = round(time.monotonic() - started, 4)
        return None


def run(receipt):
    probe = Probe(receipt)
    wide = probe.sample("wide", WIDE, 0, 2)
    if wide is None:
        return
    receipt["checks"]["wide_reported_above_cap"] = wide["reported_count"] > CAP
    if wide["reported_count"] >= CAP:
        boundary = probe.sample("wide_last_allowed_page", WIDE, CAP - 2, 2)
        if boundary is None:
            if receipt["samples"][-1].get("http") not in (200, 400):
                return
        else:
            receipt["checks"]["documented_boundary_returned"] = boundary["returned"]
    first = probe.sample("narrow_a_first_page", A, 0, 2)
    if first is None:
        return
    next_page = probe.sample("narrow_a_second_page", A, 2, 2)
    if next_page is None:
        return
    second = probe.sample("narrow_b_first_page", B, 0, 2)
    if second is None:
        return
    combined = probe.sample("narrow_combined_count_sample", COMBINED, 0, 1)
    if combined is None:
        return
    receipt["checks"].update(
        narrow_a_count_stable=first["reported_count"] == next_page["reported_count"],
        narrow_a_sample_pages_disjoint=not bool(set(first["pmids"]) & set(next_page["pmids"])),
        adjacent_narrow_counts=first["reported_count"] + second["reported_count"],
        combined_narrow_count=combined["reported_count"],
        adjacent_counts_match_combined=first["reported_count"] + second["reported_count"] == combined["reported_count"],
        complete_window_enumeration=False,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run at most six small PubMed ESearch requests.")
    parser.add_argument("output", type=Path)
    options = parser.parse_args()
    receipt = {"endpoint": ENDPOINT, "topic": TOPIC, "cap_used": CAP, "minimum_start_spacing_s": SPACING,
               "request_budget": 6, "python": sys.version.split()[0], "api_key_used": False,
               "developer_contact_supplied": bool(os.getenv("RR_EUTILS_CONTACT_EMAIL")),
               "samples": [], "checks": {}}
    with options.output.open("x") as output:
        run(receipt)
        json.dump(receipt, output, sort_keys=True, indent=2)
        output.write("\n")
    raise SystemExit(any(sample["outcome"] != "observed" for sample in receipt["samples"]))
