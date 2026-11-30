import unittest

import firehose_fetch as firehose
import freehire_fetch as worker


class BroadScopeTests(unittest.TestCase):
    def tearDown(self):
        worker.DEFAULT_CATEGORIES = (
            "backend",
            "fullstack",
            "data_engineering",
            "ml_ai",
            "ai_engineering",
            "solutions_engineering",
            "devops",
            "sre",
        )
        worker.MARKET_CATEGORY_SHARDS = {}
        worker.MARKET_TITLE_QUERIES = {}
        worker.BOOTSTRAP_EMIT_DAYS = 7

    def test_firehose_enables_broad_early_career_engineering_categories(self):
        firehose.configure_worker()
        required = {
            "software_engineering",
            "backend",
            "frontend",
            "fullstack",
            "mobile",
            "data_engineering",
            "data_science",
            "data_analytics",
            "ml_ai",
            "ai_engineering",
            "qa",
            "security",
            "solutions_engineering",
            "devops",
            "sre",
            "network_engineering",
        }
        self.assertEqual(set(worker.DEFAULT_CATEGORIES), required)
        self.assertEqual(len(worker.MARKET_CATEGORY_SHARDS["SG"]), 5)
        shard_union = {
            category
            for shard in worker.MARKET_CATEGORY_SHARDS["SG"]
            for category in shard
        }
        self.assertEqual(shard_union, required)
        params = worker.build_params("SG", "delta", 0)
        self.assertEqual(set(params["category"].split(",")), required)
        self.assertNotIn("developer_relations", required)
        self.assertNotIn("technical_writing", required)

    def test_sg_and_my_use_disjoint_category_windows_without_scope_expansion(self):
        firehose.configure_worker()
        for market in ("SG", "MY"):
            shards = worker.MARKET_CATEGORY_SHARDS[market]
            flat = [category for shard in shards for category in shard]
            self.assertEqual(len(flat), len(set(flat)))
            self.assertEqual(set(flat), set(worker.DEFAULT_CATEGORIES))
            self.assertIn(("software_engineering", "backend"), shards)
            self.assertIn(("frontend", "fullstack", "mobile"), shards)
            calls = []
            def fake(params):
                calls.append(params)
                return {"data": [{"public_slug": "shared"}], "meta": {"total": 1}}
            rows = worker.fetch_market(fake, market, "full")
            self.assertEqual(len(rows), 1)
            self.assertEqual(len([p for p in calls if "category" in p]), 5)
            self.assertTrue(all("open_within_days" not in p for p in calls))

    def test_cn_ai_has_independent_capped_window(self):
        firehose.configure_worker()
        shards = worker.MARKET_CATEGORY_SHARDS["CN"]
        self.assertEqual(len(shards), 2)
        self.assertIn("ml_ai", shards[0])
        self.assertIn("ai_engineering", shards[0])
        self.assertEqual(set(shards[0]) | set(shards[1]), set(worker.DEFAULT_CATEGORIES))
        self.assertFalse(set(shards[0]) & set(shards[1]))
        calls = []
        def fake(params):
            calls.append(dict(params))
            category = params.get("category", "")
            slug = "title-only" if params.get("q") else "ai-only" if "ml_ai" in category else "swe-only"
            data = [{"public_slug": "overlap"}, {"public_slug": slug}]
            return {"data": data, "meta": {"total": 2}}
        jobs = worker.fetch_market(fake, "CN", "full", max_rows=2, page_size=2)
        self.assertEqual(len(calls), 3)
        self.assertNotIn("category", calls[2])
        self.assertEqual({j["public_slug"] for j in jobs}, {"overlap", "ai-only", "swe-only", "title-only"})

    def test_firehose_bootstrap_surfaces_30_days_of_new_scope(self):
        firehose.configure_worker()
        self.assertEqual(worker.BOOTSTRAP_EMIT_DAYS, 30)


if __name__ == "__main__":
    unittest.main()
