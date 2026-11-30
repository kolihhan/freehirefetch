"""Regression tests for category-independent Chinese AI title discovery."""
import unittest
from unittest.mock import patch

import candidate_snapshot as snapshot
import freehire_fetch as worker
import firehose_fetch as firehose


QUERY = "title:大模型 OR title:智能体 OR title:自然语言处理"


class ChineseTitleRecoveryTests(unittest.TestCase):
    def test_title_window_does_not_depend_on_category(self):
        calls = []
        duplicate = {"public_slug": "shared", "title": "大模型算法工程师"}
        rescue = {"public_slug": "rescue", "title": "大模型预训练工程师",
                  "category": "other"}

        def fetch(params):
            calls.append(dict(params))
            rows = [duplicate, rescue] if params.get("q") else [duplicate]
            return {"data": rows, "meta": {"total": len(rows)}}

        with patch.dict(worker.MARKET_CATEGORY_SHARDS, {"CN": (("ml_ai",),)}, clear=True), \
             patch.dict(worker.MARKET_TITLE_QUERIES, {"CN": (QUERY,)}, clear=True):
            rows = worker.fetch_market(fetch, "CN", "delta")

        self.assertEqual({row["public_slug"] for row in rows}, {"shared", "rescue"})
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["category"], "ml_ai")
        self.assertEqual(calls[1]["q"], QUERY)
        self.assertNotIn("category", calls[1])
        self.assertEqual(calls[1]["countries"], "CN")
        self.assertEqual(calls[1]["open_within_days"], worker.DELTA_OPEN_WITHIN_DAYS)

    def test_production_query_is_enabled(self):
        self.assertIn(QUERY, firehose.CN_TITLE_QUERIES)

    def test_real_title_regression_examples(self):
        for title in ("大模型评测工程师", "大模型预训练工程师",
                      "大模型评测平台研发工程师",
                      "大模型Agent研发工程师（AgentHarness与平台方向/算法）"):
            with self.subTest(title=title):
                score, _ = snapshot.ai_relevance({"title": title, "category": "other"})
                self.assertGreaterEqual(score, snapshot.AI_CANDIDATE_MIN_SCORE)

    def test_not_all_other_or_ai_product_context_is_recovered(self):
        for title in ("行政助理", "大模型产品经理", "大模型销售"):
            with self.subTest(title=title):
                score, _ = snapshot.ai_relevance({"title": title, "category": "other"})
                self.assertLess(score, snapshot.AI_CANDIDATE_MIN_SCORE)


if __name__ == "__main__":
    unittest.main()
