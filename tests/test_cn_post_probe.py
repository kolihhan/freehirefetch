import json
import unittest
from unittest.mock import MagicMock,patch
from urllib.error import HTTPError
import on_demand_web as web

class FixedPublicSearchTests(unittest.TestCase):
    def test_request_bounds(self):
        valid={"request_id":"fixture","mode":"cn_post_probe","providers":["netease","bytedance"]}
        self.assertEqual(web.validate(valid),valid)
        for req in (dict(valid,url="https://example.com"),dict(valid,body={}),
                    dict(valid,providers=["netease","netease"]),dict(valid,providers=["other"]),
                    dict(valid,providers=[{}]),dict(valid,providers=[])):
            with self.assertRaises(ValueError):
                web.validate(req)

    def test_fixed_posts(self):
        for provider,host in (("netease","hr.163.com"),("bytedance","jobs.bytedance.com")):
            url,body=web.cn_post_spec(provider)
            self.assertEqual(web.public_url(url).hostname,host)
            self.assertEqual(body.get("pageSize",body.get("limit")),5)
            response=MagicMock()
            response.status=200
            response.geturl.return_value=url
            response.headers={"Content-Type":"application/json"}
            payload={"code":200,"data":{"list":[{"id":"123"}],"total":1}} if provider=="netease" else {"code":0,"data":{"job_post_list":[{"id":"123"}],"count":1}}
            response.read.return_value=json.dumps(payload).encode()
            opener=MagicMock()
            opener.open.return_value.__enter__.return_value=response
            with patch.object(web,"build_opener",return_value=opener) as factory:
                obs,raw=web.fetch_cn_post_probe(provider,"proxy")
            req=opener.open.call_args.args[0]
            self.assertEqual(req.get_method(),"POST")
            self.assertEqual(req.full_url,url)
            self.assertEqual(json.loads(req.data),body)
            self.assertIs(factory.call_args.args[-1],web.NoPostRedirect)
            self.assertEqual(obs["status"],"SEARCH_SCHEMA_OBSERVED")
            self.assertEqual(obs["returned_rows"],1)

    def test_invalid_payload_and_restriction(self):
        with self.assertRaises(ValueError):
            web.parse_cn_post_probe("netease",b'{"code":500,"data":{"list":[]}}')
        with self.assertRaises(ValueError):
            web.parse_cn_post_probe("bytedance",json.dumps({"data":{"job_post_list":[{}]*6}}).encode())
        self.assertIsNone(web.NoPostRedirect().redirect_request(None,None,302,"",{},"https://example.org/"))
        opener=MagicMock()
        opener.open.side_effect=HTTPError("https://hr.163.com",429,"blocked",{"Retry-After":"60"},None)
        with patch.object(web,"build_opener",return_value=opener):
            obs,raw=web.fetch_cn_post_probe("netease","proxy")
        self.assertEqual(obs["status"],"ACCESS_RESTRICTED")
        self.assertIsNone(raw)
        self.assertEqual(opener.open.call_count,1)
