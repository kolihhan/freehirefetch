import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import ats_discovery as ats
from on_demand_web import teamtailor_rss
from teamtailor_feed import teamtailor_rss as shared_parser

BOARD={"ats":"teamtailor","slug":"fixture","company":"Fixture","markets":["SG","MY"]}
CLOCK="2026-12-03T17:35:00+00:00"


def item(i, countries=("Singapore","Malaysia")):
    locations="".join("<l:location><l:country>"+c+"</l:country></l:location>" for c in countries)
    return f"""<item><guid>e29fb496-440c-45dd-b8ab-{i:012d}</guid><title>AI Engineer</title>
    <link>https://fixture.teamtailor.com/jobs/{i}-engineer</link>
    <description>Develop LLM agents.</description><pubDate>Tue, 17 Nov 2026 17:10:49 +0800</pubDate>
    <l:locations>{locations}</l:locations></item>"""


def feed(*items):
    return ('<rss xmlns:l="https://teamtailor.com/locations"><channel>'+''.join(items)+'</channel></rss>').encode()


class TeamtailorCollectorTests(unittest.TestCase):
    def test_shared_parser_paginated_and_market_scoped(self):
        self.assertIs(teamtailor_rss,shared_parser)
        with patch.object(ats,"request_rss",side_effect=[feed(item(1),item(2,("Indonesia",))),feed(item(3)),feed()]) as fetch:
            rows=ats.teamtailor_listing(BOARD,page_size=2,max_pages=4)
        self.assertEqual(len(rows),4)
        self.assertEqual({r["market"] for r in rows},{"SG","MY"})
        self.assertEqual(len({ats.snapshot_key(BOARD,r) for r in rows}),4)
        self.assertEqual([x.args[0].split("?")[1] for x in fetch.call_args_list],
                         ["offset=0&per_page=2","offset=2&per_page=2","offset=4&per_page=2"])

    def test_repeated_page_and_short_nonterminal_rejected(self):
        for pages in ([feed(item(1)),feed(item(1))],
                      [feed(item(1)),feed(item(2))]):
            with patch.object(ats,"request_rss",side_effect=pages):
                with self.assertRaises(ValueError):
                    ats.teamtailor_listing(BOARD,page_size=2,max_pages=3)
        with patch.object(ats,"request_rss",side_effect=[feed(item(1),item(2)),feed(item(2),item(3))]):
            with self.assertRaises(ValueError):
                ats.teamtailor_listing(BOARD,page_size=2,max_pages=3)

    def test_page_cap_partial(self):
        with patch.object(ats,"request_rss",return_value=feed(item(1))):
            with self.assertRaises(ats.PartialListing) as err:
                ats.teamtailor_listing(BOARD,page_size=1,max_pages=1)
        self.assertEqual(len(err.exception.rows),2)

    def test_retains_on_empty_and_invalid_xml(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            with patch.object(ats,"request_rss",side_effect=[feed(item(1)),feed()]):
                first=ats.run(root,[BOARD],clock=CLOCK)
            self.assertEqual(first["jobs"],2)
            self.assertEqual(first["health"]["boards"]["teamtailor:fixture"]["status"],"PARTIAL")
            for response, status in ((feed(),"PARTIAL"),(b"<broken","FAILED")):
                with patch.object(ats,"request_rss",return_value=response):
                    result=ats.run(root,[BOARD],clock=CLOCK)
                self.assertEqual(result["jobs"],2)
                self.assertEqual(result["health"]["boards"]["teamtailor:fixture"]["status"],status)
                self.assertFalse(any(e["kind"]=="REMOVED_FROM_FEED" for e in result["events"]))
