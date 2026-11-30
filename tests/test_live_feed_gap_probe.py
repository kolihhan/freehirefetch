"""Read-only live delta vs published projection; do not merge."""
import json
import unittest
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import firehose_fetch as firehose
import freehire_fetch as worker
from candidate_snapshot import build_candidate_snapshot
from public_quality import build

CORE={"MODEL_RESEARCH_OR_EVALUATION","AI_SYSTEM_DEVELOPMENT"}

class LiveFeedGapProbe(unittest.TestCase):
    def test_live_gap(self):
        root=Path(__file__).resolve().parents[1]
        index=json.loads((root/"feed/clean/index.json").read_text())
        previous={}
        for path in (root/"feed/clean").glob("review-*.json"):
            page=json.loads(path.read_text())
            for row in page["rows"]:
                data=dict(zip(page["columns"],row))
                previous[data["id"]]=data
        self.assertEqual(len(previous),index["unique_roles"])
        firehose.configure_worker()
        now=datetime.now(timezone.utc)
        all_new=set()
        for market in ("SG","CN","MY"):
            stats=[]
            raw=worker.fetch_market(lambda params:worker.http_fetch(params,timeout=20,retries=0),
                market,"delta",max_rows=1000,coverage=stats)
            snapshot=build_candidate_snapshot({market:[j for j in raw if not worker.machine_flags(j)[0]]},
                now.isoformat(),"delta")
            candidates=snapshot["candidates"]+snapshot["unassigned_candidates"]
            observations=[dict(j,source="freehire",excerpt=j.get("description_excerpt")) for j in candidates]
            jobs,_=build(observations,now)
            missing=[j for j in jobs if j["id"] not in previous]
            matched=[j for j in jobs if j["id"] in previous]
            all_new.update(j["id"] for j in missing)
            changed=Counter()
            for j in matched:
                old=previous[j["id"]]
                tags=j["role_tags"]
                if old["ai_depth"]!=tags["ai_depth"]: changed["ai_depth"]+=1
                if old["experience_min_mentions"]!=tags["experience_min_mentions"]: changed["experience_min_mentions"]+=1
            print("LIVE_FEED_GAP",json.dumps(dict(market=market,requests=sum(w["pages"] for w in stats),
                windows=dict(Counter(w["status"] for w in stats)),raw=len(raw),
                candidates=len(candidates),canonical=len(jobs),already_published=len(matched),
                missing_from_published=len(missing),
                missing_core_ai=sum(j["role_tags"]["ai_depth"] in CORE for j in missing),
                missing_exact_role=sum(j["identity_quality"]=="EXACT_ROLE" for j in missing),
                provider_compact_tags=sum(bool(j.get("provider_role_tags")) for j in candidates),
                matched_tag_differences=dict(changed)),ensure_ascii=False))
        print("LIVE_FEED_TOTAL",json.dumps(dict(published=len(previous),
            published_generation=index["generated_at"],global_missing_distinct_ids=len(all_new))))
