import unittest
from datetime import datetime, timezone
from public_quality import build, clean_text, collect, write_review_index, REVIEW_COLUMNS
from tempfile import TemporaryDirectory
from pathlib import Path
import json

NOW = datetime(2026,11,28,tzinfo=timezone.utc)

class QualityTests(unittest.TestCase):

    def test_freehire_observation_preserves_original_provider_identity(self):
        from candidate_snapshot import build_candidate_snapshot
        snapshot=build_candidate_snapshot({"SG":[dict(
            public_slug="provider-role", title="AI Engineer", company_name="Example",
            location="Singapore", source="linkedin", external_id="4495907441",
            url="https://freehire.me/api/v1/go/provider-role",
            description="Develop LLM agents.", category="ai_engineering")]},
            generated_at="2026-11-28T00:00:00Z",mode="full")
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"feed").mkdir()
            (root/"feed/coldstart.json").write_text(json.dumps(snapshot))
            rows,_,_,probes=collect(root,now=NOW)
            jobs,_=build(rows,NOW,probes)
        self.assertEqual(len(jobs),1)
        self.assertEqual(jobs[0]["identity_quality"],"AGGREGATOR_ID")
        self.assertFalse(jobs[0]["fresh_full_jd"])
        self.assertEqual(jobs[0]["url"],"https://freehire.me/api/v1/go/provider-role")
        observation=jobs[0]["observations"][0]
        self.assertEqual(observation["source"],"freehire")
        self.assertEqual(observation["provider_source"],"linkedin")
        self.assertEqual(observation["external_id"],"4495907441")

    def test_freehire_provider_evidence_survives_excerpt_boundary(self):
        from candidate_snapshot import build_candidate_snapshot
        description = ("Company overview. " * 50 +
                       "Responsibilities: Build LLM agents and RAG systems. "
                       "Requirements: 3+ years of software engineering experience.")
        snapshot = build_candidate_snapshot({"SG": [dict(
            public_slug="provider-ai", title="AI Engineer", company_name="Example",
            location="Singapore", url="https://freehire.me/jobs/provider-ai",
            description=description, category="ai_engineering")]},
            generated_at="2026-11-28T00:00:00Z", mode="full")
        candidate = snapshot["candidates"][0]
        self.assertNotIn("Responsibilities", candidate["description_excerpt"])
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "feed").mkdir()
            (root / "feed/coldstart.json").write_text(json.dumps(snapshot))
            rows, _, _, probes = collect(root, now=NOW)
            jobs, _ = build(rows, NOW, probes)
        self.assertEqual(len(jobs), 1)
        tags = jobs[0]["role_tags"]
        self.assertEqual(tags["ai_depth"], "AI_SYSTEM_DEVELOPMENT")
        self.assertEqual(tags["experience_min_mentions"], [3])
        self.assertEqual(tags["text_evidence_grade"], "THIRD_PARTY_TEXT")
        self.assertFalse(jobs[0]["fresh_full_jd"])
        self.assertIsNone(jobs[0]["jd_ref"])

    def test_provider_tags_never_override_first_party_or_conflicting_title(self):
        from candidate_snapshot import build_candidate_snapshot
        url="https://jobs.ashbyhq.com/example/12345678-1234-1234-1234-123456789abc"
        snapshot=build_candidate_snapshot({"SG":[dict(public_slug="provider-ai",
            title="AI Engineer",company_name="Example",url=url,
            description="Overview. "*70+"Responsibilities: Develop LLM agents. Requirements: 3+ years of experience.")]},
            generated_at="2026-11-28T00:00:00Z",mode="full")
        provider=dict(snapshot["candidates"][0], source="freehire",
                      excerpt=snapshot["candidates"][0]["description_excerpt"])
        for title in ("AI Engineer","Software Engineer"):
            with self.subTest(title=title):
                official=dict(source="official-ats",title=title,company="Example",url=url,
                              _tag_grade="FIRST_PARTY_FULL",_tag_text="Maintain ordinary APIs.")
                jobs,_=build([provider,official],NOW)
                self.assertEqual(len(jobs),1)
                tags=jobs[0]["role_tags"]
                self.assertEqual(tags["text_evidence_grade"],"FIRST_PARTY_FULL")
                self.assertEqual(tags["experience_min_mentions"],[])
                self.assertNotEqual(tags["ai_depth"],"AI_SYSTEM_DEVELOPMENT")

    def test_routing_change_invalidates_only_affected_role_fingerprints(self):
        from unittest.mock import patch
        rows=[dict(source="market-api", title="AI Engineer", company="Example",
                   url="https://sg.jobstreet.com/job/123", location="Central Region", market="SG"),
              dict(source="freehire", title="AI Engineer", company="Example",
                   url="https://freehire.me/jobs/stable", location="Singapore", market="SG")]
        # Hold raw observations fixed and simulate the pre-expansion resolver.
        with patch("public_quality.location_markets", side_effect=lambda value, *_: ["SG"] if value=="Singapore" else []):
            previous,_=build(rows,NOW)
        current,_=build(rows,NOW)
        old={j["url"]:j for j in previous}
        new={j["url"]:j for j in current}
        affected=rows[0]["url"]
        stable=rows[1]["url"]
        self.assertEqual(old[affected]["location_markets"],[])
        self.assertEqual(new[affected]["location_markets"],["SG"])
        self.assertEqual(old[affected]["id"],new[affected]["id"])
        self.assertNotEqual(old[affected]["content_fingerprint"],new[affected]["content_fingerprint"])
        self.assertEqual(old[stable]["content_fingerprint"],new[stable]["content_fingerprint"])

    def test_explicit_local_place_names_recover_market_without_query_facets(self):
        cases = [("Wuxi, Jiangsu, cn", ["CN"]), ("无锡", ["CN"]),
                 ("Petaling Jaya, my", ["MY"]), ("Kota Bharu, Kelantan", ["MY"]),
                 ("Kuching, Sarawak", ["MY"]), ("Malacca City, Malacca", ["MY"]),
                 ("Hong Kong, Hong Kong, cn", []), ("Remote, Any Location, IN", []),
                 ("", [])]
        for i, (location, expected) in enumerate(cases):
            with self.subTest(location=location):
                jobs, _ = build([dict(source="freehire", market="SG",
                    title="AI Engineer", company="Example", location=location,
                    url=f"https://freehire.me/jobs/location-{i}")], NOW)
                self.assertEqual(jobs[0]["location_markets"], expected)
                self.assertEqual(jobs[0]["observed_markets"], ["SG"])

    def test_sg_jobstreet_region_requires_matching_native_source(self):
        cases = [("https://sg.jobstreet.com/job/123", "Queenstown, Central Region", ["SG"]),
                 ("https://sg.jobstreet.com/job/124", "West Region", ["SG"]),
                 ("https://sg.jobstreet.com/job/125", "Central Region (City Area)", ["SG"]),
                 ("https://freehire.me/jobs/unknown-region", "Central Region", []),
                 ("https://my.jobstreet.com/job/126", "Central Region", []),
                 ("https://sg.jobstreet.com/job/127", "Limassol, Cyprus", []),
                 ("https://sg.jobstreet.com/job/128", "Central Region, India", [])]
        for url, location, expected in cases:
            with self.subTest(url=url, location=location):
                jobs, _ = build([dict(source="market-api", market="SG",
                    title="AI Engineer", company="Example", location=location,
                    url=url)], NOW)
                self.assertEqual(jobs[0]["location_markets"], expected)

    def test_coldstart_recovery_survives_empty_delta_without_freshness_claim(self):
        old = dict(public_slug="old", source_url="https://freehire.me/jobs/old",
                   title="LLM Engineer", company="Example", location="Singapore",
                   market="SG", description_excerpt="Build LLM agents")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            feed = root / "feed"
            feed.mkdir()
            (feed / "coldstart.json").write_text(json.dumps({
                "generated_at": "2026-11-27T01:00:00+00:00",
                "candidates": [old], "unassigned_candidates": []}))
            (feed / "candidates.json").write_text(json.dumps({
                "generated_at": "2026-11-28T01:00:00+00:00", "candidates": []}))
            rows, _, _, probes = collect(root)
            jobs, audit = build(rows, NOW, probes)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["observations"][0]["discovery_freshness"], "RETAINED_UNVERIFIED")
        self.assertFalse(jobs[0]["fresh_full_jd"])

    def test_new_delta_supersedes_stale_coldstart_same_role(self):
        old = dict(public_slug="changed", source_url="https://freehire.me/jobs/changed",
                   title="Old AI Engineer", company="Example", location="Singapore", market="SG")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            feed = root / "feed"
            feed.mkdir()
            (feed / "coldstart.json").write_text(json.dumps({
                "generated_at": "2026-11-27T01:00:00+00:00", "candidates": [old]}))
            (feed / "candidates.json").write_text(json.dumps({
                "generated_at": "2026-11-28T01:00:00+00:00",
                "candidates": [dict(old, title="LLM Engineer")]}))
            rows, _, _, probes = collect(root)
            jobs, _ = build(rows, NOW, probes)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["title"], "LLM Engineer")
        self.assertFalse(jobs[0]["identity_conflict"])
        self.assertEqual(len(jobs[0]["observations"]), 1)

    def test_review_index_exposes_attributed_provider_ids_without_rekeying(self):
        rows=[dict(source="freehire",provider_source="linkedin",external_id="4495907441",
                   public_slug="provider-role", title="AI Engineer", company="Example",
                   market="SG",location="Singapore",source_url="https://freehire.me/api/v1/go/provider-role"),
              dict(source="freehire",provider_source="linkedin",external_id="4495907441",
                   public_slug="provider-role", title="AI Engineer", company="Example",
                   market="SG",location="Singapore",source_url="https://freehire.me/api/v1/go/provider-role"),
              dict(source="freehire",external_id="unattributed",
                   public_slug="provider-role", title="AI Engineer", company="Example",
                   market="SG",location="Singapore",source_url="https://freehire.me/api/v1/go/provider-role")]
        jobs,_=build(rows,NOW)
        stripped=[{k:v for k,v in row.items() if k not in {"provider_source","external_id"}} for row in rows]
        old,_=build(stripped,NOW)
        self.assertEqual(len(jobs),1)
        self.assertEqual(jobs[0]["id"],old[0]["id"])
        self.assertEqual(jobs[0]["content_fingerprint"],old[0]["content_fingerprint"])
        with TemporaryDirectory() as tmp:
            base=Path(tmp)
            write_review_index(jobs,base,"test")
            page=json.loads((base/"review-SG-000.json").read_text())
            self.assertEqual(page["version"],1)
            self.assertIn("provider_identities",page["columns"])
            self.assertEqual(page["columns"][-2:],["posted_at","first_seen"])
            row=dict(zip(page["columns"],page["rows"][0]))
            self.assertEqual(row["provider_identities"],[["linkedin","4495907441"]])
            self.assertEqual(row["identity_quality"],"AGGREGATOR_ID")
            self.assertIn("posted_at",row)
            self.assertIn("first_seen",row)

    def test_review_index_prioritizes_evidenced_early_career_ai_without_dropping_roles(self):
        rows = [
            dict(source="freehire", title="Senior AI Engineer", company="A", market="SG",
                 location="Singapore", url="https://freehire.me/jobs/senior",
                 excerpt="Build LLM agents. Requirements: 5+ years of engineering experience."),
            dict(source="freehire", title="AI Engineer", company="B", market="SG",
                 location="Singapore", url="https://freehire.me/jobs/title-only"),
            dict(source="market-api", title="Junior AI Engineer", company="C", market="SG",
                 location="Singapore", url="https://sg.jobstreet.com/job/123",
                 excerpt="Build LLM agents and develop RAG systems."),
        ]
        jobs, _ = build(rows, NOW)
        jobs.sort(key=lambda j: j["title"].startswith("Junior"))
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            meta = write_review_index(jobs, base, "test")
            page = json.loads((base / "review-SG-000.json").read_text())
            ranked = [dict(zip(page["columns"], row)) for row in page["rows"]]
            self.assertEqual(ranked[0]["title"], "Junior AI Engineer")
            self.assertEqual({r["id"] for r in ranked}, {j["id"] for j in jobs})
            self.assertEqual(meta["markets"]["SG"]["count"], 3)
            for r in ranked:
                j = next(j for j in jobs if j["id"] == r["id"])
                self.assertEqual(r["fingerprint"], j["content_fingerprint"])
                self.assertEqual(r["detail_path"], f"feed/clean/roles-{jobs.index(j)//25:04d}.json")
            self.assertTrue(all(not r["fresh_full_jd"] for r in ranked))

    def test_review_index_preserves_generic_titles_and_unknown_locations(self):
        rows = [
            dict(source="freehire",market="SG",title="Software Engineer",company="A",location="Singapore",
                 url="https://freehire.me/jobs/alpha"),
            dict(source="freehire",market="SG",title="Engineer",company="B",location="",
                 url="https://freehire.me/jobs/beta"),
            dict(source="freehire",market="SG",title="AI Engineer",company="C",location="Kuala Lumpur",
                 url="https://freehire.me/jobs/gamma"),
        ]
        jobs,_=build(rows,NOW)
        with TemporaryDirectory() as tmp:
            base=Path(tmp)
            meta=write_review_index(jobs,base,"snapshot-a")
            self.assertEqual(meta["markets"]["SG"]["count"],2)
            self.assertEqual(meta["markets"]["MY"]["count"],1)
            self.assertEqual(meta["markets"]["UNRESOLVED"]["count"],1)
            page=json.loads((base/"review-SG-000.json").read_text())
            self.assertEqual(page["snapshot_id"],"snapshot-a")
            self.assertEqual(page["columns"],list(REVIEW_COLUMNS))
            by_title={r[4]:r for r in page["rows"]}
            self.assertIn("Software Engineer",by_title)
            self.assertIn("Engineer",by_title)
            self.assertEqual(by_title["Engineer"][7],[])
            for r in page["rows"]:
                job=next(j for j in jobs if j["id"]==r[0])
                self.assertEqual(r[1],job["content_fingerprint"])
                self.assertEqual(r[2],f"feed/clean/roles-{jobs.index(job)//25:04d}.json")
            write_review_index([],base,"snapshot-b")
            self.assertFalse(list(base.glob("review-*.json")))


    def test_duplicate_market_query_not_location_proof(self):
        rows=[dict(source="freehire", market=m, public_slug="job-123",
                   source_url="https://freehire.me/api/v1/go/job-123?src=web",
                   title="AI Engineer", company="Example", location="", event_seq=5)
              for m in ("SG","CN","MY")]
        jobs, audit=build(rows,NOW)
        self.assertEqual(len(jobs),1)
        self.assertEqual(jobs[0]["observed_markets"],["CN","MY","SG"])
        self.assertEqual(jobs[0]["location_markets"],[])
        self.assertEqual(audit["duplicate_observations"],2)

    def test_unassigned_candidate_is_retained_with_market_facets_not_location(self):
        row = dict(market="UNVERIFIED", matched_markets=["SG", "CN", "MY"],
                   countries=["SG", "CN", "MY"], public_slug="shared-ai",
                   source_url="https://freehire.me/api/v1/go/shared-ai?src=web",
                   title="AI Engineer", company="Example", location="")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "feed/candidates.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"candidates": [], "unassigned_candidates": [row]}))
            rows, _, _, probes = collect(root)
            jobs, audit = build(rows, NOW, probes)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["observed_markets"], ["CN", "MY", "SG"])
        self.assertEqual(jobs[0]["location_markets"], [])
        self.assertEqual(jobs[0]["location_status"], "UNRESOLVED")
        self.assertEqual(audit["source_observations"]["freehire"], 1)

    def test_devglobal_source_visible_but_not_first_party_jd_or_live_apply(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "feed/devglobal"
            base.mkdir(parents=True)
            observed = "2026-11-27T20:00:00+00:00"
            item = dict(market="SG", source_id="180952401",
                        url="https://devglobaljobs.com/jobs/detail/180952401",
                        title="AI Agent Engineer", company="Example", location="Singapore")
            (base / "devglobal-sg-candidates.json").write_text(json.dumps(
                dict(market="SG", observed_at=observed, items=[item],
                     source_credit="Powered by Dev Global Jobs")))
            (base / "health.json").write_text(json.dumps(
                dict(SG=dict(coverage="PARTIAL_COVERAGE", pages=0, failed_pages=1,
                             observed_at="2026-11-28T00:00:00+00:00"))))
            rows, reads, health, probes = collect(root)
            jobs, audit = build(rows, NOW, probes)
            self.assertEqual(len(jobs), 1)
            self.assertEqual(audit["source_observations"]["devglobal"], 1)
            self.assertEqual(jobs[0]["identity_quality"], "UNVERIFIED_URL")
            self.assertFalse(jobs[0]["fresh_full_jd"])
            self.assertEqual(jobs[0]["application_evidence"], [])
            obs = jobs[0]["observations"][0]
            self.assertEqual(obs["discovery_freshness"], "RETAINED_UNVERIFIED")
            self.assertEqual(obs["observed_at"], observed)
            self.assertEqual(obs["source_credit"], "Powered by Dev Global Jobs")
            self.assertEqual(health["devglobal"]["SG"]["pages"], 0)

    def test_devglobal_aligned_snapshot_requires_recent_observation(self):
        for observed, expected in (
            ("2026-11-27T23:00:00+00:00", "OBSERVED_THIS_RUN"),
            ("2026-11-27T00:00:00+00:00", "OBSERVED_THIS_RUN"),
            ("2026-11-26T23:59:59+00:00", "RETAINED_UNVERIFIED"),
            ("2026-11-28T01:00:00+00:00", "RETAINED_UNVERIFIED"),
        ):
            with self.subTest(observed=observed), TemporaryDirectory() as tmp:
                root = Path(tmp)
                base = root / "feed/devglobal"
                base.mkdir(parents=True)
                item = dict(market="SG", source_id="123",
                            url="https://devglobaljobs.com/jobs/detail/123",
                            title="AI Engineer", company="Example", location="Singapore")
                (base / "devglobal-sg-candidates.json").write_text(json.dumps(
                    dict(market="SG", observed_at=observed, items=[item])))
                (base / "health.json").write_text(json.dumps(
                    dict(SG=dict(coverage="BOUNDED_SOURCE_END", pages=2,
                                 observed_at=observed))))
                rows, _, _, probes = collect(root, now=NOW)
                jobs, _ = build(rows, NOW, probes)
                self.assertEqual(len(jobs), 1)
                self.assertEqual(jobs[0]["observations"][0]["discovery_freshness"], expected)
                self.assertFalse(jobs[0]["fresh_full_jd"])
                self.assertEqual(jobs[0]["application_evidence"], [])

    def test_exact_query_identity_and_aliases(self):
        base="https://zhaopin.meituan.com/web/position/detail?jobUnionId="
        rows=[dict(source="ats",market="CN",url=base+i,title="AI Engineer",company="Meituan")
              for i in ("4933015251","4933015252")]
        rows.append(dict(rows[0],source="proxy",url=rows[0]["url"]+"&tracking=1"))
        jobs,audit=build(rows,NOW)
        self.assertEqual(len(jobs),2)
        self.assertEqual(audit["duplicate_observations"],1)

    def test_conflicting_title_does_not_transfer_jd(self):
        url="https://jobs.ashbyhq.com/example/12345678-1234-1234-1234-123456789abc"
        rows=[dict(source="ats",url=url,title="AI Engineer",company="Example",market="SG"),
              dict(source="proxy",url=url,title="Data Scientist",company="Example",market="SG",
                   jd_kind="full_jd",jd_checked_at=NOW.isoformat(),jd_ref="example")]
        jobs,audit=build(rows,NOW)
        self.assertEqual(len(jobs),1)
        self.assertTrue(jobs[0]["identity_conflict"])
        self.assertFalse(jobs[0]["fresh_full_jd"])

    def test_stale_jd_and_html(self):
        row=dict(source="ats",market="SG",url="https://jobs.ashbyhq.com/example/12345678-1234-1234-1234-123456789abc",
                 title="AI Engineer",company="Example",location="Singapore",
                 jd_kind="full_jd",jd_checked_at="2026-11-20T00:00:00Z",jd_ref="example",
                 excerpt="<p>Build &amp; test</p><script>bad</script>")
        jobs,_=build([row],NOW)
        self.assertFalse(jobs[0]["fresh_full_jd"])
        self.assertEqual(jobs[0]["excerpt"],"Build & test")
        self.assertEqual(jobs[0]["location_markets"],["SG"])
        self.assertEqual(clean_text("<b>one</b><p>two</p>"),"one two")
        self.assertEqual(clean_text("AI Engineer (R&D)"),"AI Engineer (R&D)")
        self.assertEqual(clean_text("大模型编排调度工程师（训练&推理方向）"),"大模型编排调度工程师（训练&推理方向）")

    def test_unknown_urls_preserved_without_unsafe_fuzzy_merge(self):
        rows=[dict(source="other",url="https://example.com/job?id="+i,title="Engineer",company="Example")
              for i in ("1","2")]
        jobs,_=build(rows,NOW)
        self.assertEqual(len(jobs),2)

    def test_route_evidence_is_exact_title_and_time_bound(self):
        url="https://jobs.ashbyhq.com/example/12345678-1234-1234-1234-123456789abc"
        row=dict(source="official-ats",url=url,title="AI Engineer",company="Example",market="SG")
        probes=[dict(url=url,title="AI Engineer",status="API_LISTED",checked_at=NOW.isoformat(),evidence_source="api"),
                dict(url=url,title="Other Engineer",status="LIVE_FORM",checked_at=NOW.isoformat(),evidence_source="browser")]
        jobs,audit=build([row],NOW,probes)
        self.assertEqual([p["status"] for p in jobs[0]["application_evidence"]],["API_LISTED"])
        self.assertEqual(audit["fresh_browser_evidence"],0)
        self.assertEqual(audit["fresh_api_evidence"],1)

    def test_source_health_and_missing_body_not_mistaken_for_fresh_jd(self):
        url="https://jobs.ashbyhq.com/example/12345678-1234-1234-1234-123456789abc"
        item=dict(key="example|ashby|123",url=url,title="AI Engineer",company="Example",evidence="full_jd")
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            def put(rel,obj):
                path=root/rel; path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text(json.dumps(obj))
            put("feed/ats/markets/SG.json",{"jobs":[item]})
            put("feed/ats/jd/index.json",{"jobs":[dict(item,part="SG-000.json",description_truncated=False,checked_at=NOW.isoformat())]})
            put("feed/ats/health.json",{"boards":{"ashby:example":{"status":"FAILED"}}})
            put("feed/cn-native/health.json",{"checked_at":NOW.isoformat(),"liepin":{"status":"PARTIAL_COVERAGE","jobs":0}})
            put("feed/cn-native/liepin-raw.json",{"generatedAt":"2026-11-27T00:00:00Z","jobs":[dict(url="https://www.liepin.com/job/12345678.shtml",title="Engineer",company="Example")]})
            rows,reads,health,probes=collect(root)
            jobs,audit=build(rows,NOW,probes)
            self.assertEqual(audit["fresh_full_jd"],0)
            self.assertEqual(health["ats"]["ashby:example"]["status"],"FAILED")
            self.assertEqual(next(x for x in rows if x["source"]=="liepin")["discovery_freshness"],"RETAINED_UNVERIFIED")
            self.assertEqual(reads["feed/ats/markets/SG.json"],"FILE_READ")

    def test_invalid_and_conflicting_records_are_diagnosable(self):
        rows=[dict(source="example",title="Engineer",url="not a url"),
              dict(source="example",title="Engineer",url="https://example.com/jobs")]
        jobs,audit=build(rows,NOW)
        self.assertEqual(audit["invalid_details"][0]["reason"],"INVALID_URL")
        self.assertEqual(jobs[0]["identity_quality"],"UNVERIFIED_URL")
        self.assertTrue(jobs[0]["content_fingerprint"])

    def test_jd_shard_relocation_does_not_change_content_fingerprint(self):
        row=dict(source="official-ats",title="AI Engineer",url="https://jobs.ashbyhq.com/example/12345678-1234-1234-1234-123456789abc",
                 company="Example",jd_kind="full_jd",jd_checked_at=NOW.isoformat(),
                 jd_ref={"path":"feed/ats/jd/SG-000.json","sha256":"same"})
        a,_=build([row],NOW)
        b,_=build([dict(row,jd_ref={"path":"feed/ats/jd/SG-001.json","sha256":"same"})],NOW)
        self.assertEqual(a[0]["content_fingerprint"],b[0]["content_fingerprint"])

    def test_published_api_evidence_is_parseable(self):
        path=Path(__file__).resolve().parents[1]/"feed/ats/api-liveness.json"
        if path.exists():
            self.assertIsInstance(json.loads(path.read_text())["jobs"],list)

    def test_cross_company_overlap_is_review_only_not_merge(self):
        body=" ".join("Develop anonymization pipeline component %d for rare identifiers and evaluate privacy leakage under adversarial conditions." % n for n in range(40))
        rows=[dict(source="official-ats",url="https://job-boards.greenhouse.io/"+owner+"/jobs/"+uid,
                   title=title,company=owner,location=location,market="SG",
                   _tag_text=text,_tag_grade="FIRST_PARTY_FULL")
              for owner,uid,title,location,text in (
                  ("agencyone","100","Research Engineer, Privacy","Singapore",body),
                  ("agencytwo","200","Research Engineer, Privacy (Singapore Time)","Singapore",body+" Other information"),
                  ("agencythree","300","Research Engineer, Privacy","Beijing",body),
                  ("agencyfour","400","Senior Research Engineer, Privacy","Singapore",body),
                  ("agencyfive","500","Research Engineer, Privacy","Singapore"," ".join("Manage tax compliance document %d and payroll accounts under different regulatory frameworks." % n for n in range(20))))]
        jobs,audit=build(rows,NOW)
        self.assertEqual(len(jobs),5)
        self.assertEqual(audit["possible_duplicate_pairs"],1)
        self.assertEqual(audit["possible_duplicate_roles"],2)
        self.assertEqual(audit["duplicate_observations"],0)
        by_company={j["company"]:j for j in jobs}
        self.assertEqual(by_company["agencyone"]["duplicate_review"][0]["other_id"],by_company["agencytwo"]["id"])
        self.assertEqual(by_company["agencytwo"]["duplicate_review"][0]["status"],"POSSIBLE_DUPLICATE_REVIEW")
        self.assertEqual(by_company["agencythree"]["duplicate_review"],[])
        self.assertEqual(by_company["agencyfour"]["duplicate_review"],[])
        self.assertEqual(by_company["agencyfive"]["duplicate_review"],[])

if __name__=="__main__":
    unittest.main()
