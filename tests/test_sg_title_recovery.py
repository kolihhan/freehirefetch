"""Regression coverage for category-independent SG research discovery."""
import unittest
from unittest.mock import patch

import candidate_snapshot as snapshot
import firehose_fetch as firehose
import freehire_fetch as worker


class SGResearchRecoveryTests(unittest.TestCase):
    def test_production_title_window(self):
        self.assertIn('title:"research assistant"', firehose.SG_TITLE_QUERIES[0])

    def test_malaysia_gets_same_category_independent_recovery(self):
        with patch.object(worker, "MARKET_TITLE_QUERIES", {}), \
             patch.object(worker, "DEFAULT_CATEGORIES"), \
             patch.object(worker, "MARKET_CATEGORY_SHARDS"), \
             patch.object(worker, "BOOTSTRAP_EMIT_DAYS"), \
             patch.object(worker, "fetch_market"), patch.object(worker, "run"):
            firehose.configure_worker()
            self.assertEqual(worker.MARKET_TITLE_QUERIES.get("MY"), firehose.SG_TITLE_QUERIES)

    def test_ai_engineering_recovery_dedupes_against_research_and_categories(self):
        research_query, ai_query = firehose.SG_TITLE_QUERIES
        self.assertIn('title:"LLM engineer"', ai_query)
        self.assertIn('title:"agent engineer"', ai_query)
        self.assertIn('title:"NLP engineer"', ai_query)
        self.assertIn('title:"AI engineer"', ai_query)
        shared = {"public_slug": "shared", "title": "AI Engineer"}
        research = {"public_slug": "research", "title": "Research Engineer",
                    "description": "Build LLMs and RAG systems."}
        rescue = {"public_slug": "rescue", "title": "AI Data Quality & Evaluation Engineer",
                  "description": "Build evaluation frameworks and training data."}
        calls = []
        def fetch(params):
            calls.append(params)
            q = params.get("q")
            rows = ([shared, research] if q == research_query else
                    [shared, research, rescue] if q == ai_query else [shared])
            return {"data": rows, "meta": {"total": len(rows)}}
        with patch.dict(worker.MARKET_CATEGORY_SHARDS, {"SG": (("ml_ai",),)}, clear=True), \
             patch.dict(worker.MARKET_TITLE_QUERIES, {"SG": firehose.SG_TITLE_QUERIES}, clear=True):
            rows = worker.fetch_market(fetch, "SG", "delta")
        self.assertEqual([j["public_slug"] for j in rows], ["shared", "research", "rescue"])
        self.assertEqual(len(calls), 3)
        for call in calls[1:]:
            self.assertNotIn("category", call)
            self.assertEqual(call["open_within_days"], worker.DELTA_OPEN_WITHIN_DAYS)
        feed = snapshot.build_candidate_snapshot({"SG": rows}, "2026-12-01", "delta")
        self.assertEqual({j["public_slug"] for j in feed["candidates"]},
                         {"shared", "research", "rescue"})

    def test_research_recovery_preserves_existing_results(self):
        query = firehose.SG_TITLE_QUERIES[0]
        shared = {"public_slug": "shared", "title": "AI Engineer"}
        ai = {"public_slug": "ai-research", "title": "Research Assistant",
              "description": "Develop and evaluate LLMs and RAG systems.",
              "category": "other"}
        lab = {"public_slug": "lab", "title": "Research Assistant",
               "description": "Perform chemical synthesis and laboratory assays."}
        calls = []
        def fetch(params):
            calls.append(params)
            rows = [shared, ai, lab] if params.get("q") else [shared]
            return {"data": rows, "meta": {"total": len(rows)}}

        with patch.dict(worker.MARKET_CATEGORY_SHARDS, {"SG": (("ml_ai",),)}, clear=True), \
             patch.dict(worker.MARKET_TITLE_QUERIES, {"SG": (query,)}, clear=True):
            rows = worker.fetch_market(fetch, "SG", "delta")
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("category", calls[1])
        self.assertEqual(calls[1]["open_within_days"], worker.DELTA_OPEN_WITHIN_DAYS)
        feed = snapshot.build_candidate_snapshot({"SG": rows}, "2026-12-01", "delta")
        self.assertEqual({j["public_slug"] for j in feed["candidates"]},
                         {"shared", "ai-research"})


if __name__ == "__main__":
    unittest.main()
