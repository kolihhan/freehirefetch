import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import on_demand_web as web

SOURCE={"provider":"tencent","page_size":2,"max_pages":2,"detail_limit":1}
def row(i,full=False):
    return {"id":str(i),"title":"Engineer","url":"https://careers.tencent.com/jobdesc.html?postId="+str(i),
            "market":"CN","location":"深圳","updated_at":"2026-12-03",
            "responsibilities":"Build systems","requirements":"Python" if full else "",
            "jd_kind":"RESPONSIBILITIES_AND_REQUIREMENTS" if full else "PARTIAL_JD"}
def response(total,rows):
    return {"status":"EMPLOYER_JSON_RETRIEVED","text":"fixture","employer_evidence":{"reported_total":total,"rows":rows}},b"{}"

class EmployerScanTests(unittest.TestCase):
    def scan(self,source,responses):
        with tempfile.TemporaryDirectory() as temp,patch.object(web,"fetch_http",side_effect=responses) as fetch,patch.object(web.time,"sleep"):
            result=web.scan_employer(source,Path(temp)/"scan","proxy")
            import json
            rows=json.loads((Path(temp)/"scan/jobs.json").read_text())
            return result,rows,[x.args[0]["url"] for x in fetch.call_args_list]
    def test_bounded_validation(self):
        base={"request_id":"test","mode":"employer_scan","sources":[SOURCE]}
        self.assertEqual(web.validate(base),base)
        for source in (dict(SOURCE,max_pages=6),dict(SOURCE,page_size=True),dict(SOURCE,provider="other"),
                       dict(SOURCE,provider="amazon"),dict(SOURCE,detail_limit=6)):
            with self.assertRaises(ValueError):
                web.validate(dict(base,sources=[source]))
    def test_total_matched_and_detail(self):
        report,rows,urls=self.scan(SOURCE,[response(3,[row(1),row(2)]),response(3,[row(3)]),response(None,[row(1,True)])])
        self.assertEqual(report["status"],"REPORTED_TOTAL_MATCHED")
        self.assertEqual(report["unique_rows"],3)
        self.assertEqual(report["detail_completed"],1)
        self.assertEqual(rows[0]["market"],"CN")
        self.assertEqual(rows[0]["jd_origin"],"MATCHED_DETAIL")
        self.assertIn("pageIndex=2",urls[1])
    def test_unstable_retains_accepted_page(self):
        for second in (response(4,[row(2),row(3)]),response(5,[row(3),row(4)]),response(4,[row(3)])):
            report,rows,urls=self.scan(SOURCE,[response(4,[row(1),row(2)]),second])
            self.assertEqual(report["status"],"UNSTABLE")
            self.assertEqual(len(rows),2)
            self.assertEqual(len(urls),2)
    def test_cap_and_detail_conflict(self):
        bad=dict(row(1,True),updated_at="2026-12-04")
        report,rows,urls=self.scan(dict(SOURCE,max_pages=1),[response(5,[row(1),row(2)]),response(None,[bad])])
        self.assertEqual(report["status"],"CAPPED")
        self.assertEqual(report["detail_failures"][0]["reason"],"LIST_DETAIL_CONFLICT")
        self.assertEqual(rows[0]["jd_kind"],"PARTIAL_JD")
    def test_restriction_stops_provider(self):
        report,rows,urls=self.scan(SOURCE,[({"status":"ACCESS_RESTRICTED"},None)])
        self.assertEqual(report["status"],"SOURCE_ERROR")
        self.assertEqual(rows,[])
        self.assertEqual(len(urls),1)
