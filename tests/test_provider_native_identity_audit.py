"""Bounded offline identity evidence audit on existing public snapshots."""
import json
import re
import unittest
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
import public_quality as pq

def native_hint(row):
    source=row.get("source")
    external=str(row.get("external_id") or "")
    if source=="linkedin" and re.fullmatch(r"[0-9]{8,15}",external):
        return pq.role_identity({"url":"https://www.linkedin.com/jobs/view/"+external})
    if source=="workday":
        m=re.fullmatch(r"([a-z0-9-]+\.wd[0-9]+\.myworkdayjobs\.com)/([A-Za-z0-9_-]+):(/job/[^?#]+)",external)
        if m:
            return pq.role_identity({"url":"https://"+m[1]+"/"+m[2]+m[3]})
    return None

class NativeIdentityAudit(unittest.TestCase):
    def test_audit_provider_native_hints(self):
        root=Path(__file__).resolve().parents[1]
        rows,_,_,_=pq.collect(root,datetime.now(timezone.utc))
        by_native=defaultdict(list)
        for r in rows:
            key=pq.role_identity(r)
            if key and key[0]=="exact": by_native[key].append(r)
        provider={}
        for path in ("feed/coldstart.json","feed/candidates.json"):
            d=json.loads((root/path).read_text())
            for r in d["candidates"]+d["unassigned_candidates"]:
                slug=r.get("public_slug")
                if slug: provider[slug]=r
        buckets=defaultdict(list)
        summary=defaultdict(Counter)
        for slug,r in provider.items():
            source=r.get("source") or "unknown"
            c=summary[source]
            c["rows"]+=1
            c["external_id_present"]+=bool(r.get("external_id"))
            key=native_hint(r)
            if not key or key[0]!="exact": continue
            c["recognized_native_hint"]+=1
            buckets[key].append(r)
            match=by_native.get(key,[])
            if match:
                c["native_id_present_in_other_public_observation"]+=1
                if any(pq.norm(x.get("title"))==pq.norm(r.get("title")) and pq.norm(x.get("company"))==pq.norm(r.get("company")) for x in match):
                    c["exact_title_company_agreement"]+=1
                else: c["title_or_company_disagreement"]+=1
        collisions=Counter()
        for key,rs in buckets.items():
            if len(rs)>1:
                collisions["same_native_hint_multiple_slugs"]+=1
                if len({(pq.norm(r.get("title")),pq.norm(r.get("company"))) for r in rs})>1:
                    collisions["title_or_company_conflict"]+=1
        print("NATIVE_HINT_AUDIT",json.dumps(dict(provider_slugs=len(provider),native_observation_keys=len(by_native),
            sources={s:dict(c) for s,c in summary.items()},collision_counts=dict(collisions)),ensure_ascii=False))
        self.assertGreater(len(provider),0)
