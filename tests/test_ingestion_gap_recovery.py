"""A delayed scheduled run must not silently use only the normal delta window."""
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import freehire_fetch as worker
import firehose_fetch as firehose

NOW = datetime(2026,12,1,0,tzinfo=timezone.utc)

class GapRecoveryTests(unittest.TestCase):
    def run_gap(self, hours, requested="delta"):
        with TemporaryDirectory() as tmp, patch.multiple(
                worker, fetch_market=worker.fetch_market, run=worker.run,
                DEFAULT_CATEGORIES=worker.DEFAULT_CATEGORIES,
                MARKET_CATEGORY_SHARDS=worker.MARKET_CATEGORY_SHARDS,
                MARKET_TITLE_QUERIES=worker.MARKET_TITLE_QUERIES,
                BOOTSTRAP_EMIT_DAYS=worker.BOOTSTRAP_EMIT_DAYS):
            root=Path(tmp)
            if hours is not None:
                (root/"health.json").write_text(json.dumps({
                    "last_success":(NOW-timedelta(hours=hours)).isoformat()}))
            firehose.configure_worker()
            calls=[]
            job={"public_slug":"gap-ai","title":"AI Engineer","company_name":"Example",
                 "location":"Singapore","description":"Build LLM agents and RAG.",
                 "created_at":(NOW-timedelta(days=4)).isoformat()}
            def fetch(params):
                calls.append(params)
                rows=[job] if params["countries"]=="SG" and "open_within_days" not in params else []
                return {"data":rows,"meta":{"total":len(rows)}}
            health=worker.run(requested,root,fetch,now=NOW)
            snap=json.loads((root/"feed/candidates.json").read_text())
            cold=(root/"feed/coldstart.json").exists()
            return health,snap,cold,calls

    def test_long_gap_promotes_to_full_and_refreshes_coldstart(self):
        health,snap,cold,calls=self.run_gap(183)
        self.assertEqual(health["mode"],"full")
        self.assertEqual(health["requested_mode"],"delta")
        self.assertEqual(health["mode_reason"],"DELTA_GAP_CATCHUP")
        self.assertEqual(health["previous_success_gap_hours"],183)
        self.assertTrue(cold)
        self.assertEqual(snap["mode"],"full")
        self.assertEqual(snap["count"],1)
        self.assertTrue(all("open_within_days" not in p for p in calls))

    def test_normal_delta_remains_unchanged(self):
        health,snap,cold,calls=self.run_gap(12)
        self.assertEqual(health["mode"],"delta")
        self.assertEqual(health["mode_reason"],"REQUESTED")
        self.assertFalse(cold)
        self.assertTrue(all(p["open_within_days"]==2 for p in calls))

    def test_threshold_and_explicit_modes(self):
        self.assertEqual(self.run_gap(35)[0]["mode"],"delta")
        self.assertEqual(self.run_gap(36)[0]["mode"],"full")
        self.assertEqual(self.run_gap(1,"full")[0]["mode_reason"],"REQUESTED")

    def test_unknown_or_future_timestamp_not_promoted(self):
        for hours in (None,-1):
            health,_,_,_=self.run_gap(hours)
            self.assertEqual(health["mode"],"delta")
            self.assertIsNone(health["previous_success_gap_hours"])

if __name__=="__main__":
    unittest.main()
