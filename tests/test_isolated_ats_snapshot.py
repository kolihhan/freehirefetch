import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from on_demand_ats import isolated_snapshot, validate_request
import ats_discovery as ats

WORKABLE={"ats":"workable","slug":"fixture","company":"Fixture","markets":["SG"]}
TEAMTAILOR={"ats":"teamtailor","slug":"fixture","company":"Fixture","markets":["MY"]}
DATA={"request_id":"integration","mode":"snapshot","boards":[WORKABLE,TEAMTAILOR]}


class IsolatedSnapshotTests(unittest.TestCase):
    def test_mode_and_provider_boundaries(self):
        self.assertEqual(validate_request(DATA),DATA)
        for bad in (dict(DATA,mode="other"),dict(DATA,boards=[dict(TEAMTAILOR,url="https://example.org")]),
                    dict(DATA,boards=[dict(WORKABLE,ats="greenhouse")]),
                    dict(DATA,boards=[dict(TEAMTAILOR,slug="../evil")]),
                    {"request_id":"test","boards":[TEAMTAILOR]}):
            with self.assertRaises(ValueError):
                validate_request(bad)

    def test_real_collector_writes_only_isolated_snapshot(self):
        payload={"jobs":[{"shortcode":"810BA3B625","title":"AI Engineer",
            "url":"https://apply.workable.com/j/810BA3B625",
            "locations":[{"country":"Singapore","countryCode":"SG","hidden":False}],
            "description":"Build LLM agents."}]}
        page=b"""<rss xmlns:l="https://teamtailor.com/locations"><channel><item>
        <guid>e29fb496-440c-45dd-b8ab-0ef7f1c6d298</guid><title>AI Engineer</title>
        <link>https://fixture.teamtailor.com/jobs/123-engineer</link>
        <description>Develop LLM agents.</description>
        <l:locations><l:location><l:country>Malaysia</l:country></l:location></l:locations>
        </item></channel></rss>"""
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)/"artifact"
            directory.mkdir()
            sentinel=Path(tmp)/"feed"/"ats"/"current.json"
            sentinel.parent.mkdir(parents=True)
            sentinel.write_text("production sentinel")
            with patch.object(ats,"request_json",return_value=payload), patch.object(ats,"request_rss",side_effect=[page,b"<rss><channel/></rss>"]):
                self.assertEqual(isolated_snapshot(DATA,directory),0)
            summary=json.loads((directory/"summary.json").read_text())
            self.assertEqual(summary["candidate_observations"],2)
            self.assertEqual(summary["status"],"SNAPSHOT_VALIDATED")
            self.assertEqual(sentinel.read_text(),"production sentinel")
            self.assertTrue((directory/"snapshot"/"feed"/"ats"/"current.json").exists())
            with self.assertRaises(FileExistsError):
                isolated_snapshot(DATA,directory)

    def test_failed_or_capped_board_not_success(self):
        for status in ("FAILED","PARTIAL"):
            with tempfile.TemporaryDirectory() as tmp, patch.object(ats,"run",return_value={
                "jobs":0,"health":{"boards":{"workable:fixture":{"status":status,"error":"source failure"}}}}):
                self.assertEqual(isolated_snapshot(dict(DATA,boards=[WORKABLE]),Path(tmp)),1)
