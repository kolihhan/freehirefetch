"""One-off full corpus compatibility and size audit; remove after verification."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from public_quality import write_review_index

class CompactProviderIndexAudit(unittest.TestCase):
    def test_published_inventory_compatibility(self):
        base=Path(__file__).resolve().parents[1]/"feed/clean"
        index=json.loads((base/"index.json").read_text())
        jobs=[]
        for part in index["parts"]:
            jobs.extend(json.loads((base/Path(part["path"]).name).read_text())["jobs"])
        self.assertEqual(len(jobs),index["unique_roles"])
        coverage={}
        before=after=pages=0
        seen={}
        with TemporaryDirectory() as tmp:
            new=Path(tmp)
            meta=write_review_index(jobs,new,index["snapshot_id"])
            for market,old_market in index["review_index"]["markets"].items():
                self.assertEqual(meta["markets"][market]["count"],old_market["count"])
                counts={"rows":0,"with_provider_identity":0}
                for part in old_market["pages"]:
                    name=Path(part["path"]).name
                    old_bytes=(base/name).read_bytes()
                    new_bytes=(new/name).read_bytes()
                    old=json.loads(old_bytes)
                    current=json.loads(new_bytes)
                    self.assertEqual(current["columns"][:-1],old["columns"])
                    self.assertEqual(current["columns"][-1],"provider_identities")
                    self.assertEqual([r[:-1] for r in current["rows"]],old["rows"])
                    for row in current["rows"]:
                        seen[row[0]]=row[-1]
                        counts["rows"]+=1
                        counts["with_provider_identity"]+=bool(row[-1])
                    pages+=1
                    before+=len(old_bytes)
                    after+=len(new_bytes)
                coverage[market]=counts
        self.assertEqual(set(seen),{j["id"] for j in jobs})
        for job in jobs:
            expected={ (o["provider_source"],o["external_id"]) for o in job["observations"]
                       if o.get("source")=="freehire" and isinstance(o.get("provider_source"),str)
                       and o["provider_source"].strip() and isinstance(o.get("external_id"),str)
                       and o["external_id"].strip() }
            self.assertEqual({tuple(x) for x in seen[job["id"]]},expected)
        print("COMPACT_PROVIDER_AUDIT",json.dumps(dict(roles=len(jobs),pages=pages,
            distinct_roles_with_provider_id=sum(bool(v) for v in seen.values()),
            freehire_observations=sum(o.get("source")=="freehire" for j in jobs for o in j["observations"]),
            attributed_observations=sum(bool(o.get("provider_source") and o.get("external_id")) for j in jobs for o in j["observations"] if o.get("source")=="freehire"),
            before_bytes=before,after_bytes=after,extra_pct=round((after-before)/before*100,2),
            changed_old_columns_or_values=0,markets=coverage),ensure_ascii=False))
