"""One-off pinned before/after audit for public consumer handoff. Do not merge."""
import hashlib
import json
import subprocess
import unittest
from collections import Counter
from pathlib import Path

OLD="2d24e0fa2ecbf719b7fadbab2b03aea828990283"
ROOT=Path(__file__).resolve().parents[1]
CORE={"AI_SYSTEM_DEVELOPMENT","MODEL_RESEARCH_OR_EVALUATION"}

def inventory(read):
    index=json.loads(read("feed/clean/index.json"))
    all_rows={}
    markets={}
    for market,info in index["review_index"]["markets"].items():
        records={}
        for part in info["pages"]:
            raw=read(part["path"])
            assert hashlib.sha256(raw).hexdigest()==part["sha256"],part["path"]
            p=json.loads(raw)
            for row in p["rows"]:
                r=dict(zip(p["columns"],row))
                assert r["id"] not in records
                records[r["id"]]=r
                if r["id"] in all_rows:
                    assert all_rows[r["id"]]==r
                all_rows[r["id"]]=r
        assert len(records)==info["count"]
        markets[market]=records
    assert len(all_rows)==index["unique_roles"]
    return index,all_rows,markets

def compare(old,new):
    added=set(new)-set(old)
    removed=set(old)-set(new)
    common=set(old)&set(new)
    changed={k for k in common if old[k]["fingerprint"]!=new[k]["fingerprint"]}
    stable=common-changed
    old_hints={tuple(pair) for row in old.values() for pair in row["provider_identities"]}
    novel_core={k for k in added if new[k]["ai_depth"] in CORE}
    return dict(old=len(old),new=len(new),added=len(added),removed=len(removed),
                changed=len(changed),unchanged=len(stable),
                added_core=len(novel_core),
                added_core_with_existing_provider_hint=sum(any(tuple(p) in old_hints for p in new[k]["provider_identities"]) for k in novel_core),
                changed_core=sum(new[k]["ai_depth"] in CORE for k in changed),
                added_core_observed_this_run=sum(any(s=="freehire" and f=="OBSERVED_THIS_RUN" for s,f in new[k]["source_states"]) for k in novel_core),
                changed_into_core=sum(old[k]["ai_depth"] not in CORE and new[k]["ai_depth"] in CORE for k in changed),
                same_id_core_without_fingerprint_change=sum(old[k]["ai_depth"] not in CORE and new[k]["ai_depth"] in CORE for k in stable))

class FullInventoryDiff(unittest.TestCase):
    def test_pinned_full_scan(self):
        subprocess.run(["git","fetch","--no-tags","--depth=1","origin",OLD],cwd=ROOT,check=True,timeout=120)
        old,old_rows,old_markets=inventory(lambda p:subprocess.check_output(["git","show",OLD+":"+p],cwd=ROOT,timeout=15))
        new,new_rows,new_markets=inventory(lambda p:(ROOT/p).read_bytes())
        h=json.loads((ROOT/"health.json").read_text())
        d=json.loads((ROOT/"feed/candidates.json").read_text())
        cold=json.loads((ROOT/"feed/coldstart.json").read_text())
        self.assertEqual(h["mode"],"full")
        self.assertEqual(d["generated_at"],h["last_success"])
        self.assertEqual(cold["generated_at"],h["last_success"])
        self.assertEqual(new["source_run_health"]["freehire"]["last_success"],h["last_success"])
        self.assertEqual(new["source_run_health"]["freehire"]["snapshot_alignment"],"MATCHED")
        print("FULL_SCAN_INVENTORY_DIFF",json.dumps(dict(global_delta=compare(old_rows,new_rows),
            markets={m:compare(old_markets[m],new_markets[m]) for m in new_markets},
            candidates=d.get("count"),unassigned=d.get("unassigned_count"),
            coldstart=cold.get("count"),coldstart_unassigned=cold.get("unassigned_count"),
            coverage=h["coverage_status"],window_status=dict(Counter(w["status"] for w in h["scan_windows"])),
            snapshot_alignment="MATCHED"),ensure_ascii=False))
