"""Recover only actual accepted candidates from the existing event journal."""
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from public_quality import collect
from unittest.mock import patch
import freehire_fetch as worker
import firehose_fetch as firehose

START="2026-12-01T00:00:00Z"
MIDDLE="2026-12-01T01:00:00Z"
END="2026-12-01T02:00:00Z"
NOW=datetime(2026,12,1,2,tzinfo=timezone.utc)

def candidate(slug, seq, title="Software Engineer"):
    return dict(identity=slug, public_slug=slug, event_seq=seq, market="SG",
                source_url="https://freehire.me/jobs/"+slug, title=title,
                company="Example", location="Singapore", ai_score=4,
                description_excerpt="Develop LLM and RAG systems")

def event(slug, seq, stamp, rows=None):
    e=dict(identity=slug, public_slug=slug, seq=seq, detected_at=stamp, kind="NEW")
    if rows is not None: e["candidate_rows"]=rows
    return e

class RecoveryTests(unittest.TestCase):
    def fixture(self, root, events, cold=(), delta=()):
        (root/"feed").mkdir()
        for name, stamp, rows in (("coldstart",START,cold),("candidates",END,delta)):
            (root/f"feed/{name}.json").write_text(json.dumps({"generated_at":stamp,"candidates":list(rows)}))
        (root/"feed/events.jsonl").write_text("".join(json.dumps(e)+"\n" for e in events))
        return collect(root,now=NOW)

    def test_event_evidence_recovers_overwritten_candidate(self):
        with TemporaryDirectory() as tmp:
            a=candidate("a",1)
            rows,_,h,_=self.fixture(Path(tmp),[event("a",1,MIDDLE,[a])],delta=[candidate("b",2)])
            by_slug={r["public_slug"]:r for r in rows}
            self.assertEqual(set(by_slug),{"a","b"})
            self.assertEqual(by_slug["a"]["discovery_freshness"],"RETAINED_UNVERIFIED")
            self.assertEqual(by_slug["a"]["description_excerpt"],a["description_excerpt"])
            self.assertEqual(h["freehire"]["event_recovery"]["recovered_rows"],1)

    def test_later_unaccepted_event_does_not_resurrect_old_candidate(self):
        with TemporaryDirectory() as tmp:
            rows,_,_,_=self.fixture(Path(tmp),[event("a",1,MIDDLE,[candidate("a",1)]),event("a",2,END)])
            self.assertFalse(rows)

    def test_latest_delta_supersedes_recovered_and_coldstart(self):
        with TemporaryDirectory() as tmp:
            rows,_,_,_=self.fixture(Path(tmp),[event("a",1,MIDDLE,[candidate("a",1)])],
                cold=[candidate("a",0,"Old")],delta=[candidate("a",2,"New")])
            self.assertEqual([r["title"] for r in rows],["New"])

    def test_recovery_supersedes_old_coldstart_same_identity(self):
        with TemporaryDirectory() as tmp:
            rows,_,_,_=self.fixture(Path(tmp),[event("a",1,MIDDLE,[candidate("a",1,"New")])],
                cold=[candidate("a",0,"Old")])
            self.assertEqual([r["title"] for r in rows],["New"])

    def test_legacy_event_without_candidate_evidence_not_inferred(self):
        with TemporaryDirectory() as tmp:
            e=dict(event("a",1,MIDDLE),title="LLM Engineer")
            rows,_,h,_=self.fixture(Path(tmp),[e])
            self.assertFalse(rows)
            self.assertEqual(h["freehire"]["event_recovery"]["events_without_evidence"],1)

    def test_two_real_ingestion_calls_preserve_first_candidate(self):
        with TemporaryDirectory() as tmp, patch.multiple(
                worker, fetch_market=worker.fetch_market, run=worker.run,
                DEFAULT_CATEGORIES=worker.DEFAULT_CATEGORIES,
                MARKET_CATEGORY_SHARDS=worker.MARKET_CATEGORY_SHARDS,
                MARKET_TITLE_QUERIES=worker.MARKET_TITLE_QUERIES,
                BOOTSTRAP_EMIT_DAYS=worker.BOOTSTRAP_EMIT_DAYS):
            root=Path(tmp)
            firehose.configure_worker()
            def run(slug, hour):
                job={"public_slug":slug,"title":"Software Engineer",
                     "company_name":"Example","location":"Singapore",
                     "source_url":"https://freehire.me/jobs/"+slug,
                     "description":"Develop LLM agents, RAG retrieval and model evaluation using PyTorch.",
                     "created_at":START}
                def fetch(params):
                    rows=[job] if params["countries"]=="SG" else []
                    return {"data":rows,"meta":{"total":len(rows)}}
                worker.run("delta",root,fetch,now=datetime(2026,12,1,hour,tzinfo=timezone.utc))
            run("a",1)
            run("b",2)
            rows,_,h,_=collect(root,now=NOW)
            self.assertEqual({r["public_slug"] for r in rows},{"a","b"})
            self.assertEqual(h["freehire"]["event_recovery"]["recovered_rows"],1)

    def test_journal_annotation_keeps_multi_market_rows_and_other_events(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"feed").mkdir()
            a=candidate("a",1)
            b=dict(a,market="MY")
            events=[event("a",1,MIDDLE),event("b",2,END)]
            firehose._record_candidate_evidence(root,events,{"candidates":[a,b]})
            saved=[json.loads(line) for line in (root/"feed/events.jsonl").read_text().splitlines()]
            self.assertEqual(saved[0]["candidate_rows"],[a,b])
            self.assertNotIn("candidate_rows",saved[1])

if __name__=="__main__":
    unittest.main()
