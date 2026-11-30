"""Bounded source experiment. Do not merge into default CI."""
import json
import unittest
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from collections import Counter
from pathlib import Path

class JobibaProbe(unittest.TestCase):
    def test_public_search(self):
        known=set()
        root=Path(__file__).resolve().parents[1]
        for path in (root/"feed/clean").glob("review-SG-*.json"):
            for row in json.loads(path.read_text())["rows"]:
                known.add((" ".join(str(row[3]).casefold().split()),
                           " ".join(str(row[4]).casefold().split())))
        for query in ("AI engineer","research engineer","machine learning"):
            url="https://jobiba.com/api/v1/jobs?"+urlencode(dict(q=query,location="Singapore",limit=20))
            try:
                with urlopen(Request(url,headers={"User-Agent":"freehirefetch source audit/1.0","Accept":"application/json"}),timeout=15) as response:
                    payload=json.loads(response.read(2_000_000))
                    status=response.status
            except Exception as exc:
                print("JOBIBA_PROBE",json.dumps(dict(query=query,error=str(exc))))
                continue
            rows=next((payload[k] for k in ("jobs","data","items","results") if isinstance(payload.get(k),list)),[])
            if not rows and isinstance(payload.get("data"),dict):
                rows=payload["data"].get("jobs",[])
            matches=0; fields=Counter(); hosts=Counter(); markets=Counter()
            from urllib.parse import urlsplit
            for row in rows:
                if not isinstance(row,dict): continue
                fields.update(row.keys())
                company=row.get("company") or row.get("companyName") or row.get("company_name") or ""
                if isinstance(company,dict): company=company.get("name","")
                title=row.get("title") or ""
                if (" ".join(str(company).casefold().split())," ".join(str(title).casefold().split())) in known: matches+=1
                for key in ("url","applyUrl","apply_url","sourceUrl","source_url"):
                    if isinstance(row.get(key),str): hosts[urlsplit(row[key]).hostname or "relative"]+=1
                markets[str(row.get("countryCode") or row.get("country") or "unknown")]+=1
            print("JOBIBA_PROBE",json.dumps(dict(query=query,status=status,rows=len(rows),root_keys=list(payload),fields=dict(fields),hosts=dict(hosts),markets=dict(markets),exact_company_title_matches=matches,meta=payload.get("meta",{})),default=str))
