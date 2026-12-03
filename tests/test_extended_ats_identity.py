import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from public_quality import build, collect, role_identity, additional_ats_identity

NOW = datetime(2026,12,3,tzinfo=timezone.utc)


class ExtendedATSIdentityTests(unittest.TestCase):
    def key(self, url):
        return role_identity({"url":url})

    def test_workable_exact_role_and_application_aliases(self):
        urls = ["https://apply.workable.com/j/810BA3B625",
                "https://apply.workable.com/j/810ba3b625/apply",
                "https://apply.workable.com/nus-enterprise/j/810BA3B625?utm_source=example"]
        self.assertEqual({self.key(u) for u in urls}, {("exact","workable","810BA3B625")})
        self.assertNotEqual(self.key(urls[0]), self.key("https://apply.workable.com/j/97A1D5DA31"))

    def test_teamtailor_board_scoped_numeric_id(self):
        root="https://thesoftwarepracticepteltd.teamtailor.com/jobs/"
        self.assertEqual(self.key(root+"8752825-senior-net-developer"),self.key(root+"8752825-renamed?ref=feed"))
        self.assertEqual(self.key(root+"8752825"),("exact","thesoftwarepracticepteltd.teamtailor.com","8752825"))
        self.assertNotEqual(self.key(root+"8752825"), self.key("https://rushdigital.teamtailor.com/jobs/8752825"))

    def test_no_inference_from_generic_or_unsafe_urls(self):
        for url in ("https://apply.workable.com/nus-enterprise",
                    "https://apply.workable.com/j/810BA3B625/other",
                    "https://apply.workable.com.evil.example/j/810BA3B625",
                    "https://fixture.teamtailor.com/jobs",
                    "https://fixture.teamtailor.com/jobs/123#different",
                    "https://fixture.teamtailor.com/jobs/123/apply"):
            with self.subTest(url=url):
                self.assertEqual(self.key(url),("literal",url))
        self.assertIsNone(self.key("https://user@apply.workable.com/j/810BA3B625"))

    def test_projection_merge_direct_routes_not_aggregator_hints(self):
        rows = [dict(source="official-ats",title="AI Engineer",company="Fixture",
                     location="Singapore",url="https://apply.workable.com/j/810BA3B625"),
                dict(source="official-ats",title="AI Engineer",company="Fixture",
                     location="Malaysia",url="https://apply.workable.com/j/810BA3B625/apply"),
                dict(source="freehire",title="AI Engineer",company="Fixture",
                     url="https://freehire.me/jobs/example",provider_source="workable",
                     external_id="fixture:810BA3B625")]
        jobs,_=build(rows,NOW)
        self.assertEqual(len(jobs),2)
        direct=next(j for j in jobs if j["identity_quality"]=="EXACT_ROLE")
        aggregator=next(j for j in jobs if j["identity_quality"]=="AGGREGATOR_ID")
        self.assertEqual(len(direct["observations"]),2)
        self.assertEqual(direct["location_markets"],["MY","SG"])
        self.assertFalse(direct["fresh_full_jd"])
        self.assertFalse(direct["application_evidence"])
        with patch("public_quality.additional_ats_identity",return_value=None):
            old,_=build(rows,NOW)
        self.assertEqual(aggregator["id"],next(j["id"] for j in old if j["identity_quality"]=="AGGREGATOR_ID"))

    def test_checked_out_inventory_identity_migration(self):
        root=Path(__file__).resolve().parents[1]
        if not (root/"feed/clean/index.json").exists():
            self.skipTest("checked-out public inventory unavailable")
        rows,_,_,_=collect(root)
        with patch("public_quality.additional_ats_identity",return_value=None):
            before=[role_identity(r) for r in rows]
        after=[role_identity(r) for r in rows]
        changes=[(old,new) for old,new in zip(before,after) if old!=new]
        for old,new in changes:
            self.assertEqual(old[0],"literal")
            self.assertEqual(new[0],"exact")
            self.assertTrue(new[1]=="workable" or new[1].endswith(".teamtailor.com"))
        print("ATS_IDENTITY_MIGRATION observations=%d changed=%d old_keys=%d new_keys=%d" %
              (len(rows),len(changes),len(set(before)-{None}),len(set(after)-{None})))
