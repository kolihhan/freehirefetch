"""Read maintained public aggregators, preserve broad discovery leads, never infer apply eligibility."""
import concurrent.futures
import gzip
import io
import json
import re
import sys
from collections import Counter
from urllib.request import Request, urlopen

WORKOPIA = "https://raw.githubusercontent.com/workopia/Singapore-Graduate-Internship-Jobs/main/.github/scripts/listings.json"
RILEY = "https://riley-dorrington.github.io/job-board-data/data/chunks/"
MARKETS = {
    "SG": r"\bSingapore\b|新加坡|Singapour",
    "MY": r"\b(?:Malaysia|Kuala Lumpur|Penang|Selangor|Cyberjaya|Johor|Petaling Jaya|Putrajaya|Kedah|Melaka|Ipoh|Kuching|Bayan Lepas)\b|马来西亚|吉隆坡|槟城",
    "CN": r"\b(?:China|Beijing|Shanghai|Shenzhen|Guangzhou|Hangzhou|Chengdu|Nanjing|Suzhou|Wuhan|Xian|Xi.an|Chongqing|Tianjin|Ningbo|Xiamen|Fuzhou|Hefei|Wuxi|Dongguan|Hong Kong)\b|中国|北京|上海|深圳|广州|杭州|成都|南京|苏州|武汉|西安|重庆|天津|宁波|厦门|福州|合肥|无锡|东莞",
}
AI = re.compile(r"\b(?:AI|ML|LLM|NLP|RAG|agent(?:ic)?|machine learning|deep learning|retrieval|research (?:engineer|assistant|associate)|data scien(?:ce|tist)|applied scientist|computer vision|generative AI|artificial intelligence)\b|大模型|智能体|人工智能|自然语言|机器学习|算法|深度学习|检索|模型评测", re.I)
BROAD = re.compile(r"\b(?:software|developer|engineer|scientist|research|data|analytics|solutions|platform|computational|graduate|trainee)\b|研发|开发|工程师|研究|数据|校招",re.I)
INTERN = re.compile(r"\b(?:intern|internship)\b|实习",re.I)

def download(url, compressed=False):
    with urlopen(Request(url,headers={"User-Agent":"FreeHireFetch public feed reader"}), timeout=35) as res:
        data=res.read(24*1024*1024+1)
    if len(data)>24*1024*1024: raise ValueError("response exceeds 24 MiB bound")
    if compressed:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            data=stream.read(90*1024*1024+1)
        if len(data)>90*1024*1024: raise ValueError("chunk exceeds 90 MiB decoded bound")
    return json.loads(data)

def project(row, source):
    title=str(row.get("title") or "")
    location=row.get("location") or ""
    if isinstance(location,dict): location=location.get("name") or ""
    if isinstance(location,list): location="; ".join(map(str,location))
    location=str(location)
    url=str(row.get("url") or "")
    skills=str(row.get("skills") or "")
    text=title+" "+skills
    if not title or not url.startswith("https://") or row.get("active") is False or INTERN.search(title) or row.get("tier")=="Intern": return []
    if source=="workopia":
        regions=["SG"] # curated Singapore feed; specific location remains evidence, not eligibility
    else:
        regions=[m for m,p in MARKETS.items() if re.search(p,location,re.I)]
        if re.search(r"\bHong Kong\b|香港",location,re.I) and not re.search(r"\b(?:Mainland China|Beijing|Shanghai|Shenzhen)\b|中国大陆|北京|上海|深圳",location,re.I):
            regions=[m for m in regions if m!="CN"]
    if not (AI.search(text) or BROAD.search(title) or row.get("category") in ("tech","data")): return []
    return [dict(source=source,market=m,id=str(row.get("id") or url),company=row.get("company_name") or row.get("company") or row.get("company_slug"),title=title,location=location,url=url,ai_signal=bool(AI.search(text)),posted_at=row.get("date_posted") or row.get("first_seen"),updated_at=row.get("updated_at"),salary=row.get("salary_display"),sponsorship_hint=row.get("sponsorship"),application_verified=False) for m in regions]

def riley():
    manifest=download(RILEY+"jobs_manifest.json")
    names=manifest.get("chunks")
    stamp=manifest.get("last_updated")
    if not stamp or not isinstance(names,list) or not names: raise ValueError("manifest missing timestamp/chunks")
    if any(not isinstance(n,str) or not re.fullmatch(r"jobs_chunk_[A-Za-z0-9_-]+\.json\.gz",n) for n in names):
        raise ValueError("unexpected chunk name")
    rows=[]; raw=0; failures=0
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for future in concurrent.futures.as_completed([pool.submit(download,RILEY+n,True) for n in names[:48]]):
            try:
                chunk=future.result()
                if not isinstance(chunk,list): raise ValueError("invalid chunk")
                raw+=len(chunk)
                for row in chunk:
                    if isinstance(row,dict): rows.extend(project(row,"riley"))
            except Exception as exc:
                failures+=1
                print("AGGREGATOR_ERROR "+json.dumps({"source":"riley","error":str(exc)[:200]}))
    return rows,{"source":"riley","as_of":stamp,"raw":raw,"chunks_total":len(names),"chunks_ok":min(48,len(names))-failures,"coverage":"COMPLETE_SNAPSHOT" if not failures and len(names)<=48 else "PARTIAL_COVERAGE"}

def workopia():
    data=download(WORKOPIA)
    entries=data["listings"]
    stamp=data["meta"]["generated_at"]
    if not isinstance(entries,list) or not stamp: raise ValueError("invalid structured feed")
    rows=[lead for row in entries if isinstance(row,dict) for lead in project(row,"workopia")]
    return rows,{"source":"workopia","as_of":stamp,"raw":len(entries),"coverage":"CURATED_SLICE"}

def main():
    failed=False
    for fn in (workopia,riley):
        try:
            rows,health=fn()
            # Exact per-market URL only. Ambiguity, experience, salary and visa are for second-pass review.
            unique={(x["market"],x["url"]):x for x in rows}
            counts=Counter(x["market"] for x in unique.values())
            for row in sorted(unique.values(),key=lambda x:(not x["ai_signal"],x["market"],x["url"])):
                print("AGGREGATOR_ROW "+json.dumps(row,ensure_ascii=False))
            health["wide_unique"]=dict(counts)
            health["ai_signal"]=sum(x["ai_signal"] for x in unique.values())
            print("AGGREGATOR_HEALTH "+json.dumps(health))
            failed |= health["coverage"]=="PARTIAL_COVERAGE"
        except Exception as exc:
            failed=True
            print("AGGREGATOR_HEALTH "+json.dumps({"source":fn.__name__,"coverage":"UNAVAILABLE","error":str(exc)[:200]}))
    return int(failed)

if __name__=="__main__":
    if "--self-test" in sys.argv:
        assert project({"title":"AI Engineer","location":"Kuala Lumpur","url":"https://example.com/1"}, "riley")[0]["market"]=="MY"
        assert project({"title":"Research Assistant","location":{"name":"Singapore"},"url":"https://example.com/2"},"riley")[0]["ai_signal"]
        assert project({"title":"AI Engineer","location":"Shanghai","url":"https://example.com/3"},"riley")[0]["market"]=="CN"
        assert not project({"title":"AI intern","location":"Singapore","url":"https://example.com/4"},"riley")
        assert project({"title":"Software Engineer","category":"tech","url":"https://example.com/5","sponsorship":False},"workopia")
        assert not project({"title":"AI Engineer","location":"Hong Kong","url":"https://example.com/6"},"riley")
        print("6 conservative screening checks passed")
    else:
        sys.exit(main())
