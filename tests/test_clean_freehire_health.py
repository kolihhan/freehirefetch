"""FreeHire ingestion evidence must survive the clean projection."""
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from public_quality import collect, build

NOW = datetime(2026,12,1,2,tzinfo=timezone.utc)
STAMP = "2026-12-01T01:00:00Z"


class CleanFreeHireHealthTests(unittest.TestCase):
    def check(self, health, generated=STAMP, now=NOW):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"feed").mkdir()
            (root/"feed/candidates.json").write_text(json.dumps({
                "generated_at": generated,
                "candidates": [{"public_slug":"ai", "title":"AI Engineer",
                  "company":"Example","market":"SG","location":"Singapore",
                  "source_url":"https://freehire.me/jobs/ai"}]}))
            if health is not None:
                (root/"health.json").write_text(json.dumps(health))
            rows, reads, run_health, probes = collect(root, now=now)
            jobs, _ = build(rows, now, probes)
            return run_health["freehire"], jobs[0]["observations"][0], reads

    def health(self, status="REPORTED_WINDOWS_COMPLETE"):
        return {"last_success":STAMP,"mode":"delta","coverage_status":status,
                "markets":{"SG":{"fetched":1}},
                "scan_windows":[{"country":"SG","status":"REPORTED_WINDOW_COMPLETE" if status=="REPORTED_WINDOWS_COMPLETE" else "CAPPED"}]}

    def test_matching_recent_health_is_exposed(self):
        h, obs, reads = self.check(self.health())
        self.assertEqual(reads["health.json"], "FILE_READ")
        self.assertEqual(h["coverage_status"], "REPORTED_WINDOWS_COMPLETE")
        self.assertEqual(h["snapshot_alignment"], "MATCHED")
        self.assertEqual(h["ingestion_recency"], "RECENT")
        self.assertEqual(len(h["scan_windows"]),1)
        self.assertEqual(obs["source_run_status"], "REPORTED_WINDOWS_COMPLETE")
        self.assertEqual(obs["discovery_freshness"], "OBSERVED_THIS_RUN")

    def test_recent_partial_window_is_not_complete(self):
        h, obs, _ = self.check(self.health("PARTIAL_OR_UNSTABLE"))
        self.assertEqual(h["coverage_status"],"PARTIAL_OR_UNSTABLE")
        self.assertEqual(obs["source_run_status"],"PARTIAL_OR_UNSTABLE")
        self.assertEqual(obs["discovery_freshness"],"OBSERVED_THIS_RUN")

    def test_stale_snapshot_is_retained_not_new(self):
        h, obs, _ = self.check(self.health(),now=datetime(2026,12,1,5,tzinfo=timezone.utc))
        self.assertEqual(h["ingestion_recency"],"STALE")
        self.assertEqual(obs["discovery_freshness"],"RETAINED_UNVERIFIED")

    def test_mismatched_snapshot_not_given_current_health(self):
        h, obs, _ = self.check(self.health(),generated="2026-12-01T00:00:00Z")
        self.assertEqual(h["snapshot_alignment"],"MISMATCH")
        self.assertEqual(obs["source_run_status"],"UNKNOWN")
        self.assertEqual(obs["discovery_freshness"],"RETAINED_UNVERIFIED")

    def test_legacy_or_absent_health_does_not_claim_coverage(self):
        for health in (None, {"last_success":STAMP,"mode":"delta"}):
            with self.subTest(health=health):
                h, obs, _ = self.check(health)
                self.assertEqual(h["coverage_status"],"UNKNOWN")
                self.assertEqual(obs["source_run_status"],"UNKNOWN")

    def test_future_timestamp_is_not_recent(self):
        h, obs, _ = self.check(self.health(),now=datetime(2026,12,1,0,tzinfo=timezone.utc))
        self.assertEqual(h["ingestion_recency"],"UNKNOWN")
        self.assertEqual(obs["discovery_freshness"],"UNKNOWN")

if __name__ == "__main__":
    unittest.main()
