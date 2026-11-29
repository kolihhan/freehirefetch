"""Regression contract for bounded SG/MY precision-window expansion."""
import unittest
from urllib.parse import urlparse, parse_qs

import market_api_collect as api
from test_market_api_collect import FREEHIRE


class PrecisionPaginationCoverageTests(unittest.TestCase):
    def test_opt_in_recovers_precision_tail_beyond_four_pages(self):
        calls = []
        precision = api.FREEHIRE_PRECISION["SG"][0]

        def fake(url):
            parsed = urlparse(url)
            params = parse_qs(parsed.query)
            if parsed.hostname != "freehire.me":
                return {"jobs": [], "has_next": False}
            query = params["q"][0]
            offset = int(params["offset"][0])
            limit = int(params["limit"][0])
            calls.append((query, offset))
            if query not in (precision, "AI Engineer"):
                return {"data": [], "meta": {"total": 0}}
            total = 401 if query == precision else 900
            rows = [dict(FREEHIRE, public_slug=f"job-{i}",
                         url=f"https://sg.jobstreet.com/job/{96000000+i}")
                    for i in range(offset, min(offset + limit, total))]
            return {"data": rows, "meta": {"total": total}}

        result = api.collect("SG", fetch=fake, max_pages=4, coverage_pages=8)
        windows = {w["q"]: w for w in result["providers"]["freehire"]["queries"]}
        self.assertIn((precision, 400), calls)
        self.assertEqual(windows[precision]["rows"], 401)
        self.assertFalse(windows[precision]["truncated"])
        self.assertEqual(windows["AI Engineer"]["page_budget"], 1)
        self.assertNotIn(("AI Engineer", 100), calls)
        self.assertEqual(len(result["jobs"]), 401)

    def test_default_and_cn_do_not_expand_precision_budget(self):
        for market, options in (("SG", {}), ("CN", {"coverage_pages": 8})):
            with self.subTest(market=market):
                precision = api.FREEHIRE_PRECISION[market][0]
                calls = []
                def fake(url):
                    p = urlparse(url)
                    q = parse_qs(p.query)
                    if p.hostname != "freehire.me":
                        return {"jobs": [], "has_next": False}
                    if q["q"][0] != precision:
                        return {"data": [], "meta": {"total": 0}}
                    offset = int(q["offset"][0])
                    calls.append(offset)
                    return {"data": [dict(FREEHIRE, public_slug=f"job-{i}",
                                         url=f"https://sg.jobstreet.com/job/{96000000+i}")
                                     for i in range(offset, offset+100)],
                            "meta": {"total": 900}}
                result = api.collect(market, fetch=fake, max_pages=4, **options)
                window = result["providers"]["freehire"]["queries"][0]
                self.assertEqual(calls, [0, 100, 200, 300])
                self.assertTrue(window["truncated"])
                self.assertEqual(window["page_budget"], 4)
