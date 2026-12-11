# M0 C — PubMed and Europe PMC collection

This experiment uses only public bibliographic identifiers for the generic sleep-and-memory query. It retrieves no articles, abstracts, sequence data, or full-text links beyond any identifiers already present in an identifier-only response.

## Reproduce

Python 3.11 or later, standard library only. The 2026-12-08 trials used Python 3.13.13, SQLite 3.53.1, PubMed ESearch JSON response format 0.3, and Europe PMC REST 6.9. Run from the repository root. The first command is local-only. The second explicitly opts in to requests to the two official APIs and writes a new receipt. Run the live command once at a time on a shared network.

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s research/m0/collection -v
PYTHONDONTWRITEBYTECODE=1 python3 research/m0/collection/verify.py --live --receipt /tmp/rr-m0-collection-live.json
```

Use a fresh receipt filename on each run. The live script creates a unique private directory outside the checkout by default and prints its path locally. `--raw-parent` can select another private storage directory. The generated directory is mode 0700 and response objects are mode 0600. Keep that directory, response bodies, and its SQLite ledger out of the repository and public artifacts. The public receipt contains counts, pagination outcomes, window boundaries, request and response SHA-256 hashes, and an aggregate identifier-set hash. Live results and response hashes can change as providers revise their indices or serialization.

## Official query contract

| Provider | Bounded query | Pagination observed by the harness |
| --- | --- | --- |
| PubMed | `sleep[tiab] AND memory[tiab] AND YYYY/MM/DD:YYYY/MM/DD[crdt]` | ESearch JSON `retstart` and `retmax`, response count, offset, and unique `idlist` |
| Europe PMC | `TITLE_ABS:sleep AND TITLE_ABS:memory AND CREATION_DATE:[YYYY-MM-DD TO YYYY-MM-DD]` | REST search JSON `resultType=idlist`, first `cursorMark=*`, subsequent `nextCursorMark`, `hitCount`, and unique source/identifier pairs |

The harness defaults to explicit Europe PMC publication-date sorting `P_PDATE_D asc`. Run with `--europe-sort relevance` to omit `sort` and reproduce the original provider-default attempt. Both variants use the same selection predicate and page size. Explicit sorting is a test candidate for reducing cursor instability. [Europe PMC REST sorting documentation](https://dev.europepmc.org/RestfulWebService)

Provider-side date predicates use inclusive endpoints. Internally the experiment uses half-open provider calendar dates with an inclusive API upper bound equal to the end minus one day. PubMed creation and Europe PMC entry represent different indexing events and can yield different record sets. The experiment does not infer a provider-timezone conversion, identical relevance rules, or complete biomedical coverage.

The harness serializes requests with at least 0.55 seconds between starts and uses no API key. It retries an eligible HTTP/transport failure at most twice, waits at least the provider's `Retry-After`, and exits the window instead of retrying early when the wait exceeds 60 seconds. It stops before checkpointing on non-retryable HTTP, malformed or inconsistent payloads, truncated or repeated pagination, and more than 100 hits in this fixture. The latter bound keeps this experiment well beneath ESearch's 10,000-record PubMed limit. Production ingestion must choose provider-appropriate partitions, configure tool/contact policy and a shared rate limiter, and handle publication corrections and withdrawals explicitly. [NCBI usage limits and requirements](https://www.ncbi.nlm.nih.gov/books/NBK25497/?report=printable) · [NCBI ESearch pagination reference](https://www.ncbi.nlm.nih.gov/sites/books/NBK25499/) · [PubMed date-field help](https://pubmed.ncbi.nlm.nih.gov/help/) · [Europe PMC REST API](https://dev.europepmc.org/RestfulWebService) · [Europe PMC date-field reference](https://dev.europepmc.org/docs/EBI_Europe_PMC_Web_Service_Reference.pdf#page=61)

## Verification design

- Historical backfill loads the adjacent date windows `[2025-01-15,2025-01-18)` and `[2025-01-18,2025-01-21)`. Their intersection must be empty and their union must equal a separately queried `[2025-01-15,2025-01-21)` result for that provider.
- Incremental lookback begins two days before the committed watermark, at `[2025-01-19,2025-01-23)`. The intersection with the historical set must be nonempty. The additions must equal a separate query for `[2025-01-21,2025-01-23)`. Replaying the lookback must add zero papers and zero source observations and preserve the watermark.
- PubMed PMIDs and Europe PMC `MED` records with the same PMID share a canonical paper. Each provider retains its own observation and body-hash evidence. Other Europe PMC records use source-qualified identifiers. DOI/PMCID or preprint-to-journal matching needs separate evidence and is outside this fixture.
- Each source and frozen query version has a durable end-date checkpoint. The next window may overlap it, but cannot skip ahead. After every page validates and has been archived and read back, one SQLite transaction commits canonical keys, observations, evidence links, completed window, and the monotonic checkpoint. The independent provider can proceed if the other holds. A failed window restarts at its original first page; the experiment does not reuse an offset or opaque remote cursor after failure. An interrupted attempt may leave a private body without a committed reference.

## Local fault results

All 9 tests passed using an in-process request double, with no network calls from tests. They cover 429 plus timeout recovery on page two, honoring and deferring an excessive `Retry-After`, truncation with an unchanged failed-source checkpoint, exhausted retries followed by full-window restart, rollback inside the final write transaction followed by retry, count drift and duplicate page detection, evidence body integrity and zero-delta replay, rejection of a date gap, and a late-visible fixture identifier found only by including the older overlap. Failure cases use a separate database connection for readback where persistence is being checked. The suite injects exceptions and response faults and does not simulate OS process death or power loss.

## Live results

The [initial provider-default run](live-default-sort-receipt.json) completed PubMed successfully. Its historical partitions yielded 12 and 9 identifiers, and the independent three-page check returned their union of 21. The incremental query returned 11 identifiers, including 8 matched to the historical set and 3 added for new dates. Its replay added zero rows to every ledger table.

Europe PMC completed the two historical partitions with 10 and 4 identifiers. Its independent full-window check reported 14 hits but returned 15 rows across two pages, with one repeated MED ID. The harness rejected that check and held the Europe PMC watermark at the end of the last committed partition, 2025-01-21 exclusive. It did not proceed to live incremental testing for Europe PMC in this run. Independent readback of the private responses confirmed that the unique full-window set matched the already committed partitions. The historical cohorts shared 11 MED PMIDs and contained 24 distinct PMIDs. The two-source observation ledger independently confirmed 11 canonical papers with both sources. Five Europe PMC timeout attempts recovered within the bounded retries before the later pagination check failed. All 17 successful responses matched their recorded body hashes.

The [explicit publication-date sort run](live-sorted-receipt.json) passed both providers and the cross-source reconciliation. The same Europe PMC full-window query returned 8 and 6 distinct IDs on two pages, consistent with the independently collected partitions. The observed results apply to this query, setting, and period.

| Provider | Historical union | Incremental query | Overlap with history | New-date reference | Replay additions |
| --- | ---: | ---: | ---: | ---: | ---: |
| PubMed | 21 | 11 | 8 | 3 | 0 |
| Europe PMC | 14 | 13 | 1 | 12 | 0 |

Both replayed ledgers ended at the 2025-01-23 exclusive watermark. The combined ledger retained 22 shared PMIDs, 28 distinct canonical papers, 50 source observations, and 59 evidence links. Independent readback reconciled the SQLite counts, found no foreign-key violations, and validated all 23 successful responses against their reported byte counts and SHA-256 hashes. Seven incidental live timeout attempts recovered through bounded retry. All deliberately injected failures were exercised locally.

## Publication and retention

The only retained remote payloads are the exact successful identifier-search response bytes received by the process. The local archive is content-addressed, and the live receipt records the body hashes without including the bytes or result IDs. This experiment uses the documented programmatic endpoints and is limited to private verification of identifier responses. Publication of provider payloads, abstracts or full text would require checking the terms and rights for the particular content, including any required source notice or attribution. The public repo has original harness code, synthetic fixtures, and aggregate results only. [NCBI disclaimer and copyright](https://pubmed.ncbi.nlm.nih.gov/disclaimer/) · [Europe PMC developer resources](https://dev.europepmc.org/developers) · [Europe PMC copyright terms](https://dev.europepmc.org/Copyright)

## Limits for M1/M2

The provider index can change even during one offset/cursor traversal. A stable count and unique IDs catch certain drifts but do not give snapshot isolation. The accepted range in a single check is the frozen query and observed date set. Longer-running incremental jobs still require independent replay and periodic reconciliation, including records changed after the chosen lookback. The two-day lookback is a test input. A provider late-arrival distribution, multi-worker PostgreSQL contention, power-loss durability, long-term retention and deployment rate policies remain unverified.
