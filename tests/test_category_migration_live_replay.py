"""One bounded live delta and cached replay against temporary production state."""
import json
import shutil
import unittest
from collections import defaultdict, Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import firehose_fetch as firehose
import freehire_fetch as worker

class CategoryMigrationLiveReplay(unittest.TestCase):
    def test_current_worker_migration(self):
        repo=Path(__file__).resolve().parents[1]
        paths=("health.json","state/seen.json","feed/events.jsonl","feed/candidates.json","feed/coldstart.json")
        old_seen, old_events, old_health=worker.load_public_state(repo)
        prior={}
        for event in old_events:
            if event.get("identity") and "category" in event:
                prior[event["identity"]]=event
        cache={}
        def fetch(params):
            key=json.dumps(params,sort_keys=True)
            if key not in cache:
                cache[key]=worker.http_fetch(params,timeout=20,retries=0)
            return cache[key]
        firehose.configure_worker()
        now=datetime.now(timezone.utc)
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            for rel in paths:
                dest=root/rel
                dest.parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(repo/rel,dest)
            first=worker.run("delta",root,fetch_json=fetch,now=now)
            seen,events,health=worker.load_public_state(root)
            self.assertEqual(first["mode"],"delta")
            self.assertTrue(all(w["status"]=="REPORTED_WINDOW_COMPLETE" for w in first["scan_windows"]))
            observed={worker.job_identity(j):j for jobs in firehose._CAPTURED_JOBS.values() for j in jobs}
            historical=Counter()
            for key,j in observed.items():
                old=old_seen.get(key)
                event=prior.get(key)
                category=str(j.get("category") or "").strip().lower()
                self.assertEqual(seen[key]["category"],category)
                if old and "category" not in old: historical["legacy_baselines_seeded"]+=1
                if not (old and event and event.get("fingerprint")==old.get("fingerprint")==worker.content_fingerprint(j)):
                    continue
                historical["same_fingerprint_with_retained_event_category"]+=1
                previous=str(event.get("category") or "").strip().lower()
                if previous!=category:
                    historical["historical_category_difference"]+=1
                    before=firehose.ai_relevance(dict(j,category=previous))[0]
                    after=firehose.ai_relevance(j)[0]
                    if before<firehose.AI_CANDIDATE_MIN_SCORE<=after:
                        historical["historical_threshold_crossings"]+=1
            new_events=[e for e in events if e["seq"]>old_health["last_seq"]]
            self.assertTrue(all(isinstance(e.get("candidate_rows"),list) for e in new_events))
            snap=json.loads((root/"feed/candidates.json").read_text())
            self.assertEqual(snap["generated_at"],first["last_success"])
            count_before=len(cache)
            second=worker.run("delta",root,fetch_json=fetch,now=now+timedelta(seconds=1))
            self.assertEqual(len(cache),count_before)
            seen2,events2,_=worker.load_public_state(root)
            variants=defaultdict(set)
            for jobs in firehose._CAPTURED_JOBS.values():
                for j in jobs:
                    variants[worker.job_identity(j)].add((worker.content_fingerprint(j),str(j.get("category") or "").strip().lower()))
            replay=[e for e in events2 if e["seq"]>first["last_seq"]]
            unexplained=[e for e in replay if len(variants[e["identity"]])<=1]
            self.assertEqual(unexplained,[])
            self.assertTrue(all(seen2[k]["category"]==v["category"] for k,v in seen.items() if "category" in v))
            print("CATEGORY_LIVE_MIGRATION",json.dumps(dict(requests=count_before,windows=len(first["scan_windows"]),
                observed_distinct=len(observed),new=first["new"],changed=first["changed"],
                candidates=snap["count"],unassigned=snap["unassigned_count"],
                historical=dict(historical),cached_replay_new=second["new"],cached_replay_changed=second["changed"],
                cross_market_conflicting_identities=sum(len(v)>1 for v in variants.values()),
                unexplained_replay_events=len(unexplained))))
