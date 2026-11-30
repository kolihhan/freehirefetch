"""One-off live comparison; remove before merge."""
import json
import unittest
from datetime import datetime, timezone
from collections import Counter
from freehire_fetch import http_fetch, build_params
from candidate_snapshot import build_candidate_snapshot
from public_quality import build

class ProviderEvidenceLiveProbe(unittest.TestCase):
    def test_same_response_comparison(self):
        queries={"SG": 'title:"AI engineer" OR title:"research engineer"',
                 "CN": 'title:大模型 OR title:智能体 OR title:自然语言处理'}
        now=datetime.now(timezone.utc)
        for market, query in queries.items():
            raw=http_fetch(build_params(market,"full",0,100,query=query),timeout=20,retries=0)
            source=raw["data"]
            snap=build_candidate_snapshot({market:source},now.isoformat(),"full")
            candidates=snap["candidates"]+snap["unassigned_candidates"]
            before=[]; after=[]
            for row in candidates:
                new=dict(row,source="freehire",excerpt=row["description_excerpt"])
                old=dict(new)
                old.pop("provider_role_tags",None)
                before.append(old); after.append(new)
            old_jobs,_=build(before,now)
            new_jobs,_=build(after,now)
            old_map={j["id"]:j for j in old_jobs}
            self.assertEqual(set(old_map),{j["id"] for j in new_jobs})
            self.assertTrue(all(not j["fresh_full_jd"] for j in new_jobs))
            transitions=Counter()
            exp_changes=0
            for new in new_jobs:
                old=old_map[new["id"]]["role_tags"]
                tags=new["role_tags"]
                if old["ai_depth"]!=tags["ai_depth"]:
                    transitions[old["ai_depth"]+" -> "+tags["ai_depth"]]+=1
                if old["experience_min_mentions"]!=tags["experience_min_mentions"]:
                    exp_changes+=1
            old_bytes=len(json.dumps(before,ensure_ascii=False,separators=(",",":")).encode())
            new_bytes=len(json.dumps(after,ensure_ascii=False,separators=(",",":")).encode())
            print("LIVE_PROVIDER_EVIDENCE",json.dumps(dict(market=market,raw=len(source),
                candidates=len(candidates),unique=len(new_jobs),long_description=sum(bool(r.get("provider_role_tags")) for r in candidates),
                transitions=dict(transitions),experience_changes=exp_changes,
                baseline_bytes=old_bytes,new_bytes=new_bytes)))
            self.assertGreater(len(source),0)
            self.assertGreater(len(new_jobs),0)
