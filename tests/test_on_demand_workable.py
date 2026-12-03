import unittest
from on_demand_ats import workable_rows, validate_request


class WorkableTests(unittest.TestCase):
    board = {"ats": "workable", "slug": "fixture", "company": "Fixture", "markets": ["SG", "MY", "CN"]}

    def row(self, country="Singapore", code="SG", hidden=False):
        return {"shortcode": "810BA3B625", "title": "AI Engineer",
                "url": "https://apply.workable.com/j/810BA3B625",
                "application_url": "https://apply.workable.com/j/810BA3B625/apply",
                "locations": [{"country": country, "countryCode": code, "hidden": hidden}],
                "description": "<p>Agent research</p>", "published_on": "2026-10-27",
                "created_at": "2026-01-01", "employment_type": "Full-time"}

    def test_multicountry_same_shortcode(self):
        a = self.row()
        b = self.row("United States", "US")
        rows = workable_rows(self.board, {"jobs": [a, b, a]})
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({r["id"] for r in rows}), 1)
        self.assertEqual([r["market"] for r in rows], ["SG", None])
        self.assertEqual(rows[0]["posted_at"], "2026-10-27")
        self.assertEqual(rows[0]["description"], a["description"])

    def test_hidden_location_not_routed(self):
        rows = workable_rows(self.board, {"jobs": [self.row(hidden=True)]})
        self.assertIsNone(rows[0]["market"])
        self.assertEqual(rows[0]["location"], "")

    def test_invalid_route_and_title_conflict_fail_closed(self):
        for bad in ({"jobs": [dict(self.row(), url="https://example.org/j/810BA3B625")]},
                    {"jobs": [dict(self.row(), application_url="https://apply.workable.com/j/WRONG/apply")]},
                    {"jobs": [self.row(), dict(self.row(), title="Different role")]},
                    {"jobs": [dict(self.row(), locations=None)]}):
            with self.assertRaises(ValueError):
                workable_rows(self.board, bad)

    def test_request_boundary(self):
        self.assertEqual(validate_request({"request_id":"test","boards":[self.board]})["boards"], [self.board])
        for bad in (dict(self.board, slug="../evil"), dict(self.board, markets=["US"]),
                    dict(self.board, url="https://example.org")):
            with self.assertRaises(ValueError):
                validate_request({"request_id":"test","boards":[bad]})
