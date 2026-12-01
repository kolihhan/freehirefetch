"""Bounded read-only check for within-window pagination instability."""
import json
import unittest
from collections import Counter
from freehire_fetch import build_params, http_fetch, job_identity

class PaginationInstabilityProbe(unittest.TestCase):
    def test_compare_sort_stability(self):
        categories=("software_engineering","backend","qa","security","solutions_engineering","devops","sre","network_engineering","frontend","fullstack","mobile")
        offsets=(3900,4000,4100)
        results={}
        for sort in ("created_at","posted_at"):
            passes=[]
            for _ in range(2):
                pages={}
                for offset in offsets:
                    params=build_params("CN","full",offset,categories=categories)
                    params["sort"]=sort
                    payload=http_fetch(params,timeout=20,retries=0)
                    data=payload["data"]
                    meta=payload["meta"]
                    self.assertEqual(meta.get("offset"),offset)
                    self.assertFalse(meta.get("ignored_params"))
                    ids=[job_identity(j) for j in data]
                    stamps=[str(j.get(sort) or "") for j in data]
                    pages[offset]=(ids,stamps,meta)
                passes.append(pages)
            summary=[]
            for pages in passes:
                ids=[i for off in offsets for i in pages[off][0]]
                stamps=[s for off in offsets for s in pages[off][1]]
                summary.append(dict(rows=len(ids),unique=len(set(ids)),
                    duplicates=len(ids)-len(set(ids)),
                    repeated_timestamps=sum(n for s,n in Counter(stamps).items() if s and n>1),
                    distinct_timestamps=len(set(stamps)),
                    totals=[pages[o][2]["total"] for o in offsets],
                    ignored_values=[pages[o][2].get("ignored_values",[]) for o in offsets],
                    total_lower_bound=[pages[o][2].get("total_is_lower_bound",False) for o in offsets],
                    adjacent_overlap=[len(set(pages[x][0])&set(pages[y][0])) for x,y in zip(offsets,offsets[1:])]))
            results[sort]=dict(passes=summary,
                same_page_set_changes=[len(set(passes[0][o][0])^set(passes[1][o][0])) for o in offsets],
                same_page_order=[passes[0][o][0]==passes[1][o][0] for o in offsets])
        print("PAGINATION_SORT_PROBE",json.dumps(results,ensure_ascii=False))
