import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import ats_discovery as ats

CLOCK = "2026-12-03T17:40:38+00:00"
WORKABLE = {"ats":"workable","slug":"fixture","company":"Fixture","markets":["SG","MY"]}
TEAMTAILOR = dict(WORKABLE,ats="teamtailor")
LEGACY = dict(WORKABLE,ats="greenhouse")


def raw(title="Software Engineer", description="Develop and maintain backend APIs.", market="SG", id="810BA3B625"):
    return {"id":id,"title":title,"description":description,"market":market,
            "location":"Singapore" if market=="SG" else "Malaysia",
            "url":"https://apply.workable.com/j/"+id}


class OptInScopeTests(unittest.TestCase):
    def test_retain_general_and_unknown_evidence(self):
        for board in (WORKABLE, TEAMTAILOR):
            for title in ("Software Engineer","DevOps Engineer","QA Engineer","Business Analyst",
                          "Software Engineering Intern","Account Executive","Unclassified Role"):
                with self.subTest(ats=board["ats"],title=title):
                    item=ats.normalize(board,raw(title),CLOCK)
                    self.assertEqual(item["lane"],"GENERAL")
                    self.assertEqual(item["triage_priority"],"LOW")
                    self.assertEqual(item["market"],"SG")

    def test_preserve_ai_priority_and_legacy_filter(self):
        for board in (WORKABLE,TEAMTAILOR,LEGACY):
            item=ats.normalize(board,raw("AI Engineer","Build LLM agents."),CLOCK)
            self.assertEqual(item["lane"],"AI")
            self.assertEqual(item["triage_priority"],"HIGH")
        self.assertIsNone(ats.normalize(LEGACY,raw(),CLOCK))
        self.assertIsNone(ats.normalize(LEGACY,raw("Account Executive","We develop LLM agents."),CLOCK))
        self.assertEqual(ats.normalize(WORKABLE,raw("Account Executive","We develop LLM agents."),CLOCK)["lane"],"GENERAL")
        secondary=ats.normalize(dict(LEGACY,my_swe=True),raw(market="MY"),CLOCK)
        self.assertEqual(secondary["lane"],"MY_SWE_SECONDARY")

    def test_reject_missing_identity_or_unassigned_market(self):
        for board in (WORKABLE,TEAMTAILOR):
            for item in (dict(raw(),market=None),dict(raw(),market="US"),
                         dict(raw(),title=""),dict(raw(),id=""),dict(raw(),url="")):
                self.assertIsNone(ats.normalize(board,item,CLOCK))

    def test_real_snapshot_preserves_both_lanes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            rows=[raw("AI Engineer","Build LLM agents.",id="810BA3B625"),
                  raw("Software Engineer",id="97A1D5DA31"),
                  raw("DevOps Engineer",market="MY",id="DB9FA30364")]
            with patch.object(ats,"listing",return_value=rows):
                result=ats.run(root,[WORKABLE],clock=CLOCK)
            self.assertEqual(result["jobs"],3)
            self.assertEqual(result["health"]["boards"]["workable:fixture"]["candidates"],3)
            import json
            current=json.loads((root/"feed/ats/current.json").read_text())
            self.assertEqual({r["lane"] for r in current["jobs"]},{"AI","GENERAL"})
            self.assertEqual({r["market"] for r in current["jobs"]},{"SG","MY"})
