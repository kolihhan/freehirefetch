"""Public source evidence priority, not personal eligibility filtering."""
import json
import tempfile
import unittest
from pathlib import Path
from application_probe import load_jobs, select

URL = "https://job-boards.greenhouse.io/example/jobs/"

class EvidenceFirstProbeTests(unittest.TestCase):
    def test_generic_technical_role_with_substantive_llm_duty_survives(self):
        row = {"key":"llm-duty","market":"SG","title":"Software Engineer",
               "url":URL+"12345","evidence":"full_jd",
               "description_text":"Responsibilities: Develop LLM systems for customer support. Requirements: Python."}
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            p=root/"feed/ats/markets/SG.json"
            p.parent.mkdir(parents=True)
            p.write_text(json.dumps({"jobs":[row]}))
            result=load_jobs(root)
        self.assertEqual([r["key"] for r in result],["llm-duty"])
        self.assertEqual(result[0]["probe_quality"],"CORE_FULL")

    def test_quality_lane_and_oldest_exploration_both_get_budget(self):
        unknown=[{"key":"u"+str(i),"market":"SG","title":"AI Engineer","url":URL+str(10000+i)} for i in range(20)]
        core=[{"key":"c"+str(i),"market":"SG","title":"AI Engineer","url":URL+str(20000+i),
               "probe_quality":"CORE_FULL"} for i in range(10)]
        previous={r["key"]:{"checked_at":"2026-11-27T00:00:00Z"} for r in core}
        chosen=select(unknown+core,previous,8)
        self.assertEqual(len(chosen),8)
        self.assertEqual(len({r["key"] for r in chosen}),8)
        self.assertEqual(sum(r["key"].startswith("c") for r in chosen),6)
        self.assertEqual(sum(r["key"].startswith("u") for r in chosen),2)

    def test_requirements_only_are_not_promoted_to_core_full(self):
        row = {"key":"ordinary","market":"SG","title":"Software Engineer",
               "url":URL+"12346","evidence":"full_jd",
               "description_text":"Responsibilities: Maintain payroll APIs. Requirements: Familiarity with LLM, NLP and RAG."}
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            p=root/"feed/ats/markets/SG.json"
            p.parent.mkdir(parents=True)
            p.write_text(json.dumps({"jobs":[row]}))
            result=load_jobs(root)
        self.assertTrue(all(r.get("probe_quality")!="CORE_FULL" for r in result))
