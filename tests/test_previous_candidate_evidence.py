import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import firehose_fetch as firehose
import freehire_fetch as worker
from public_quality import collect

STAMP = "2026-11-30T15:40:35.799114Z"

def row(slug="a", seq=1, market="SG"):
    return {"identity":slug,"public_slug":slug,"event_seq":seq,"event_kind":"NEW",
            "title":"LLM Engineer","market":market,"url":"https://freehire.me/jobs/"+slug}

def event(slug="a", seq=1):
    return {"identity":slug,"public_slug":slug,"seq":seq,"kind":"NEW","detected_at":STAMP}

class PreviousEvidenceTests(unittest.TestCase):
    def test_migrate_matching_multi_market_and_unassigned(self):
        a,b,c=row(),row(market="MY"),row("b",2,"UNVERIFIED")
        events=[event(),event("b",2)]
        snapshot={"generated_at":STAMP,"candidates":[a,b],"unassigned_candidates":[c]}
        self.assertEqual(firehose._restore_previous_evidence(events,snapshot,STAMP),3)
        self.assertEqual(events[0]["candidate_rows"],[a,b])
        self.assertEqual(events[1]["candidate_rows"],[c])
        self.assertEqual(firehose._restore_previous_evidence(events,snapshot,STAMP),0)

    def test_ignore_mismatched_snapshot_and_event_identity(self):
        events=[event(),event("b",2),event("c",3),event("d",4)]
        events[2]["kind"]="CHANGED"
        events[3]["detected_at"]="2026-11-29T00:00:00Z"
        rows=[row("wrong"),row("b",2),row("c",3),row("d",4)]
        snapshot={"generated_at":STAMP,"candidates":rows}
        self.assertEqual(firehose._restore_previous_evidence(events,snapshot,"wrong"),0)
        self.assertEqual(firehose._restore_previous_evidence(events,snapshot,STAMP),1)
        self.assertEqual([e.get("candidate_rows") for e in events],[None,[rows[1]],None,None])

    def test_does_not_override_existing_evidence(self):
        e=event()
        e["candidate_rows"]=[]
        self.assertEqual(firehose._restore_previous_evidence([e],{"generated_at":STAMP,"candidates":[row()]},STAMP),0)
        self.assertEqual(e["candidate_rows"],[])

    def test_legacy_snapshot_retained_even_with_no_new_candidate(self):
        with TemporaryDirectory() as tmp, patch.multiple(
                worker, fetch_market=worker.fetch_market, run=worker.run,
                DEFAULT_CATEGORIES=worker.DEFAULT_CATEGORIES,
                MARKET_CATEGORY_SHARDS=worker.MARKET_CATEGORY_SHARDS,
                MARKET_TITLE_QUERIES=worker.MARKET_TITLE_QUERIES,
                BOOTSTRAP_EMIT_DAYS=worker.BOOTSTRAP_EMIT_DAYS):
            root=Path(tmp)
            firehose.configure_worker()
            def fetch(params):
                j={"public_slug":"a","title":"LLM Engineer","company_name":"Example",
                   "location":"Singapore","description":"Develop LLM agents with RAG and PyTorch.",
                   "created_at":"2026-11-30T00:00:00Z"}
                jobs=[j] if params["countries"]=="SG" else []
                return {"data":jobs,"meta":{"total":len(jobs)}}
            worker.run("delta",root,fetch,now=datetime.fromisoformat(STAMP.replace("Z","+00:00")))
            # Simulate legacy output: candidate snapshot exists, evidence absent.
            ep=root/"feed/events.jsonl"
            events=[json.loads(x) for x in ep.read_text().splitlines()]
            for e in events: e.pop("candidate_rows",None)
            ep.write_text(worker._events_jsonl(events))
            now=datetime(2026,11,30,18,tzinfo=timezone.utc)
            worker.run("delta",root,lambda p: {"data":[],"meta":{"total":0}},now=now)
            rows,_,h,_=collect(root,now=now)
            self.assertEqual({r["public_slug"] for r in rows},{"a"})
            self.assertEqual(rows[0]["discovery_freshness"],"RETAINED_UNVERIFIED")
            self.assertEqual(h["freehire"]["event_recovery"]["recovered_rows"],1)

if __name__=="__main__":
    unittest.main()
