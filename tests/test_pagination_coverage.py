"""Window completeness is not equivalent to a successful HTTP response."""
import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

import freehire_fetch as worker


class PaginationCoverageTests(unittest.TestCase):
    def collect(self, pages, cap=4):
        coverage = []
        def fetch(params):
            return pages[params["offset"]]
        with patch.dict(worker.MARKET_CATEGORY_SHARDS, {}, clear=True), \
             patch.dict(worker.MARKET_TITLE_QUERIES, {}, clear=True):
            rows = worker.fetch_market(fetch, "CN", "full", max_rows=cap,
                                       page_size=2, coverage=coverage)
        return rows, coverage[0]

    def test_window_cap_is_explicit_not_complete(self):
        rows, audit = self.collect({
            0: {"data": [{"public_slug": "a"}, {"public_slug": "b"}], "meta": {"total": 7}},
            2: {"data": [{"public_slug": "c"}, {"public_slug": "d"}], "meta": {"total": 7}},
        })
        self.assertEqual(len(rows), 4)
        self.assertEqual(audit["status"], "CAPPED")
        self.assertEqual(audit["reported_total_last"], 7)
        self.assertEqual(audit["unique_rows"], 4)

    def test_repeated_identity_is_not_complete(self):
        rows, audit = self.collect({
            0: {"data": [{"public_slug": "a"}, {"public_slug": "b"}], "meta": {"total": 4}},
            2: {"data": [{"public_slug": "a"}, {"public_slug": "c"}], "meta": {"total": 4}},
        })
        self.assertEqual(audit["status"], "UNSTABLE")
        self.assertEqual(audit["unique_rows"], 3)
        self.assertEqual(audit["duplicate_rows"], 1)

    def test_short_nonterminal_page_fails(self):
        with self.assertRaisesRegex(RuntimeError, "nonterminal"):
            self.collect({0: {"data": [{"public_slug": "a"}], "meta": {"total": 4}}})

    def test_transient_short_page_retries_same_offset_without_false_completeness(self):
        responses = iter([
            {"data": [{"public_slug": "a"}, {"public_slug": "b"}], "meta": {"total": 5}},
            {"data": [{"public_slug": "c"}], "meta": {"total": 5}},
            {"data": [{"public_slug": "c"}, {"public_slug": "d"}], "meta": {"total": 5}},
            {"data": [{"public_slug": "e"}], "meta": {"total": 5}},
        ])
        coverage, offsets = [], []

        def fetch(params):
            offsets.append(params["offset"])
            return next(responses)

        rows = worker._fetch_category_window(fetch, "SG", "full", (), 6, 2,
                                             coverage=coverage)
        self.assertEqual(offsets, [0, 2, 2, 4])
        self.assertEqual([row["public_slug"] for row in rows], list("abcde"))
        self.assertEqual(coverage[0]["status"], "UNSTABLE")
        self.assertEqual(coverage[0]["short_page_retries"], 1)
        self.assertEqual(coverage[0]["pages"], 3)

    def test_persistent_short_page_is_bounded_and_fails_closed(self):
        calls = []
        coverage = []

        def fetch(params):
            calls.append(params["offset"])
            return {"data": [{"public_slug": "a"}], "meta": {"total": 4}}

        with self.assertRaisesRegex(RuntimeError, "short nonterminal"):
            worker._fetch_category_window(fetch, "SG", "full", (), 4, 2,
                                          coverage=coverage)
        self.assertEqual(calls, [0, 0])
        self.assertEqual(coverage, [])

    def test_large_short_page_recovers_with_smaller_limit_without_gaps(self):
        calls = []
        def fetch(params):
            offset, limit = params["offset"], params["limit"]
            calls.append((offset, limit))
            count = min(limit, 251 - offset)
            if (offset, limit) == (100, 100):
                count = 98
            return {"data": [{"public_slug": str(i)} for i in range(offset, offset + count)],
                    "meta": {"total": 251}}
        coverage = []
        rows = worker._fetch_category_window(fetch, "SG", "full", (), 300, 100,
                                             coverage=coverage)
        self.assertEqual(calls, [(0, 100), (100, 100), (100, 50), (150, 50), (200, 50), (250, 50)])
        self.assertEqual([r["public_slug"] for r in rows], list(map(str, range(251))))
        self.assertEqual(coverage[0]["status"], "UNSTABLE")
        self.assertEqual(coverage[0]["short_page_retries"], 1)

    def test_large_short_page_fails_if_smaller_retry_also_short(self):
        calls = []
        def fetch(params):
            offset, limit = params["offset"], params["limit"]
            calls.append((offset, limit))
            return {"data": [{"public_slug": str(i)} for i in range(offset, offset + limit - 2)],
                    "meta": {"total": 250}}
        coverage = []
        with self.assertRaisesRegex(RuntimeError, "short nonterminal"):
            worker._fetch_category_window(fetch, "SG", "full", (), 300, 100, coverage=coverage)
        self.assertEqual(calls, [(0, 100), (0, 50)])
        self.assertEqual(coverage, [])

    def test_early_empty_page_fails(self):
        with self.assertRaisesRegex(RuntimeError, "nonterminal"):
            self.collect({0: {"data": [], "meta": {"total": 4}}})

    def test_missing_total_is_not_inferred(self):
        with self.assertRaisesRegex(RuntimeError, "total"):
            self.collect({0: {"data": [], "meta": {}}})

    def test_reported_window_complete(self):
        rows, audit = self.collect({
            0: {"data": [{"public_slug": "a"}, {"public_slug": "b"}], "meta": {"total": 3}},
            2: {"data": [{"public_slug": "c"}], "meta": {"total": 3}},
        })
        self.assertEqual(audit["status"], "REPORTED_WINDOW_COMPLETE")
        self.assertEqual(audit["pages"], 2)
        self.assertEqual(audit["unique_rows"], 3)

    def test_total_drift_is_unstable(self):
        rows, audit = self.collect({
            0: {"data": [{"public_slug": "a"}, {"public_slug": "b"}], "meta": {"total": 4}},
            2: {"data": [{"public_slug": "c"}], "meta": {"total": 3}},
        })
        self.assertEqual(audit["status"], "UNSTABLE")

    def test_run_health_includes_window_evidence(self):
        with TemporaryDirectory() as tmp, \
             patch.dict(worker.MARKET_CATEGORY_SHARDS, {}, clear=True), \
             patch.dict(worker.MARKET_TITLE_QUERIES, {}, clear=True):
            def fetch(params):
                return {"data": [], "meta": {"total": 0}}
            health = worker.run("delta", Path(tmp), fetch)
        self.assertEqual(len(health["scan_windows"]), 3)
        self.assertEqual(health["coverage_status"], "REPORTED_WINDOWS_COMPLETE")


if __name__ == "__main__":
    unittest.main()
