"""Regression: oversized journal must publish without losing retained events."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import feed_pages
import freehire_fetch as worker
from public_quality import recover_freehire_events, timestamp


class OversizedEventJournalTests(unittest.TestCase):
    def test_large_log_roundtrip_and_clean_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "feed").mkdir()
            log = root / "feed/events.jsonl"
            stamp = "2026-12-01T01:00:00Z"
            candidate = dict(identity="a", public_slug="a", event_seq=41,
                             market="SG", title="AI Engineer", company="Example",
                             source_url="https://freehire.me/jobs/a")
            events = [dict(seq=41, identity="a", public_slug="a", kind="NEW",
                           detected_at=stamp, candidate_rows=[candidate]),
                      dict(seq=42, identity="b", kind="NEW", detected_at=stamp,
                           candidate_rows=[])]
            log.write_text("".join(json.dumps(e)+"\n" for e in events))
            (root / "health.json").write_text(json.dumps(
                dict(first_seq=41, last_seq=42, retained_events=2)))
            index = feed_pages.build_pages(root, page_size=1, max_monolith_bytes=1)
            self.assertFalse(log.exists())
            self.assertEqual(index["last_seq"], 42)
            self.assertEqual(worker.load_public_state(root)[1], events)
            recovered, audit = recover_freehire_events(root, timestamp("2026-12-01T00:00:00Z"),
                                                        timestamp("2026-12-01T02:00:00Z"))
            self.assertEqual(recovered, [(candidate, stamp)])
            self.assertEqual(audit["events_with_empty_evidence"], 1)
            # Rebuilding an already sharded journal must not erase it.
            self.assertEqual(feed_pages.build_pages(root, page_size=1, max_monolith_bytes=1), index)
            (root / index["pages"][0]["path"]).unlink()
            with self.assertRaises((OSError, ValueError)):
                worker.load_public_state(root)

    def test_small_legacy_log_remains_available(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "feed").mkdir()
            log = root / "feed/events.jsonl"
            log.write_text('{"seq":1}\n')
            feed_pages.build_pages(root, max_monolith_bytes=1000)
            self.assertTrue(log.exists())
            self.assertEqual(worker.load_public_state(root)[1], [{"seq": 1}])

    def test_real_committed_journal_lossless_sharding(self):
        source = Path(__file__).resolve().parents[1]
        log = source / "feed/events.jsonl"
        if not log.exists():
            self.skipTest("real legacy journal not present")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "feed").mkdir()
            shutil.copyfile(log, root / "feed/events.jsonl")
            shutil.copyfile(source / "health.json", root / "health.json")
            before = list(feed_pages.iter_events(root))
            index = feed_pages.build_pages(root, max_monolith_bytes=1)
            self.assertFalse((root / "feed/events.jsonl").exists())
            self.assertEqual(list(feed_pages.iter_events(root)), before)
            self.assertEqual(sum(p["count"] for p in index["pages"]), len(before))
            self.assertEqual(index["last_seq"], before[-1]["seq"])
            print(f"REAL_JOURNAL_REPLAY events={len(before)} pages={len(index['pages'])}")
