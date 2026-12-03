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
from html.parser import HTMLParser
from urllib.request import Request, urlopen, build_opener, HTTPRedirectHandler
import re

import ats_discovery as ats

HOSTS = {"greenhouse": "boards-api.greenhouse.io",
         "ashby": "api.ashbyhq.com", "lever": "api.lever.co",
         "workable": "apply.workable.com"}
MAX_BYTES = 64_000_000

def now():
    return datetime.now(timezone.utc).isoformat()

def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")

def exact_endpoint(b):
    u=urlparse(b["url"])
    if u.scheme!="https" or u.username or u.password or u.port not in (None,443) or u.fragment:
        raise ValueError("unsafe exact URL")
    if b["ats"]=="workday_exact":
        if not re.fullmatch(r"[a-z0-9-]+\.wd[0-9]+\.myworkdayjobs\.com",u.hostname or "") or u.query:
            raise ValueError("invalid Workday host")
        m=re.fullmatch(r"/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)/job/([A-Za-z0-9_/%.-]+)",u.path)
        if not m or ".." in u.path or "%" in u.path or not m.group(2).endswith("_"+b["slug"]):
            raise ValueError("invalid exact Workday path")
        return f"https://{u.hostname}/wday/cxs/{u.hostname.split('.')[0]}/{m.group(1)}/job/{m.group(2)}"
    if b["ats"]=="shlab_exact":
        if u.hostname!="www.shlab.org.cn" or u.path!="/joinus/detail/"+b["slug"] or u.query not in ("mode=social","mode=4"):
            raise ValueError("invalid exact SHLab URL")
        return b["url"]
    raise ValueError("unsupported exact source")

class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip=0
        self.parts=[]
    def handle_starttag(self,tag,attrs):
        if tag in ("script","style","noscript","svg"):
            self.skip+=1
        if tag in ("h1","h2","h3","p","li","div","br") and not self.skip:
            self.parts.append("\n")
    def handle_endtag(self,tag):
        if tag in ("script","style","noscript","svg") and self.skip:
            self.skip-=1
    def handle_data(self,data):
        if not self.skip:
            self.parts.append(data)
def parse_exact(b, raw):
    if b["ats"]=="workday_exact":
        info=json.loads(raw).get("jobPostingInfo") or {}
        if str(info.get("jobReqId") or "")!=b["slug"]:
            raise ValueError("Workday requisition ID not confirmed")
        jd=ats.plain(html.unescape(str(info.get("jobDescription") or "")))
        if len(jd)<200:
            raise ValueError("missing substantive description")
        return {"id":b["slug"],"title":info.get("title"),"location":info.get("location"),
                "employment":info.get("timeType"),"posted_on":info.get("postedOn"),
                "external_url":info.get("externalUrl"),"jd":jd,"url":b["url"],
                "status":"EXACT_ID_AND_JD_RETRIEVED","apply_route":"UNTESTED"}
    p=VisibleText()
    p.feed(raw.decode("utf-8","replace"))
    visible=" ".join(" ".join(p.parts).split())
    # Only preserve evidence: role headings may be server-rendered or a shell.
    substantive="岗位职责" in visible and ("岗位要求" in visible or "任职要求" in visible)
    return {"id":b["slug"],"url":b["url"],"jd":visible,
            "status":"ROLE_PAGE_TEXT_RETRIEVED" if substantive else "HTML_SHELL_OR_INCOMPLETE",
            "apply_route":"UNTESTED"}

