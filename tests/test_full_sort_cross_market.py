"""One-off bounded paired live probe. No production writes."""
import json
import unittest
from freehire_fetch import build_params,http_fetch,job_identity

LANES=[
("SG","swe",("software_engineering","backend"),None,3100),
("SG","ai",("data_engineering","data_science","data_analytics","ml_ai","ai_engineering"),None,2800),
("SG","infra",("security","solutions_engineering","devops","sre","network_engineering"),None,3800),
("SG","ai-title",(), 'title:"LLM engineer" OR title:"AI engineer" OR title:"agent engineer" OR title:"NLP engineer"',1300),
("CN","ai",("data_engineering","data_science","data_analytics","ml_ai","ai_engineering"),None,2000),
("CN","broad",("software_engineering","backend","qa","security","solutions_engineering","devops","sre","network_engineering","frontend","fullstack","mobile"),None,3900),
("CN","ai-title",(),"title:大模型 OR title:智能体 OR title:自然语言处理",1300),
]

class FullSortCrossMarket(unittest.TestCase):
    def test_paired_windows(self):
        output={}
        for country,lane,cats,query,mid in LANES:
            offsets=(mid,mid+100)
            pages={}
            # Interleave sorts to reduce time-of-request confounding.
            for attempt in range(2):
                for sort in ("created_at","posted_at"):
                    for offset in offsets:
                        p=build_params(country,"full",offset,categories=cats,query=query)
                        p["sort"]=sort
                        r=http_fetch(p,timeout=20,retries=0)
                        m=r["meta"]
                        assert m["offset"]==offset and not m.get("ignored_params") and not m.get("ignored_values")
                        assert not m.get("total_is_lower_bound")
                        ids=[job_identity(j) for j in r["data"]]
                        assert len(ids)==100,(country,lane,sort,offset,len(ids))
                        pages[attempt,sort,offset]=(ids,m["total"])
            result={}
            for sort in ("created_at","posted_at"):
                arrays=[[x for o in offsets for x in pages[t,sort,o][0]] for t in range(2)]
                result[sort]=dict(duplicates=[len(x)-len(set(x)) for x in arrays],
                    page_set_change=[len(set(pages[0,sort,o][0])^set(pages[1,sort,o][0])) for o in offsets],
                    same_page_order=[pages[0,sort,o][0]==pages[1,sort,o][0] for o in offsets],
                    totals=[pages[t,sort,o][1] for t in range(2) for o in offsets])
            output[country+"-"+lane]=result
            print("FULL_SORT_LANE",json.dumps({country+"-"+lane:result},ensure_ascii=False),flush=True)
        print("FULL_SORT_SUMMARY",json.dumps({s:dict(duplicate_rows=sum(sum(v[s]["duplicates"]) for v in output.values()),changed_page_sets=sum(sum(n>0 for n in v[s]["page_set_change"]) for v in output.values()),identical_page_orders=sum(sum(v[s]["same_page_order"]) for v in output.values())) for s in ("created_at","posted_at")},ensure_ascii=False))
