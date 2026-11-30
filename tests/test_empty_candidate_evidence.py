import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import firehose_fetch as f
import freehire_fetch as worker
from public_quality import recover_freehire_events

START="2026-11-30T15:00:00Z"
MIDDLE="2026-11-30T16:00:00Z"
END="2026-11-30T17:00:00Z"

def event(slug, seq, stamp=MIDDLE):
    return {"seq":seq,"kind":"NEW","identity":slug,"public_slug":slug,"detected_at":stamp}

class EmptyEvidenceTests(unittest.TestCase):
    def test_write_empty_batch_and_keep_legacy_unknown(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            events=[event("legacy",1),event("processed",2)]
            f._record_candidate_evidence(root,events,{},emitted_range=(2,2))
            self.assertNotIn("candidate_rows",events[0])
            self.assertEqual(events[1]["candidate_rows"],[])
            saved=[json.loads(x) for x in (root/"feed/events.jsonl").read_text().splitlines()]
            self.assertEqual(saved,events)
            rows,audit=recover_freehire_events(root,datetime.fromisoformat(START),datetime.fromisoformat(END))
            self.assertEqual(rows,[])
            self.assertEqual(audit["events_without_evidence"],1)
            self.assertEqual(audit["events_with_empty_evidence"],1)

    def test_empty_new_event_supersedes_old_positive(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            a=event("a",1)
            a["candidate_rows"]=[{"event_seq":1,"public_slug":"a","title":"AI Engineer","url":"https://freehire.me/jobs/a"}]
            b=event("a",2,"2026-11-30T16:30:00Z")
            f._record_candidate_evidence(root,[a,b],{},emitted_range=(2,2))
            rows,audit=recover_freehire_events(root,datetime.fromisoformat(START),datetime.fromisoformat(END))
            self.assertEqual(rows,[])
            self.assertEqual(audit["events_with_empty_evidence"],1)
            self.assertEqual(audit["events_without_evidence"],0)

    def test_real_worker_records_nonselected_event(self):
        with TemporaryDirectory() as tmp, patch.multiple(
                worker,fetch_market=worker.fetch_market,run=worker.run,
                DEFAULT_CATEGORIES=worker.DEFAULT_CATEGORIES,
                MARKET_CATEGORY_SHARDS=worker.MARKET_CATEGORY_SHARDS,
                MARKET_TITLE_QUERIES=worker.MARKET_TITLE_QUERIES,
                BOOTSTRAP_EMIT_DAYS=worker.BOOTSTRAP_EMIT_DAYS):
            root=Path(tmp)
            f.configure_worker()
            j={"public_slug":"plain","title":"Office Administrator","company_name":"Example",
               "location":"Singapore","description":"Office administration and reception.",
               "created_at":START}
            def fetch(params):
                jobs=[j] if params["countries"]=="SG" else []
                return {"data":jobs,"meta":{"total":len(jobs)}}
            worker.run("delta",root,fetch,now=datetime.fromisoformat(MIDDLE))
            _,events,_=worker.load_public_state(root)
            self.assertEqual(len(events),1)
            self.assertEqual(events[0]["candidate_rows"],[])

if __name__=="__main__":
    unittest.main()
