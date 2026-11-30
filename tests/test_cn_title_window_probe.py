"""One-off bounded comparison of additional CN title windows. Do not merge."""
import json
import unittest
from collections import Counter
import freehire_fetch as worker
import firehose_fetch as firehose
from candidate_snapshot import build_candidate_snapshot
from public_quality import role_identity
from role_tags import tag_role

class CNTitleWindowProbe(unittest.TestCase):
    def test_incremental_title_coverage(self):
        firehose.configure_worker()
        def fetch(params):
            return worker.http_fetch(params,timeout=20,retries=0)
        baseline_stats=[]
        base=worker.fetch_market(fetch,"CN","delta",max_rows=1000,coverage=baseline_stats)
        base_ids={worker.job_identity(j) for j in base}
        def exact(job):
            key=role_identity(job)
            return key if key and key[0]=="exact" else None
        base_exact={key for j in base if (key:=exact(j))}
        print("CN_BASELINE",json.dumps(dict(rows=len(base),windows=baseline_stats)))
        self.assertTrue(all(w["status"]=="REPORTED_WINDOW_COMPLETE" for w in baseline_stats))
        queries=[
            "title:机器学习 OR title:人工智能 OR title:算法工程师 OR title:算法研究员",
            "title:研究助理 OR title:研究工程师 OR title:研究科学家 OR title:研究员",
        ]
        seen=set(base_ids)
        exact_seen=set(base_exact)
        for query in queries:
            windows=[]
            data=worker._fetch_category_window(fetch,"CN","delta",(),300,100,query=query,coverage=windows)
            unique=[]
            for job in data:
                key=worker.job_identity(job)
                native=exact(job)
                if key in seen or native is not None and native in exact_seen:
                    continue
                seen.add(key)
                if native: exact_seen.add(native)
                unique.append(job)
            retained=[j for j in unique if not worker.machine_flags(j)[0]]
            snap=build_candidate_snapshot({"CN":retained},"probe","delta")
            candidate_ids={c["identity"] for c in snap["candidates"]}
            tags=Counter()
            outside=Counter()
            core=0
            exact_core=0
            for job in retained:
                category=str(job.get("category") or "")
                evidence=tag_role(job.get("title"),job.get("description"),"THIRD_PARTY_TEXT")
                depth=evidence["ai_depth"]
                tags[depth]+=1
                if depth in {"MODEL_RESEARCH_OR_EVALUATION","AI_SYSTEM_DEVELOPMENT"}:
                    core+=1
                    exact_core+=bool(exact(job))
                    if category not in firehose.BROAD_CATEGORIES: outside[category]+=1
            print("CN_TITLE_PROBE",json.dumps(dict(query=query,windows=windows,raw=len(data),
                net_new_source_or_exact_ids=len(unique),after_title_drop=len(retained),
                selected_candidates=len(candidate_ids),ai_depth=dict(tags),
                core_ai_duties=core,core_with_exact_native_id=exact_core,
                core_outside_existing_categories=dict(outside)),ensure_ascii=False))
