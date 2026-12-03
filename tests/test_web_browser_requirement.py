import json
import tempfile
import unittest
from pathlib import Path
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch
import on_demand_web as web


class BrowserRequirementTests(unittest.TestCase):
    def test_fixed_structured_modes_skip_browser(self):
        for req in (
            {"request_id":"test","mode":"cn_post_probe","providers":["netease"]},
            {"request_id":"test","mode":"employer_scan","sources":[{"provider":"amazon","page_size":5,"max_pages":1,"detail_limit":0}]},
        ):
            self.assertFalse(web.browser_required(req))

    def test_generic_targets_still_use_browser(self):
        req={"request_id":"test","targets":[{"url":"https://example.org/jobs","kind":"role","expected_title":""}]}
        self.assertTrue(web.browser_required(req))

    def test_invalid_requests_fail_before_skip(self):
        with self.assertRaises(ValueError):
            web.browser_required({"request_id":"test","mode":"cn_post_probe","providers":["other"]})

    def test_cli_output_without_browser_or_network(self):
        req={"request_id":"test","mode":"cn_post_probe","providers":["netease"]}
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)/"request.json"
            p.write_text(json.dumps(req))
            out=StringIO()
            with patch("sys.argv",["on_demand_web.py","--request",str(p),"--browser-requirement"]),redirect_stdout(out),patch.object(web,"Proxy",side_effect=AssertionError("network setup forbidden")):
                self.assertEqual(web.main(),0)
            self.assertEqual(out.getvalue(),"browser_required=false\n")
