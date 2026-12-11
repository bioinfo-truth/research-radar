"""Local synthetic tests. The request double never opens a network connection."""

from pathlib import Path
import json
import tempfile
import unittest

from verify import (
    Client, IncompleteWindow, PAGE_SIZE, Window, checkpoint, db_counts, digest, ingest, open_db,
)


class Fixture:
    def __init__(self):
        self.pmids = [str(900000 + i) for i in range(PAGE_SIZE + 2)]
        self.faults = {}
        self.calls = []

    def request(self, source, params):
        marker = params["retstart"] if source == "pubmed" else params["cursorMark"]
        self.calls.append((source, marker))
        fault_list = self.faults.get((source, marker), [])
        fault = fault_list.pop(0) if fault_list else None
        if fault == "timeout":
            raise TimeoutError()
        if fault == "throttle":
            return 429, {"Retry-After": "3"}, b""
        if fault == "defer":
            return 429, {"Retry-After": "601"}, b""
        if source == "pubmed":
            rows = self.pmids[marker:marker + PAGE_SIZE]
            if fault == "duplicate":
                rows[0] = self.pmids[0]
            payload = {"esearchresult": {
                "retstart": marker, "count": len(self.pmids), "idlist": rows,
            }}
        else:
            offset = 0 if marker == "*" else int(marker)
            keys = [{"source": "MED", "id": value, "pmid": value} for value in self.pmids]
            keys.append({"source": "PPR", "id": "synthetic-preprint"})
            rows = keys[offset:offset + PAGE_SIZE]
            payload = {
                "request": {"cursorMark": marker}, "resultList": {"result": rows},
                "hitCount": len(keys) + (fault == "drift"),
                "nextCursorMark": str(offset + len(rows)),
            }
            if fault == "truncate":
                payload.pop("nextCursorMark")
        return 200, {}, json.dumps(payload, sort_keys=True).encode()


class CollectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.fixture = Fixture()
        self.sleeps = []
        self.client = Client(self.fixture.request, root / "raw", sleep=self.sleeps.append)
        self.path = root / "state.sqlite3"
        self.db = open_db(self.path)
        self.addCleanup(self.db.close)
        self.history = Window.from_strings("2000-01-15", "2000-01-19")
        self.lookback = Window.from_strings("2000-01-17", "2000-01-21")

    def test_429_retry_after_then_timeout_then_success(self):
        self.fixture.faults[("pubmed", PAGE_SIZE)] = ["throttle", "timeout"]
        _, result = ingest(self.db, self.client, "pubmed", self.history)
        self.assertEqual((result["pages"], result["unique_source_records"]), (2, PAGE_SIZE + 2))
        self.assertIn(3, self.sleeps)
        self.assertEqual([event["status"] for event in self.client.events], [200, 429, "TimeoutError", 200])
        self.assertEqual(checkpoint(self.db, "pubmed"), "2000-01-19")

    def test_long_retry_after_holds_checkpoint_without_extra_call(self):
        self.fixture.faults[("pubmed", PAGE_SIZE)] = ["defer"]
        with self.assertRaisesRegex(IncompleteWindow, "longer wait"):
            ingest(self.db, self.client, "pubmed", self.history)
        self.assertEqual(self.fixture.calls, [("pubmed", 0), ("pubmed", PAGE_SIZE)])
        self.assertIsNone(checkpoint(self.db, "pubmed"))
        self.assertEqual(db_counts(self.db)["papers"], 0)

    def test_truncated_page_recovery_after_reopen_keeps_other_source_checkpoint(self):
        ingest(self.db, self.client, "pubmed", self.history)
        before = db_counts(self.db)
        self.fixture.faults[("europe_pmc", "*")] = ["truncate"]
        with self.assertRaisesRegex(IncompleteWindow, "truncated or stuck"):
            ingest(self.db, self.client, "europe_pmc", self.history)
        readback = open_db(self.path)
        self.addCleanup(readback.close)
        self.assertEqual(db_counts(readback), before)
        self.assertIsNone(checkpoint(readback, "europe_pmc"))
        self.assertEqual(checkpoint(readback, "pubmed"), "2000-01-19")
        _, recovered = ingest(readback, self.client, "europe_pmc", self.history)
        self.assertEqual(recovered["delta"]["papers"], 1)
        self.assertEqual(recovered["delta"]["observations"], PAGE_SIZE + 3)
        self.assertEqual(checkpoint(readback, "europe_pmc"), "2000-01-19")

    def test_retry_exhaustion_hold_and_full_window_recovery(self):
        ingest(self.db, self.client, "europe_pmc", self.history)
        self.fixture.pmids.append("999001")
        before = db_counts(self.db)
        self.fixture.faults[("europe_pmc", str(PAGE_SIZE))] = ["timeout"] * 3
        with self.assertRaisesRegex(IncompleteWindow, "retries exhausted"):
            ingest(self.db, self.client, "europe_pmc", self.lookback)
        self.assertEqual(db_counts(self.db), before)
        self.assertEqual(checkpoint(self.db, "europe_pmc"), "2000-01-19")
        previous_requests = len(self.fixture.calls)
        _, recovered = ingest(self.db, self.client, "europe_pmc", self.lookback)
        self.assertEqual(self.fixture.calls[previous_requests], ("europe_pmc", "*"))
        self.assertEqual(recovered["delta"]["observations"], 1)
        self.assertEqual(checkpoint(self.db, "europe_pmc"), "2000-01-21")
        _, replay = ingest(self.db, self.client, "europe_pmc", self.lookback)
        self.assertEqual(set(replay["delta"].values()), {0})

    def test_write_failure_rolls_back_rows_run_and_checkpoint(self):
        ingest(self.db, self.client, "pubmed", self.history)
        before = db_counts(self.db)
        self.fixture.pmids.append("999001")
        with self.assertRaisesRegex(IncompleteWindow, "inside the write transaction"):
            ingest(self.db, self.client, "pubmed", self.lookback, fail_before_checkpoint=True)
        readback = open_db(self.path)
        self.addCleanup(readback.close)
        self.assertEqual(db_counts(readback), before)
        self.assertEqual(checkpoint(readback, "pubmed"), "2000-01-19")
        _, result = ingest(self.db, self.client, "pubmed", self.lookback)
        self.assertEqual(result["delta"]["papers"], 1)
        self.assertEqual(checkpoint(readback, "pubmed"), "2000-01-21")

    def test_count_drift_and_duplicate_are_fail_closed(self):
        self.fixture.faults[("europe_pmc", str(PAGE_SIZE))] = ["drift"]
        self.fixture.faults[("pubmed", PAGE_SIZE)] = ["duplicate"]
        for source, message in (
            ("europe_pmc", "count drifted"), ("pubmed", "duplicate source identifier"),
        ):
            with self.subTest(source=source):
                with self.assertRaisesRegex(IncompleteWindow, message):
                    ingest(self.db, self.client, source, self.history)
                self.assertIsNone(checkpoint(self.db, source))
        self.assertEqual(db_counts(self.db)["papers"], 0)

    def test_every_evidence_link_has_matching_private_body_and_replay_is_zero_delta(self):
        ingest(self.db, self.client, "pubmed", self.history)
        ingest(self.db, self.client, "europe_pmc", self.history)
        _, result = ingest(self.db, self.client, "europe_pmc", self.history)
        self.assertTrue(all(value == 0 for value in result["delta"].values()))
        self.assertEqual(db_counts(self.db)["papers"], PAGE_SIZE + 3)
        self.assertEqual(db_counts(self.db)["observations"], 2 * PAGE_SIZE + 5)
        for (sha,) in self.db.execute("SELECT DISTINCT body_sha256 FROM evidence"):
            path = self.client.raw_path / sha
            self.assertEqual(digest(path.read_bytes()), sha)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_watermark_cannot_skip_gap_or_regress(self):
        ingest(self.db, self.client, "pubmed", self.history)
        gap = Window.from_strings("2000-01-20", "2000-01-22")
        total_calls = len(self.fixture.calls)
        with self.assertRaisesRegex(IncompleteWindow, "gap"):
            ingest(self.db, self.client, "pubmed", gap)
        self.assertEqual(len(self.fixture.calls), total_calls)
        ingest(self.db, self.client, "pubmed", self.lookback)
        ingest(self.db, self.client, "pubmed", self.history)
        self.assertEqual(checkpoint(self.db, "pubmed"), "2000-01-21")

    def test_lookback_finds_late_visibility_inside_older_overlap(self):
        historic = "sleep[tiab] AND memory[tiab] AND 2000/01/15:2000/01/18[crdt]"
        overlap = "sleep[tiab] AND memory[tiab] AND 2000/01/17:2000/01/20[crdt]"
        tail = "sleep[tiab] AND memory[tiab] AND 2000/01/19:2000/01/20[crdt]"
        current_answers = {
            historic: ["900001", "900002"], overlap: ["900002", "900003", "900004"],
            tail: ["900004"],
        }

        def date_fixture(source, params):
            self.assertEqual(source, "pubmed")
            self.assertEqual(params["retstart"], 0)
            ids = current_answers[params["term"]]
            body = {"esearchresult": {"retstart": 0, "count": len(ids), "idlist": ids}}
            return 200, {}, json.dumps(body).encode()

        self.client.request = date_fixture
        historical, _ = ingest(self.db, self.client, "pubmed", self.history)
        with_lookback, result = ingest(self.db, self.client, "pubmed", self.lookback)
        just_new_dates, _ = ingest(self.db, self.client, "pubmed",
                                   Window.from_strings("2000-01-19", "2000-01-21"))
        prior_date_late = with_lookback.keys() - historical.keys() - just_new_dates.keys()
        self.assertEqual(prior_date_late, {"900003"})
        self.assertEqual(result["delta"]["observations"], 2)
        self.assertEqual(checkpoint(self.db, "pubmed"), "2000-01-21")


if __name__ == "__main__":
    unittest.main()
