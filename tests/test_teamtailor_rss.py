import unittest
from on_demand_web import teamtailor_rss

URL = "https://fixture.teamtailor.com/jobs.rss"
ITEM = """<item><guid>e29fb496-440c-45dd-b8ab-0ef7f1c6d298</guid>
<title>Engineer</title><link>https://fixture.teamtailor.com/jobs/123-engineer</link>
<description>&lt;p&gt;Build software&lt;/p&gt;</description>
<pubDate>Tue, 17 Nov 2026 17:10:49 +0800</pubDate>
<remoteStatus>hybrid</remoteStatus>
<l:locations><l:location><l:country>Singapore</l:country><l:city>Singapore</l:city></l:location>
<l:location><l:country>Indonesia</l:country></l:location></l:locations></item>"""


def feed(item):
    return ('<rss xmlns:l="https://teamtailor.com/locations"><channel>'+item+'</channel></rss>').encode()


class TeamtailorRSSTests(unittest.TestCase):
    def test_structured_listing(self):
        row,=teamtailor_rss(feed(ITEM),URL)
        self.assertEqual(row["id"],"e29fb496-440c-45dd-b8ab-0ef7f1c6d298")
        self.assertEqual([x["market"] for x in row["locations"]],["SG",None])
        self.assertEqual(row["published_at"],"2026-11-17T17:10:49+08:00")
        self.assertEqual(row["description"],"<p>Build software</p>")
        self.assertEqual(row["remote_status"],"hybrid")

    def test_empty_valid_channel(self):
        self.assertEqual(teamtailor_rss(feed(""),URL),[])

    def test_reject_untrusted_identity_and_duplicate(self):
        for body in (ITEM.replace("fixture.teamtailor.com/jobs/123","other.teamtailor.com/jobs/123"),
                     ITEM.replace("jobs/123-engineer","jobs"),ITEM+ITEM):
            with self.assertRaises(ValueError):
                teamtailor_rss(feed(body),URL)

    def test_reject_dtd_and_non_teamtailor(self):
        for body in (b'<!DOCTYPE rss [<!ENTITY x "test">]>'+feed(ITEM), feed(ITEM).decode().encode("utf-16")):
            with self.assertRaises(ValueError):
                teamtailor_rss(body,URL)
        with self.assertRaises(ValueError):
            teamtailor_rss(feed(ITEM),"https://example.org/jobs.rss")
