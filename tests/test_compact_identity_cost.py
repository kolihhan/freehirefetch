"""Compare pinned published compact and detailed evidence. No network or mutation."""
import json
import re
import unittest
from collections import defaultdict
from pathlib import Path
from public_quality import role_identity, norm

def hint(source, external):
    if source=="linkedin" and re.fullmatch(r"[0-9]{8,15}",external):
        return role_identity({"url":"https://www.linkedin.com/jobs/view/"+external})
    if source=="workday":
        m=re.fullmatch(r"([a-z0-9-]+\.wd[0-9]+\.myworkdayjobs\.com)/([A-Za-z0-9_-]+):(/job/[^?#]+)",external)
        if m:
            return role_identity({"url":"https://"+m[1]+"/"+m[2]+m[3]})
    return None

def pairs(records):
    exact=defaultdict(list)
    for r in records:
        k=role_identity(r)
        if k and k[0]=="exact": exact[k].append(r)
    matches=set()
    conflicts=set()
    for r in records:
        for source,external in r["provider_identities"]:
            k=hint(source,external)
            for other in exact.get(k,[]):
                if r["id"]==other["id"]: continue
                pair=tuple(sorted([r["id"],other["id"]]))
                if (norm(r["company"]),norm(r["title"]))==(norm(other["company"]),norm(other["title"])):
                    matches.add(pair)
                else:
                    conflicts.add(pair)
    return matches,conflicts

class CompactIdentityCost(unittest.TestCase):
    def test_compare_published_evidence(self):
        base=Path(__file__).resolve().parents[1]/"feed/clean"
        index=json.loads((base/"index.json").read_text())
        compact={}
        for market in index["review_index"]["markets"].values():
            for page in market["pages"]:
                p=json.loads((base/Path(page["path"]).name).read_text())
                for row in p["rows"]:
                    r=dict(zip(p["columns"],row))
                    compact[r["id"]]=r
        detail=[]
        bytes_all=0
        provider_shards=set()
        provider_bytes=0
        for part in index["parts"]:
            path=base/Path(part["path"]).name
            raw=path.read_bytes()
            bytes_all+=len(raw)
            jobs=json.loads(raw)["jobs"]
            has_provider=False
            for job in jobs:
                ids=sorted({(o["provider_source"],o["external_id"]) for o in job["observations"]
                    if o.get("source")=="freehire" and o.get("provider_source") and o.get("external_id")})
                detail.append(dict(id=job["id"],url=job["url"],company=job["company"],title=job["title"],provider_identities=ids))
                has_provider|=bool(ids)
            if has_provider:
                provider_shards.add(path.name)
                provider_bytes+=len(raw)
        self.assertEqual(set(compact),{r["id"] for r in detail})
        old_match,old_conflict=pairs(detail)
        new_match,new_conflict=pairs(list(compact.values()))
        self.assertEqual(old_match,new_match)
        self.assertEqual(old_conflict,new_conflict)
        required_shards={r["detail_path"] for r in compact.values() if r["provider_identities"]}
        self.assertEqual({Path(p).name for p in required_shards},provider_shards)
        print("COMPACT_DEDUPE_COST",json.dumps(dict(roles=len(compact),
            compatible_match_pairs=len(new_match),conflict_pairs=len(new_conflict),
            full_detail_shards=len(index["parts"]),provider_detail_shards=len(provider_shards),
            provider_detail_bytes=provider_bytes,all_detail_bytes=bytes_all,
            extra_detail_shards_for_same_compact_identity_test=0,
            matched_pairs_equal=True,conflicts_equal=True)))
