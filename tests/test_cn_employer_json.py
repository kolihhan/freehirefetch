import json
import unittest
from on_demand_web import employer_json

T="https://careers.tencent.com/tencentcareer/api/post/"
Q=T+"Query?area=cn&pageIndex=1&pageSize=5&language=zh-cn"
ID="2084989068860633088"
D=T+"ByPostId?postId="+ID+"&language=zh-cn"
A="https://www.amazon.jobs/zh/search.json?offset=0&result_limit=5&sort=recent&country=CHN"
TX={"PostId":ID,"RecruitPostName":"Engineer","CountryName":"中国","LocationName":"深圳",
    "Responsibility":"Build systems","PostURL":"http://careers.tencent.com/jobdesc.html?postId="+ID,
    "LastUpdateTime":"2026年12月03日"}
AM={"id_icims":"10619811","title":"IT Support Engineer","country_code":"CHN","location":"CN, Shanghai",
    "company_name":"Amazon","job_path":"/zh/jobs/10619811/it-support-engineer",
    "description":"Responsibilities","basic_qualifications":"Qualifications","preferred_qualifications":"Preferred",
    "posted_date":"December  3, 2026","url_next_step":"https://account.amazon.jobs/jobs/10619811/apply"}

def parse(data,url):
    return employer_json(json.dumps(data).encode(),url)

class EmployerJSONTests(unittest.TestCase):
    def test_tencent_listing_partial_and_update_date(self):
        r=parse({"Code":200,"Data":{"Count":2031,"Posts":[TX]}},Q)
        self.assertEqual(r["reported_total"],2031)
        row=r["rows"][0]
        self.assertEqual(row["market"],"CN")
        self.assertEqual(row["jd_kind"],"PARTIAL_JD")
        self.assertEqual(row["posted_at"],"")
        self.assertEqual(row["updated_at"],"2026-12-03")
        self.assertTrue(row["url"].startswith("https://"))

    def test_tencent_detail_identity_no_inferred_market(self):
        r=parse({"Code":200,"Data":dict(TX,Requirement="Python")},D)["rows"][0]
        self.assertIsNone(r["market"])
        self.assertEqual(r["jd_kind"],"RESPONSIBILITIES_AND_REQUIREMENTS")
        with self.assertRaises(ValueError):
            parse({"Code":200,"Data":dict(TX,PostId="1111111111111111111")},D)

    def test_amazon_routes_and_jd(self):
        r=parse({"error":None,"hits":260,"jobs":[AM]},A)["rows"][0]
        self.assertEqual(r["posted_at"],"2026-12-03")
        self.assertEqual(r["market"],"CN")
        self.assertIn("Preferred",r["requirements"])
        self.assertEqual(r["application_status"],"UNVERIFIED")

    def test_observed_amazon_account_com_alias(self):
        route="https://account.amazon.com/jobs/10619811/apply"
        r=parse({"error":None,"hits":260,"jobs":[dict(AM,url_next_step=route)]},A)["rows"][0]
        self.assertEqual(r["apply_url"],route)
        self.assertEqual(r["application_status"],"UNVERIFIED")
        for bad in ("https://account.amazon.com/jobs/123/apply",
                    "https://account.amazon.com.example.org/jobs/10619811/apply",
                    "https://account.amazon.com/jobs/10619811/apply?x=1"):
            with self.assertRaises(ValueError):
                parse({"error":None,"hits":260,"jobs":[dict(AM,url_next_step=bad)]},A)

    def test_reject_duplicate_wrong_country_bad_route_and_error(self):
        for rows in ([AM,AM],[dict(AM,country_code="USA")],[dict(AM,job_path="/zh/jobs/123/wrong")],
                     [dict(AM,url_next_step="https://account.amazon.jobs/jobs/123/apply")]):
            with self.assertRaises(ValueError):
                parse({"error":None,"hits":260,"jobs":rows},A)
        with self.assertRaises(ValueError):
            parse({"Code":500,"Data":{"Posts":[],"Count":0}},Q)
        with self.assertRaises(ValueError):
            parse({"Code":200,"Data":{"Count":1,"Posts":[dict(TX,CountryName="美国")]}},Q)