def fetch_exact(b,directory):
    key=b["ats"]+"-"+b["slug"]
    meta={"board":b,"requested_at":now(),"requests":[],"status":"UNVERIFIED"}
    try:
        url=exact_endpoint(b)
        rec={"url":url,"requested_at":now()}
        meta["requests"].append(rec)
        req=Request(url,headers={"User-Agent":ats.USER_AGENT,"Accept":"application/json" if b["ats"]=="workday_exact" else "text/html","Cache-Control":"no-cache","Pragma":"no-cache"})
        try:
            with build_opener(NoRedirect).open(req,timeout=15) as res:
                rec.update(status=res.status,received_at=now(),headers={k:res.headers.get(k) for k in ("Date","Age","Cache-Control","Content-Type","ETag","X-Cache")})
                raw=res.read(8_000_001)
        except HTTPError as e:
            rec.update(status=e.code,received_at=now())
            raise
        if len(raw)>8_000_000:
            raise ValueError("response too large")
        rec.update(bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest())
        (directory/(key+".raw")).write_bytes(raw)
        row=parse_exact(b,raw)
        write(directory/(key+".role.json"),row)
        meta.update(status=row["status"],jd_chars=len(row["jd"]))
    except Exception as e:
        meta.update(status="SOURCE_ERROR",error=type(e).__name__+": "+str(e)[:400])
    return meta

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
        if not isinstance(b, dict) or set(b) not in ({"ats", "slug", "company", "markets"}, {"ats", "slug", "company", "markets", "url"}):
            raise ValueError("board schema mismatch")
        if b["ats"] not in (*HOSTS, "workday_exact", "shlab_exact") or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", b["slug"]):
            raise ValueError("unsupported provider or invalid slug")
        if not isinstance(b["company"], str) or not 1 <= len(b["company"]) <= 100:
            raise ValueError("invalid public company name")
        if not isinstance(b["markets"], list):
            raise ValueError("markets must be a list")
        if b["ats"] in HOSTS:
            if "url" in b:
                raise ValueError("unexpected URL for board")
            if b["ats"] == "workable":
                if not b["markets"] or not set(b["markets"]) <= set(ats.REGIONS):
                    raise ValueError("invalid markets")
            else:
                ats.validate(b)
        else:
            if not b["markets"] or not set(b["markets"]) <= set(ats.REGIONS):
                raise ValueError("invalid markets")
            exact_endpoint(b)
        key = b["ats"], b["slug"].casefold()
        if key in seen:
            raise ValueError("duplicate board")
        seen.add(key)
    return data

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def workable_rows(board, data):
    """Preserve location observations separately from the global shortcode identity."""
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise ValueError("invalid Workable listing")
    rows = []
    seen = set()
    titles = {}
    for j in data["jobs"]:
        if not isinstance(j, dict):
            raise ValueError("invalid Workable row")
        identity = j.get("shortcode")
        title = j.get("title")
        if (not isinstance(identity, str) or not re.fullmatch(r"[A-Z0-9]{10}", identity)
                or not isinstance(title, str) or not title.strip()):
            raise ValueError("invalid Workable role identity")
        url = "https://apply.workable.com/j/" + identity
        if j.get("url") != url or j.get("application_url") not in (None, "", url+"/apply"):
            raise ValueError("Workable route identity mismatch")
        if identity in titles and titles[identity] != title:
            raise ValueError("conflicting titles for Workable shortcode")
        titles[identity] = title
        locations = j.get("locations")
        if not isinstance(locations, list) or any(not isinstance(x, dict) for x in locations):
            raise ValueError("invalid Workable locations")
        visible = [loc for loc in locations if loc.get("hidden") is False]
        for loc in visible or [{}]:
            code = loc.get("countryCode")
            market = code if code in board["markets"] else None
            location = ", ".join(str(loc[k]) for k in ("city", "region", "country") if loc.get(k))
            row = {"id": identity, "title": title, "url": url,
                   "apply_url": j.get("application_url") or "",
                   "location": location, "country_code": code, "market": market,
                   "description": j.get("description") or "",
                   "posted_at": j.get("published_on") or "",
                   "employment": j.get("employment_type") or ""}
            key = json.dumps(row, sort_keys=True, ensure_ascii=False)
            if key not in seen:
                seen.add(key)
                rows.append(row)
    return rows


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
        if board["ats"] == "workable":
            rows=workable_rows(board, live_request("https://apply.workable.com/api/v1/widget/accounts/" + board["slug"] + "?details=true"))
        else:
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
            if board["ats"] != "workable":
                item["market"]=ats.market_for(str(item.get("location","")), board)
            item["ai_signal"]=bool(ats.AI_TERMS.search(str(item.get("title",""))+" "+item["jd"]))
            normalized.append(item)
        write(directory/(key+".jobs.json"), normalized)
        relevant=[x for x in normalized if x["market"] and x["ai_signal"]
                  and ats.TECH_TITLES.search(str(x.get("title","")))]
        write(directory/(key+".review.json"), relevant)
        meta.update(status="BOARD_JSON_RETRIEVED", rows=len(normalized),
            identity_rows=sum(bool(x.get("id") and x.get("url")) for x in normalized),
            distinct_ids=len({x["id"] for x in normalized if x.get("id")}),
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
    wd={"ats":"workday_exact","slug":"R123","company":"Fixture","markets":["SG"],"url":"https://fixture.wd1.myworkdayjobs.com/en-US/Careers/job/Singapore/AI-Engineer_R123"}
    assert exact_endpoint(wd)=="https://fixture.wd1.myworkdayjobs.com/wday/cxs/fixture/Careers/job/Singapore/AI-Engineer_R123"
    assert validate_request({"request_id":"test","boards":[wd]})
    payload={"jobPostingInfo":{"jobReqId":"R123","jobDescription":"<p>"+("LLM research. "*30)+"</p>"}}
    assert parse_exact(wd,json.dumps(payload).encode())["status"]=="EXACT_ID_AND_JD_RETRIEVED"
    try: parse_exact(dict(wd,slug="R456"),json.dumps(payload).encode())
    except ValueError: pass
    else: raise AssertionError("wrong req accepted")
    try: exact_endpoint(dict(wd,url="https://evil.example/job/AI-Engineer_R123"))
    except ValueError: pass
    else: raise AssertionError("unsafe host accepted")
    sh={"ats":"shlab_exact","slug":"123","company":"Fixture","markets":["CN"],"url":"https://www.shlab.org.cn/joinus/detail/123?mode=social"}
    assert exact_endpoint(sh)==sh["url"]
    assert parse_exact(sh,b"<html>Loading...</html>")["status"]=="HTML_SHELL_OR_INCOMPLETE"
    print("PASS: exact Workday ID match, endpoint validation, HTML shell detection")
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
    results=[fetch_board(b,a.out) if b["ats"] in HOSTS else fetch_exact(b,a.out) for b in data["boards"]]
    report={"request_id":data["request_id"],"completed_at":now(),
            "semantics":"source evidence only; review hints are not eligible or confirmed live applications",
            "results":results}
    write(a.out/"summary.json",report)
    for result in results:
        print("ATS_EVIDENCE "+json.dumps(result,ensure_ascii=True))
    return 0 if all(x["status"] in ("BOARD_JSON_RETRIEVED","EXACT_ID_AND_JD_RETRIEVED","ROLE_PAGE_TEXT_RETRIEVED") for x in results) else 1

if __name__=="__main__":
    raise SystemExit(main())
