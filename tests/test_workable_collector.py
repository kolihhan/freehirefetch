import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
import ats_discovery as ats
from on_demand_ats import workable_rows

BOARD = {"ats":"workable","slug":"fixture","company":"Fixture","markets":["SG","MY"]}
CLOCK = "2026-12-03T17:30:00+00:00"
URL = "https://apply.workable.com/j/810BA3B625"


def job(locations):
    return {"shortcode":"810BA3B625","title":"AI Engineer","url":URL,
            "application_url":URL+"/apply","description":"Develop and evaluate LLM agents.",
            "published_on":"2026-12-03","employment_type":"Full-time","locations":locations}


def location(code, country, city):
    return {"countryCode":code,"country":country,"city":city,"hidden":False}


class WorkableCollectorTests(unittest.TestCase):
    def test_shared_parser_and_multimarket_keys(self):
        self.assertIs(workable_rows, ats.workable_rows)
        payload={"jobs":[job([location("SG","Singapore","Singapore"),
                              location("MY","Malaysia","Kuala Lumpur"),
                              location("MY","Malaysia","Penang"),
                              location("US","United States","New York")])]}
        with patch.object(ats,"request_json",return_value=payload):
            rows=ats.listing(BOARD)
        self.assertEqual(len(rows),2)
        normalized=[ats.normalize(BOARD,r,CLOCK) for r in rows]
        self.assertEqual({r["market"] for r in normalized},{"SG","MY"})
        self.assertEqual(len({r["key"] for r in normalized}),2)
        self.assertEqual({r["job_id"] for r in normalized},{"810BA3B625"})
        self.assertIn("Penang",next(r["location"] for r in normalized if r["market"]=="MY"))
        self.assertEqual(ats.snapshot_key({"ats":"ashby","slug":"Old"},{"id":"123"}),"old|ashby|123")

    def test_explicit_country_not_free_text(self):
        payload={"jobs":[job([location("US","United States","Singapore")])]}
        self.assertEqual(ats.workable_snapshot_rows(BOARD,payload),[])

    def test_conflicting_same_market_metadata_rejected(self):
        a=job([location("SG","Singapore","Singapore")])
        b=dict(a, description="Different description")
        with self.assertRaises(ValueError):
            ats.workable_snapshot_rows(BOARD,{"jobs":[a,b]})

    def test_snapshot_retention_on_empty_partial_or_failure(self):
        payload={"jobs":[job([location("SG","Singapore","Singapore"),
                              location("MY","Malaysia","Penang")])]}
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with patch.object(ats,"request_json",return_value=payload):
                first=ats.run(root,[BOARD],clock=CLOCK)
            self.assertEqual(first["jobs"],2)
            self.assertEqual(first["health"]["boards"]["workable:fixture"]["status"],"PARTIAL")
            with patch.object(ats,"request_json",return_value={"jobs":[]}):
                second=ats.run(root,[BOARD],clock=CLOCK)
            self.assertEqual(second["jobs"],2)
            self.assertFalse(any(e["kind"]=="REMOVED_FROM_FEED" for e in second["events"]))
            with patch.object(ats,"request_json",side_effect=HTTPError(URL,429,"throttled",{},None)):
                third=ats.run(root,[BOARD],clock=CLOCK)
            self.assertEqual(third["jobs"],2)
            self.assertEqual(third["health"]["boards"]["workable:fixture"]["status"],"FAILED")
            self.assertFalse(any(e["kind"]=="REMOVED_FROM_FEED" for e in third["events"]))
            current=json.loads((root/"feed/ats/current.json").read_text())
            self.assertEqual({r["market"] for r in current["jobs"]},{"SG","MY"})
