#!/usr/bin/env python3
"""Bounded, read-only public HTTPS page reader. No credentials or applications."""
from __future__ import annotations
import argparse
import hashlib
import ipaddress
import json
import re
import select
import socket
import socketserver
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit, urljoin, parse_qs
from datetime import date
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler
from browser_liveness import BLOCKED_RE, CLOSED_RE, APPLY_RE
from teamtailor_feed import teamtailor_rss

MAX_RAW=8_000_000
MAX_TEXT=150_000
MAX_TARGETS=5
BLOCK_CODES={401,403,429}
ROLE_MARKERS=re.compile(r"responsibilit|qualifications?|requirements?|job description|what you.ll do|岗位职责|任职要求|岗位要求|招聘条件|招聘要求|工作职责",re.I)
HOST_PATTERN=re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?",re.I)

def now():
    return datetime.now(timezone.utc).isoformat()

def write(path,obj):
    path.write_text(json.dumps(obj,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")

def public_url(url):
    if not isinstance(url,str) or len(url)>1800 or any(ord(c)<33 for c in url):
        raise ValueError("invalid URL")
    p=urlsplit(url)
    h=p.hostname or ""
    if p.scheme!="https" or p.username or p.password or p.port not in (None,443) or p.fragment:
        raise ValueError("HTTPS public URL only")
    if not HOST_PATTERN.fullmatch(h) or "." not in h or h.endswith((".local",".internal",".localhost",".test",".invalid")):
        raise ValueError("public DNS hostname required")
    try:
        ipaddress.ip_address(h)
    except ValueError:
        pass
    else:
        raise ValueError("IP literals not allowed")
    if any(re.search(r"(?:^|[&;])"+k+r"=",p.query,re.I) for k in ("token","access_token","auth","password","signature","session","api_key","code")):
        raise ValueError("possible credential-bearing URL")
    return p

def validate(data):
    if not isinstance(data,dict):
        raise ValueError("invalid request schema")
    if data.get("mode")=="employer_scan":
        return validate_employer_scan(data)
    if data.get("mode")=="cn_post_probe":
        return validate_cn_post_probe(data)
    if set(data)!={"request_id","targets"}:
        raise ValueError("invalid request schema")
    if not isinstance(data["request_id"],str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",data["request_id"]):
        raise ValueError("invalid request id")
    ts=data["targets"]
    if not isinstance(ts,list) or not 1<=len(ts)<=MAX_TARGETS:
        raise ValueError("1-5 public targets required")
    seen=set()
    for t in ts:
        if not isinstance(t,dict) or set(t)!={"url","kind","expected_title"}:
            raise ValueError("target schema: url, kind, expected_title")
        public_url(t["url"])
        if t["kind"] not in ("role","document","listing") or not isinstance(t["expected_title"],str) or len(t["expected_title"])>200:
            raise ValueError("invalid target")
        if t["url"] in seen:
            raise ValueError("duplicate URL")
        seen.add(t["url"])
    return data

def public_addresses(host):
    # Resolve and pin the actual outbound IP in the proxy, not only preflight DNS.
    public_url("https://"+host+"/")
    addresses=list(dict.fromkeys(x[4][0] for x in socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)))
    if not addresses or any(not ipaddress.ip_address(x).is_global or ipaddress.ip_address(x).is_multicast for x in addresses):
        raise ValueError("non-public DNS destination")
    return addresses

class Tunnel(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(8)
        upstream=None
        try:
            line=self.rfile.readline(4096).decode("ascii","strict").strip()
            parts=line.split()
            if len(parts)!=3 or parts[0]!="CONNECT" or not parts[1].endswith(":443"):
                raise ValueError("only HTTPS CONNECT allowed")
            host=parts[1][:-4]
            for _ in range(80):
                h=self.rfile.readline(4096)
                if h in (b"\r\n",b"\n"):
                    break
                if not h:
                    raise ValueError("incomplete request")
            else:
                raise ValueError("oversized request headers")
            addresses=public_addresses(host)
            for address in addresses[:4]:
                try:
                    upstream=socket.create_connection((address,443),timeout=5)
                    break
                except OSError:
                    continue
            if upstream is None:
                raise OSError("no public endpoint connected")
            self.connection.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            upstream.settimeout(5)
            self.connection.settimeout(5)
            deadline=time.monotonic()+45
            total=0
            while time.monotonic()<deadline and total<32_000_000:
                readable,_,_=select.select([self.connection,upstream],[],[],2)
                for src in readable:
                    data=src.recv(65536)
                    if not data:
                        return
                    total+=len(data)
                    dst=upstream if src is self.connection else self.connection
                    dst.sendall(data)
        except (ValueError,OSError,UnicodeError):
            if upstream is None:
                try:
                    self.connection.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                except OSError:
                    pass
        finally:
            if upstream is not None:
                upstream.close()

class Proxy(socketserver.ThreadingTCPServer):
    daemon_threads=True
    allow_reuse_address=True

class PublicRedirect(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        public_url(newurl)
        return super().redirect_request(req,fp,code,msg,headers,newurl)

class TextPage(HTMLParser):
    def __init__(self,base):
        super().__init__(convert_charrefs=True)
        self.base=base
        self.skip=0
        self.in_title=False
        self.title=[]
        self.parts=[]
        self.links=[]
        self.anchor=None
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag in ("script","style","noscript","svg","template"):
            self.skip+=1
        if self.skip:
            return
        if tag=="title":
            self.in_title=True
        if tag in ("h1","h2","h3","h4","p","li","div","br","section","article","tr"):
            self.parts.append("\n")
        if tag=="a":
            self.anchor=[a.get("href",""),[]]
    def handle_endtag(self,tag):
        if tag in ("script","style","noscript","svg","template") and self.skip:
            self.skip-=1
        if self.skip:
            return
        if tag=="title":
            self.in_title=False
        if tag=="a" and self.anchor:
            href,label=self.anchor
            label=" ".join(" ".join(label).split())[:250]
            url=urljoin(self.base,href)
            if href and label and len(self.links)<150 and urlsplit(url).scheme in ("https","mailto"):
                self.links.append({"text":label,"url":url[:1800]})
            self.anchor=None
    def handle_data(self,data):
        if self.skip:
            return
        if self.in_title:
            self.title.append(data)
        self.parts.append(data)
        if self.anchor:
            self.anchor[1].append(data)
    def result(self):
        return {"title":" ".join(self.title).strip()[:300],
                "text":"\n".join(x for x in (" ".join(x.split()) for x in "".join(self.parts).splitlines()) if x),
                "links":self.links}

def norm(s):
    return " ".join(re.findall(r"\w+",str(s).casefold()))

def assess(target,obs):
    status=obs.get("http_status")
    if status in BLOCK_CODES:
        return "ACCESS_RESTRICTED"
    if status is None or status>=400:
        return "HTTP_OR_NETWORK_ERROR"
    text=obs.get("text","")
    title=obs.get("title","")
    if BLOCKED_RE.search((title+"\n"+text)[:3500]):
        return "ACCESS_RESTRICTED"
    if CLOSED_RE.search(text[:10000]):
        return "EXPLICIT_CLOSURE_SIGNAL"
    expected=norm(target["expected_title"])
    obs["expected_title_match"]=bool(expected and expected in norm(title+"\n"+text))
    if len(text)<250:
        return "INCOMPLETE_TEXT"
    if target["kind"]=="role" and (not ROLE_MARKERS.search(text) or (expected and not obs["expected_title_match"])):
        return "INCOMPLETE_TEXT"
    if expected and not obs["expected_title_match"]:
        return "TEXT_IDENTITY_UNCONFIRMED"
    return "TEXT_RETRIEVED"

def employer_endpoint(url):
    p = public_url(url)
    return {
        ("careers.tencent.com","/tencentcareer/api/post/Query"):"tencent_listing",
        ("careers.tencent.com","/tencentcareer/api/post/ByPostId"):"tencent_detail",
        ("www.amazon.jobs","/zh/search.json"):"amazon_listing",
    }.get((p.hostname,p.path))


def employer_json(raw, url):
    """Strict source-specific evidence, never an application/liveness verdict."""
    kind = employer_endpoint(url)
    if not kind:
        raise ValueError("unsupported employer endpoint")
    query = parse_qs(urlsplit(url).query)
    data = json.loads(raw)
    if not isinstance(data,dict):
        raise ValueError("invalid employer JSON")
    def string(row,key,required=False):
        value = row.get(key,"")
        if not isinstance(value,str) or (required and not value.strip()):
            raise ValueError("missing or invalid "+key)
        return value
    def integer(key, minimum):
        v = query.get(key,[])
        if len(v)!=1 or not re.fullmatch(r"[0-9]+",v[0]) or int(v[0])<minimum:
            raise ValueError("invalid "+key)
        return int(v[0])
    total = None
    if kind.startswith("tencent"):
        if data.get("Code")!=200 or not isinstance(data.get("Data"),dict):
            raise ValueError("Tencent response error")
        body=data["Data"]
        if kind=="tencent_detail":
            source_rows=[body]
            expected=query.get("postId",[])
            if len(expected)!=1 or body.get("PostId")!=expected[0]:
                raise ValueError("Tencent detail identity mismatch")
        else:
            total=body.get("Count")
            source_rows=body.get("Posts")
            if query.get("area")!=["cn"]:
                raise ValueError("Tencent CN scope not requested")
            integer("pageIndex",1)
            limit=integer("pageSize",1)
    else:
        if data.get("error") is not None or query.get("country")!=["CHN"]:
            raise ValueError("Amazon response error or missing CN scope")
        total=data.get("hits")
        source_rows=data.get("jobs")
        integer("offset",0)
        limit=integer("result_limit",1)
    if not isinstance(source_rows,list):
        raise ValueError("missing source rows")
    if kind!="tencent_detail" and (type(total) is not int or total<0 or len(source_rows)>limit or len(source_rows)>total):
        raise ValueError("invalid source total or page length")
    rows=[]
    seen=set()
    for row in source_rows:
        if not isinstance(row,dict):
            raise ValueError("invalid source row")
        apply_route_evidence="UNVERIFIED"
        if kind.startswith("tencent"):
            identity=string(row,"PostId",True)
            title=string(row,"RecruitPostName",True)
            if not re.fullmatch(r"[0-9]{10,24}",identity):
                raise ValueError("invalid Tencent ID")
            link=string(row,"PostURL",True)
            route=urlsplit(link)
            if (route.scheme not in ("http","https") or route.netloc!="careers.tencent.com"
                or route.path!="/jobdesc.html" or route.query!="postId="+identity or route.fragment):
                raise ValueError("Tencent role route mismatch")
            url_value="https://careers.tencent.com/jobdesc.html?postId="+identity
            location=string(row,"LocationName",True)
            if kind=="tencent_listing" and row.get("CountryName")!="中国":
                raise ValueError("Tencent listing country mismatch")
            market="CN" if kind=="tencent_listing" else None
            responsibilities=string(row,"Responsibility")
            requirements=string(row,"Requirement")
            updated=string(row,"LastUpdateTime")
            if updated:
                m=re.fullmatch(r"(\d{4})年(\d{1,2})月(\d{1,2})日",updated)
                if not m:
                    raise ValueError("invalid Tencent update date")
                updated=date(*map(int,m.groups())).isoformat()
            posted=""
            apply_url=""
            company="Tencent"
        else:
            identity=string(row,"id_icims",True)
            title=string(row,"title",True)
            path=string(row,"job_path",True)
            salesforce=bool(re.fullmatch(r"SF[0-9]{9}",identity))
            if salesforce:
                valid_path=bool(re.fullmatch(r"/zh/jobs/"+identity+r"/(?:[A-Za-z0-9_-]+/?)?",path))
            else:
                valid_path=bool(re.fullmatch(r"[0-9]+",identity) and re.fullmatch(r"/zh/jobs/"+identity+r"/[A-Za-z0-9_-]+/?",path))
            if not valid_path:
                raise ValueError("Amazon role route mismatch")
            if row.get("country_code")!="CHN":
                raise ValueError("Amazon listing country mismatch")
            url_value="https://www.amazon.jobs"+path
            apply_url=string(row,"url_next_step")
            if salesforce:
                # The public listing associates an external Salesforce requisition
                # with this role, but the IDs are not independently reconciled.
                if apply_url and not re.fullmatch(r"https://hvr-amazon\.my\.site\.com/JobDetails\?reqid=[A-Za-z0-9]{18}&isapply=1",apply_url):
                    raise ValueError("Amazon external application route mismatch")
                if apply_url:
                    apply_route_evidence="EXTERNAL_ID_UNRECONCILED"
                    apply_url=""
            elif apply_url and apply_url not in tuple("https://"+host+"/jobs/"+identity+"/apply" for host in ("account.amazon.jobs","account.amazon.com")):
                raise ValueError("Amazon apply route mismatch")
            location=string(row,"location",True)
            market="CN"
            responsibilities=string(row,"description")
            requirements=string(row,"basic_qualifications")
            preferred="" if row.get("preferred_qualifications") is None else string(row,"preferred_qualifications")
            if preferred:
                requirements += "\n\nPreferred qualifications:\n"+preferred
            posted=string(row,"posted_date")
            if posted:
                posted=datetime.strptime(" ".join(posted.split()),"%B %d, %Y").date().isoformat()
            updated=""
            company=string(row,"company_name",True)
        if identity in seen:
            raise ValueError("duplicate employer ID within page")
        seen.add(identity)
        placeholder=any(v.strip().casefold() in {"test","测试","placeholder"} for v in (responsibilities,requirements))
        jd_kind="PLACEHOLDER_JD" if placeholder else "RESPONSIBILITIES_AND_REQUIREMENTS" if responsibilities.strip() and requirements.strip() else "PARTIAL_JD"
        rows.append({"provider":kind.split("_")[0],"id":identity,"title":title,"company":company,
                     "url":url_value,"apply_url":apply_url,"market":market,"location":location,
                     "responsibilities":responsibilities,"requirements":requirements,
                     "posted_at":posted,"updated_at":updated,
                     "jd_kind":jd_kind,"apply_route_evidence":apply_route_evidence,
                     "application_status":"UNVERIFIED"})
    return {"source_kind":kind,"reported_total":total,"rows":rows}


def validate_employer_scan(data):
    if set(data)!={"request_id","mode","sources"} or data["mode"]!="employer_scan":
        raise ValueError("invalid employer scan schema")
    if not isinstance(data["request_id"],str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",data["request_id"]):
        raise ValueError("invalid request id")
    sources=data["sources"]
    if not isinstance(sources,list) or not 1<=len(sources)<=2:
        raise ValueError("one or two employer sources required")
    seen=set()
    for source in sources:
        if not isinstance(source,dict) or set(source)!={"provider","page_size","max_pages","detail_limit"}:
            raise ValueError("invalid employer scan source")
        provider=source["provider"]
        if provider not in ("tencent","amazon") or provider in seen:
            raise ValueError("invalid or repeated provider")
        seen.add(provider)
        for key,low,high in (("page_size",1,50),("max_pages",1,5),("detail_limit",0,5)):
            v=source[key]
            if type(v) is not int or not low<=v<=high:
                raise ValueError("invalid scan bound "+key)
        if provider=="amazon" and source["detail_limit"]:
            raise ValueError("Amazon detail budget must be zero")
    return data


def employer_listing_url(provider,page,size):
    if provider=="tencent":
        return "https://careers.tencent.com/tencentcareer/api/post/Query?area=cn&pageIndex="+str(page+1)+"&pageSize="+str(size)+"&language=zh-cn"
    if provider=="amazon":
        return "https://www.amazon.jobs/zh/search.json?offset="+str(page*size)+"&result_limit="+str(size)+"&sort=recent&country=CHN"
    raise ValueError("unknown employer provider")


def scan_employer(source,directory,proxy):
    """Collect bounded source observations, never remove jobs or claim live applications."""
    provider=source["provider"]
    directory.mkdir(exist_ok=False)
    total=None
    rows=[]
    seen=set()
    requests=[]
    status="CAPPED"
    detail_failures=[]
    detail_completed=0
    def request(url):
        if requests:
            time.sleep(1)
        target={"url":url,"kind":"listing","expected_title":""}
        obs,raw=fetch_http(target,proxy)
        evidence=obs.get("employer_evidence")
        report=save(directory,len(requests)+1,target,[obs],raw)
        requests.append(report)
        if obs.get("status")!="EMPLOYER_JSON_RETRIEVED" or not evidence:
            return None
        return evidence
    for page in range(source["max_pages"]):
        size=source["page_size"]
        evidence=request(employer_listing_url(provider,page,size))
        if evidence is None:
            status="SOURCE_ERROR"
            break
        page_total=evidence["reported_total"]
        batch=evidence["rows"]
        if total is None:
            total=page_total
        if (page_total!=total or len(batch)!=min(size,max(total-page*size,0))
                or any(row["id"] in seen for row in batch)):
            status="UNSTABLE"
            break
        rows.extend(batch)
        seen.update(row["id"] for row in batch)
        if len(rows)==total:
            status="REPORTED_TOTAL_MATCHED"
            break
    # Stop on any listing error. Never reclassify a partial listing as a full JD.
    if provider=="tencent" and status in ("CAPPED","REPORTED_TOTAL_MATCHED"):
        for row in [r for r in rows if r["jd_kind"]=="PARTIAL_JD"][:source["detail_limit"]]:
            evidence=request("https://careers.tencent.com/tencentcareer/api/post/ByPostId?postId="+row["id"]+"&language=zh-cn")
            if evidence is None:
                detail_failures.append({"id":row["id"],"reason":"SOURCE_ERROR"})
                break
            detail=evidence["rows"][0]
            if any(detail.get(k)!=row.get(k) for k in ("id","title","url","location","updated_at")):
                detail_failures.append({"id":row["id"],"reason":"LIST_DETAIL_CONFLICT"})
                continue
            if detail["jd_kind"]!="RESPONSIBILITIES_AND_REQUIREMENTS":
                detail_failures.append({"id":row["id"],"reason":"PARTIAL_JD"})
                continue
            for key in ("responsibilities","requirements","jd_kind"):
                row[key]=detail[key]
            row["jd_origin"]="MATCHED_DETAIL"
            detail_completed+=1
    summary={"provider":provider,"status":status,"reported_total":total,"unique_rows":len(rows),
             "full_section_rows":sum(r["jd_kind"]=="RESPONSIBILITIES_AND_REQUIREMENTS" for r in rows),
             "detail_completed":detail_completed,"detail_failures":detail_failures,
             "requests":requests,"scope":"bounded observations; no closure or completeness guarantee"}
    write(directory/"jobs.json",rows)
    write(directory/"summary.json",summary)
    print("EMPLOYER_SCAN "+json.dumps({k:v for k,v in summary.items() if k!="requests"},ensure_ascii=True),flush=True)
    return summary


def validate_cn_post_probe(data):
    if set(data)!={"request_id","mode","providers"}:
        raise ValueError("invalid fixed POST search schema")
    if not isinstance(data["request_id"],str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",data["request_id"]):
        raise ValueError("invalid request id")
    providers=data["providers"]
    if not isinstance(providers,list) or not 1<=len(providers)<=2:
        raise ValueError("one or two search providers required")
    if any(not isinstance(p,str) or p not in ("netease","bytedance") for p in providers) or len(set(providers))!=len(providers):
        raise ValueError("unsupported or duplicate provider")
    return data


def cn_post_spec(provider):
    # These are fixed public search operations, not application forms.
    if provider=="netease":
        return ("https://hr.163.com/api/hr163/position/queryPage",
                {"currentPage":1,"pageSize":5,"keyword":""})
    if provider=="bytedance":
        return ("https://jobs.bytedance.com/api/v1/search/job/posts",
                {"keyword":"","limit":5,"offset":0,"job_category_id_list":[],
                 "location_code_list":[],"subject_id_list":[],"recruitment_id_list":[],
                 "portal_type":2,"job_function_id_list":[],"portal_entrance":1})
    raise ValueError("unsupported search provider")


class NoPostRedirect(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        return None


def parse_cn_post_probe(provider,raw):
    data=json.loads(raw)
    if not isinstance(data,dict) or not isinstance(data.get("data"),dict):
        raise ValueError("missing search data")
    body=data["data"]
    if provider=="netease":
        if data.get("code")!=200:
            raise ValueError("NetEase application-level search error")
        rows=body.get("list")
        total=body.get("total")
    elif provider=="bytedance":
        if data.get("code",0)!=0:
            raise ValueError("ByteDance application-level search error")
        rows=body.get("job_post_list")
        total=body.get("count")
    else:
        raise ValueError("unsupported search provider")
    if not isinstance(rows,list) or len(rows)>5 or any(not isinstance(r,dict) for r in rows):
        raise ValueError("invalid or oversized search rows")
    if total is not None and (type(total) is not int or total<len(rows)):
        raise ValueError("invalid reported total")
    return {"returned_rows":len(rows),"reported_total":total,
            "observed_row_fields":sorted({key for row in rows for key in row}),
            "scope":"one unfiltered public search page; CN location and role identity not verified"}


def fetch_cn_post_probe(provider,proxy):
    url,body=cn_post_spec(provider)
    public_url(url)
    encoded=json.dumps(body,separators=(",",":")).encode()
    obs={"provider":provider,"method":"FIXED_PUBLIC_SEARCH_POST","requested_url":url,
         "requested_at":now(),"request_body":body}
    raw=None
    try:
        opener=build_opener(ProxyHandler({"https":proxy}),NoPostRedirect)
        req=Request(url,data=encoded,method="POST",headers={"User-Agent":"PublicJobReader/1.0",
                    "Accept":"application/json","Content-Type":"application/json",
                    "Cache-Control":"no-cache","Pragma":"no-cache"})
        with opener.open(req,timeout=18) as res:
            obs.update(http_status=res.status,final_url=res.geturl(),received_at=now(),
                       headers={k:res.headers.get(k) for k in ("Date","Content-Type","Retry-After")})
            if res.geturl()!=url:
                raise ValueError("unexpected search endpoint redirect")
            raw=res.read(MAX_RAW+1)
        if len(raw)>MAX_RAW:
            raw=None
            raise ValueError("response exceeds size bound")
        obs.update(raw_bytes=len(raw),raw_sha256=hashlib.sha256(raw).hexdigest())
        if "json" not in (obs["headers"].get("Content-Type") or ""):
            raise ValueError("unexpected search content type")
        obs.update(parse_cn_post_probe(provider,raw),status="SEARCH_SCHEMA_OBSERVED")
    except HTTPError as e:
        obs.update(http_status=e.code,status="ACCESS_RESTRICTED" if e.code in BLOCK_CODES else "HTTP_ERROR",
                   error=str(e),retry_after=e.headers.get("Retry-After"))
    except (ValueError,TypeError,OverflowError,UnicodeError) as e:
        obs.update(status="SEARCH_SCHEMA_UNVERIFIED",error=str(e)[:250])
    except Exception as e:
        obs.update(status="NETWORK_ERROR",error=type(e).__name__+": "+str(e)[:250])
    return obs,raw


def run_cn_post_probe(data,directory,proxy):
    results=[]
    for provider in data["providers"]:
        obs,raw=fetch_cn_post_probe(provider,proxy)
        if raw is not None:
            (directory/(provider+".raw")).write_bytes(raw)
        write(directory/(provider+".json"),obs)
        results.append(obs)
        print("CN_POST_PROBE "+json.dumps(obs,ensure_ascii=True),flush=True)
    write(directory/"summary.json",{"request_id":data["request_id"],"completed_at":now(),"results":results,
          "semantics":"Fixed anonymous public search probes only; no arbitrary POST, application or publication."})
    return 0 if all(r["status"]=="SEARCH_SCHEMA_OBSERVED" for r in results) else 1


def fetch_http(target,proxy):
    obs={"method":"HTTP","requested_url":target["url"],"requested_at":now()}
    try:
        opener=build_opener(ProxyHandler({"https":proxy}),PublicRedirect)
        req=Request(target["url"],headers={"User-Agent":"PublicJobReader/1.0","Accept":"text/html,application/json,application/rss+xml","Cache-Control":"no-cache","Pragma":"no-cache"})
        with opener.open(req,timeout=18) as res:
            obs.update(http_status=res.status,final_url=res.geturl(),received_at=now(),
                       headers={k:res.headers.get(k) for k in ("Date","Age","Cache-Control","Content-Type","ETag","X-Cache","Retry-After")})
            public_url(res.geturl())
            raw=res.read(MAX_RAW+1)
        if len(raw)>MAX_RAW:
            raise ValueError("response exceeds size bound")
        obs["raw_sha256"]=hashlib.sha256(raw).hexdigest()
        obs["raw_bytes"]=len(raw)
        ct=obs["headers"].get("Content-Type") or ""
        if "html" in ct:
            parser=TextPage(obs["final_url"])
            parser.feed(raw.decode("utf-8","replace"))
            obs.update(parser.result())
        elif "application/rss+xml" in ct and target["kind"]=="listing":
            try:
                rows=teamtailor_rss(raw,obs["final_url"])
            except (ValueError,ET.ParseError) as exc:
                obs.update(status="RSS_PARSE_ERROR",text="",error=str(exc)[:250])
                return obs,raw
            obs.update(status="RSS_LISTING_RETRIEVED",text=json.dumps(rows,ensure_ascii=False),
                       rss_rows=len(rows),rss_scope="one page, completeness unverified")
            return obs,raw
        elif "json" in ct and employer_endpoint(target["url"]):
            try:
                if obs["final_url"] != target["url"]:
                    raise ValueError("unexpected employer API redirect")
                evidence=employer_json(raw,obs["final_url"])
            except (ValueError,TypeError,OverflowError) as exc:
                obs.update(status="EMPLOYER_JSON_PARSE_ERROR",text="",error=str(exc)[:250])
                return obs,raw
            obs.update(status="EMPLOYER_JSON_RETRIEVED",text=raw.decode("utf-8","replace"),
                       employer_kind=evidence["source_kind"],employer_reported_total=evidence["reported_total"],
                       employer_rows=len(evidence["rows"]),employer_evidence=evidence)
            return obs,raw
        elif "json" in ct or "text/plain" in ct:
            obs.update(title="",text=raw.decode("utf-8","replace"),links=[])
        else:
            obs.update(status="UNSUPPORTED_CONTENT_TYPE",text="")
            return obs,raw
        obs["status"]=assess(target,obs)
        return obs,raw
    except HTTPError as e:
        obs.update(http_status=e.code,received_at=now(),error=str(e),headers={"Retry-After":e.headers.get("Retry-After")})
    except Exception as e:
        obs.update(error=type(e).__name__+": "+str(e)[:250])
    obs["status"]=assess(target,obs)
    return obs,None

def render(target,browser,proxy):
    obs={"method":"PLAYWRIGHT","requested_url":target["url"],"requested_at":now()}
    context=browser.new_context(proxy={"server":proxy,"bypass":""},accept_downloads=False,service_workers="block")
    seen=[0]
    def gate(route):
        seen[0]+=1
        req=route.request
        try:
            public_url(req.url)
            allowed=seen[0]<=150 and req.method in ("GET","HEAD") and req.resource_type not in ("image","media","font")
        except ValueError:
            allowed=False
        if allowed:
            route.continue_()
        else:
            route.abort()
    context.route("**/*",gate)
    # Don't permit WebSocket communication or user interaction.
    context.route_web_socket("**/*",lambda ws:ws.close())
    page=context.new_page()
    try:
        response=page.goto(target["url"],wait_until="domcontentloaded",timeout=18000)
        obs.update(http_status=response.status if response else None,final_url=page.url,received_at=now())
        if obs["http_status"] not in BLOCK_CODES:
            # Bounded hydration; no clicks, logins, form submissions or challenge bypass.
            page.wait_for_timeout(2500)
        public_url(page.url)
        obs.update(final_url=page.url,title=page.title()[:300],
                   text=page.locator("body").inner_text(timeout=4000),
                   links=page.locator("a[href]").evaluate_all("""els=>els.slice(0,150).map(e=>({text:(e.innerText||'').trim().slice(0,250),url:e.href.slice(0,1800)})).filter(e=>e.text && /^(https:|mailto:)/.test(e.url))"""))
        obs["status"]=assess(target,obs)
        obs["apply_control_hint"]=bool(APPLY_RE.search(obs["text"][:MAX_TEXT]))
        return obs
    except Exception as e:
        obs.update(error=type(e).__name__+": "+str(e).splitlines()[0][:250],status="BROWSER_ERROR")
        return obs
    finally:
        obs["resource_requests"]=seen[0]
        context.close()

def compact(obs):
    return {k:v for k,v in obs.items() if k not in ("text","links","employer_evidence")}

def save(directory,index,target,observations,raw):
    best=observations[-1]
    # If fallback fails, keep the partial HTTP text as an alternative, not a success.
    text=best.get("text","")
    if not text and len(observations)>1:
        text=observations[0].get("text","")
    for o in observations:
        if len(o.get("text",""))>MAX_TEXT:
            o["text_truncated"]=True
            o["text"]=o["text"][:MAX_TEXT]
    if "employer_evidence" in best:
        write(directory/(f"{index:02d}.jobs.json"),best.pop("employer_evidence"))
    write(directory/(f"{index:02d}.page.json"),{"target":target,"observations":observations,"status":best["status"],
         "note":"Source observation only. No eligibility, current vacancy, or submission verdict."})
    (directory/(f"{index:02d}.txt")).write_text(text[:MAX_TEXT],encoding="utf-8")
    if raw is not None:
        (directory/(f"{index:02d}.raw")).write_bytes(raw)
    return {"target":target,"status":best["status"],"text_chars":len(best.get("text","")),"observations":[compact(o) for o in observations]}

def self_test():
    from unittest.mock import patch
    t={"url":"https://example.org/jobs/123","kind":"role","expected_title":"AI Engineer"}
    assert validate({"request_id":"test","targets":[t]})
    for u in ("http://example.org","https://127.0.0.1/","https://localhost/","https://foo.internal/","https://user:pw@example.org/","https://example.org/?token=abc","https://example.org:444/"):
        try:
            public_url(u)
        except ValueError:
            pass
        else:
            raise AssertionError("unsafe URL accepted")
    with patch("socket.getaddrinfo",return_value=[(2,1,6,"",("169.254.169.254",443))]):
        try:
            public_addresses("example.org")
        except ValueError:
            pass
        else:
            raise AssertionError("nonpublic address accepted")
    p=TextPage(t["url"])
    p.feed("<title>AI Engineer</title><script>hidden_secret</script><p>Responsibilities: "+("LLM research. "*40)+"</p><a href='/apply'>Apply</a>")
    o=p.result();o["http_status"]=200
    assert "hidden_secret" not in o["text"] and o["links"][0]["url"]=="https://example.org/apply"
    assert assess(t,o)=="TEXT_RETRIEVED"
    assert assess(t,{"http_status":429,"text":"Responsibilities"})=="ACCESS_RESTRICTED"
    assert assess(t,{"http_status":200,"text":"Loading..."})=="INCOMPLETE_TEXT"
    assert assess(t,{"http_status":200,"text":"This position is no longer available"})=="EXPLICIT_CLOSURE_SIGNAL"
    assert assess(t,{"http_status":200,"text":"Qualifications: "+("Python "*100)})=="INCOMPLETE_TEXT"
    print("PASS: public URL/DNS guard, HTML parsing, role evidence, restriction and shell classification")

def browser_test():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b=p.chromium.launch(headless=True)
        page=b.new_page()
        page.set_content("<body><script>document.body.innerHTML='<h1>AI Engineer</h1><p>Responsibilities: LLM research</p>'</script></body>")
        assert page.locator("h1").inner_text()=="AI Engineer"
        assert "LLM research" in page.locator("body").inner_text()
        b.close()
    print("PASS: Chromium renders dynamic DOM")

def browser_required(data):
    """Only the two validated structured API modes avoid browser dependencies."""
    return validate(data).get("mode") not in ("employer_scan","cn_post_probe")


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--request",type=Path)
    ap.add_argument("--out",type=Path)
    ap.add_argument("--self-test",action="store_true")
    ap.add_argument("--browser-test",action="store_true")
    ap.add_argument("--browser-requirement",action="store_true")
    a=ap.parse_args()
    if a.self_test:
        self_test();return 0
    if a.browser_test:
        browser_test();return 0
    if a.browser_requirement:
        if not a.request:
            ap.error("--request required")
        data=json.loads(a.request.read_text(encoding="utf-8"))
        print("browser_required="+str(browser_required(data)).lower())
        return 0
    if not a.request or not a.out:
        ap.error("--request and --out required")
    data=validate(json.loads(a.request.read_text(encoding="utf-8")))
    a.out.mkdir(parents=True,exist_ok=False)
    server=Proxy(("127.0.0.1",0),Tunnel)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    proxy=f"http://127.0.0.1:{server.server_address[1]}"
    if data.get("mode")=="cn_post_probe":
        try:
            return run_cn_post_probe(data,a.out,proxy)
        finally:
            server.shutdown();server.server_close()
    if data.get("mode")=="employer_scan":
        try:
            scans=[scan_employer(source,a.out/source["provider"],proxy) for source in data["sources"]]
        finally:
            server.shutdown();server.server_close()
        write(a.out/"summary.json",{"request_id":data["request_id"],"completed_at":now(),"scans":scans,
              "semantics":"Read-only bounded employer evidence; no production writes or application verdict."})
        return 0 if all(r["status"] in ("CAPPED","REPORTED_TOTAL_MATCHED") and not r["detail_failures"] for r in scans) else 1
    results=[]
    blocked=set()
    from playwright.sync_api import sync_playwright
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(headless=True,proxy={"server":proxy},args=["--disable-quic","--force-webrtc-ip-handling-policy=disable_non_proxied_udp","--proxy-bypass-list=<-loopback>"])
            try:
                for i,t in enumerate(data["targets"],1):
                    host=public_url(t["url"]).hostname
                    if host in blocked:
                        obs={"method":"NONE","status":"DEFERRED_HOST_RESTRICTION","requested_url":t["url"]}
                        result=save(a.out,i,t,[obs],None)
                    else:
                        obs,raw=fetch_http(t,proxy)
                        observations=[obs]
                        # Fall back only for ordinary successful but incomplete HTML, not access restrictions.
                        if obs["status"] in ("INCOMPLETE_TEXT","TEXT_IDENTITY_UNCONFIRMED"):
                            observations.append(render(t,browser,proxy))
                        if any(o["status"]=="ACCESS_RESTRICTED" for o in observations):
                            blocked.add(host)
                        result=save(a.out,i,t,observations,raw)
                    results.append(result)
                    print("WEB_EVIDENCE "+json.dumps(result,ensure_ascii=True),flush=True)
            finally:
                browser.close()
    finally:
        server.shutdown();server.server_close()
    write(a.out/"summary.json",{"request_id":data["request_id"],"completed_at":now(),"results":results,
        "semantics":"Public HTTP/browser evidence; no origin freshness guarantee or application eligibility. No credentials, POST, clicks or CAPTCHA bypass."})
    return 0 if all(x["status"] in ("TEXT_RETRIEVED","RSS_LISTING_RETRIEVED","EMPLOYER_JSON_RETRIEVED") for x in results) else 1

if __name__=="__main__":
    raise SystemExit(main())
