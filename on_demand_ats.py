#!/usr/bin/env python3
"""On-demand public ATS fetch, isolated from ingestion feeds and applicant data."""
import argparse
from datetime import datetime, timezone
import hashlib
import html
import json
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen, build_opener, HTTPRedirectHandler
import re

import ats_discovery as ats

HOSTS = {"greenhouse": "boards-api.greenhouse.io",
         "ashby": "api.ashbyhq.com", "lever": "api.lever.co"}
MAX_BYTES = 64_000_000

def now():
    return datetime.now(timezone.utc).isoformat()

def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")

def validate_request(data):
    if set(data) != {"request_id", "boards"}:
        raise ValueError("request must contain only request_id and boards")
    rid = data["request_id"]
    if not isinstance(rid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", rid):
        raise ValueError("invalid request_id")
    boards = data["boards"]
    if not isinstance(boards, list) or not 1 <= len(boards) <= 5:
        raise ValueError("request must contain 1-5 public boards")
    seen = set()
    for b in boards:
        if not isinstance(b, dict) or set(b) != {"ats", "slug", "company", "markets"}:
            raise ValueError("board schema mismatch")
        if b["ats"] not in HOSTS or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", b["slug"]):
            raise ValueError("unsupported provider or invalid slug")
        if not isinstance(b["company"], str) or not 1 <= len(b["company"]) <= 100:
            raise ValueError("invalid public company name")
        if not isinstance(b["markets"], list):
            raise ValueError("markets must be a list")
        ats.validate(b)
        key = b["ats"], b["slug"].casefold()
        if key in seen:
            raise ValueError("duplicate board")
        seen.add(key)
    return data

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def fetch_board(board, directory):
    key = board["ats"]+"-"+board["slug"]
    meta = {"board": board, "requested_at": now(), "requests": [], "status":"UNVERIFIED"}
    def live_request(url, *, payload=None):
        u = urlparse(url)
        if payload is not None or u.scheme != "https" or u.hostname != HOSTS[board["ats"]] or u.username or u.password or u.port not in (None, 443):
            raise ValueError("unexpected API endpoint")
        reqmeta = {"url":url, "requested_at":now()}
        meta["requests"].append(reqmeta)
        req = Request(url, headers={"User-Agent":ats.USER_AGENT,
              "Accept":"application/json", "Cache-Control":"no-cache", "Pragma":"no-cache"})
        try:
            with build_opener(NoRedirect).open(req,timeout=25) as res:
                reqmeta.update(status=res.status, received_at=now(), headers={
                    k:res.headers.get(k) for k in ("Date","Age","Cache-Control","ETag","Last-Modified","X-Cache","Content-Type")})
                raw=res.read(MAX_BYTES+1)
            if len(raw)>MAX_BYTES:
                raise ValueError("response exceeds bounded size")
            reqmeta.update(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
            parsed=json.loads(raw)
            (directory/(key+".raw.json")).write_bytes(raw)
            return parsed
        except HTTPError as e:
            reqmeta.update(status=e.code, received_at=now())
            raise
    try:
        # Reuse source-specific parsing, not discovery.run(), cached detail,
        # publication state, or old feeds.
        with patch.object(ats, "request_json", live_request):
            rows=ats.listing(board)
        normalized=[]
        for row in rows:
            item=dict(row)
            item["jd"]=ats.plain(html.unescape(str(item.pop("description","") or "")))
            item["jd_chars"]=len(item["jd"])
            # Greenhouse's mapped posted_at is actually updated_at.
            if board["ats"]=="greenhouse":
                item["updated_at"]=item.pop("posted_at",None)
            item["market"]=ats.market_for(str(item.get("location","")), board)
            item["ai_signal"]=bool(ats.AI_TERMS.search(str(item.get("title",""))+" "+item["jd"]))
            normalized.append(item)
        write(directory/(key+".jobs.json"), normalized)
        relevant=[x for x in normalized if x["market"] and x["ai_signal"]
                  and ats.TECH_TITLES.search(str(x.get("title","")))]
        write(directory/(key+".review.json"), relevant)
        meta.update(status="BOARD_JSON_RETRIEVED", rows=len(normalized),
            identity_rows=sum(bool(x.get("id") and x.get("url")) for x in normalized),
            jd_rows=sum(bool(x["jd"]) for x in normalized),
            review_rows=len(relevant))
    except Exception as e:
        meta.update(status="SOURCE_ERROR", error=type(e).__name__+": "+str(e)[:400])
    return meta

def self_test():
    board={"ats":"greenhouse","slug":"fixture","company":"Fixture","markets":["SG"]}
    valid={"request_id":"test","boards":[board]}
    assert validate_request(valid)==valid
    for bad in [{"request_id":"../x","boards":[board]}, {"request_id":"test","boards":[dict(board,slug="../x")]},
                {"request_id":"test","boards":[board,board]}, {"request_id":"test","boards":[dict(board,ats="workday")]}]:
        try: validate_request(bad)
        except (ValueError, TypeError): pass
        else: raise AssertionError("bad request accepted")
    from tempfile import TemporaryDirectory
    fixture={"jobs":[{"id":123,"title":"AI Engineer","location":{"name":"Singapore"},
          "content":"&lt;p&gt;LLM tool use&lt;/p&gt;","absolute_url":"https://job-boards.greenhouse.io/fixture/jobs/123","updated_at":"2026-12-02"}]}
    class Response:
        status=200
        headers={"Date":"Wed, 02 Dec 2026 00:00:00 GMT"}
        def __enter__(self): return self
        def __exit__(self,*args): return False
        def read(self,*args): return json.dumps(fixture).encode()
    class Opener:
        def open(self,*args,**kwargs): return Response()
    with TemporaryDirectory() as tmp, patch(__name__+".build_opener",return_value=Opener()):
        p=Path(tmp)
        result=fetch_board(board,p)
        assert result["status"]=="BOARD_JSON_RETRIEVED" and result["rows"]==1 and result["review_rows"]==1, result
        row=json.loads((p/"greenhouse-fixture.jobs.json").read_text())[0]
        assert row["jd"]=="LLM tool use" and row["updated_at"]=="2026-12-02" and "posted_at" not in row
        assert (p/"greenhouse-fixture.raw.json").exists()
    with TemporaryDirectory() as tmp, patch.object(ats,"listing",side_effect=ValueError("fixture failure")):
        result=fetch_board(board,Path(tmp))
        assert result["status"]=="SOURCE_ERROR" and "rows" not in result
    print("PASS: request validation, shared ATS adapter, raw evidence, HTML text, date semantics, fail-closed")

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--request",type=Path)
    p.add_argument("--out",type=Path)
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args()
    if a.self_test:
        self_test()
        return 0
    if not a.request or not a.out:
        p.error("--request and --out required")
    data=validate_request(json.loads(a.request.read_text(encoding="utf-8")))
    a.out.mkdir(parents=True,exist_ok=False)
    results=[fetch_board(b,a.out) for b in data["boards"]]
    report={"request_id":data["request_id"],"completed_at":now(),
            "semantics":"source evidence only; review hints are not eligible or confirmed live applications",
            "results":results}
    write(a.out/"summary.json",report)
    for result in results:
        print("ATS_EVIDENCE "+json.dumps(result,ensure_ascii=True))
    return 0 if all(x["status"]=="BOARD_JSON_RETRIEVED" for x in results) else 1

if __name__=="__main__":
    raise SystemExit(main())
