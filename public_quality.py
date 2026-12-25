#!/usr/bin/env python3
"""Read-only, profile-agnostic clean projection of existing public observations."""
from __future__ import annotations
import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
import hashlib
import json
import re
import time
from urllib.parse import urlsplit
from application_probe import identity
from hydrate_cn_jobpro_jd import official_url
from candidate_snapshot import _atomic_write_text
from role_tags import tag_role
from feed_pages import iter_events

MARKETS = {"SG","CN","MY"}
JD_MAX_AGE = timedelta(hours=24)
# Hourly ingestion: three missed hourly cycles indicate a stale snapshot.
FREEHIRE_MAX_AGE = timedelta(hours=3)
class Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts=[]; self.hidden=0
    def handle_starttag(self,tag,attrs):
        if tag in {"script","style"}: self.hidden+=1
    def handle_endtag(self,tag):
        if tag in {"script","style"}: self.hidden=max(0,self.hidden-1)
    def handle_data(self,data):
        if not self.hidden: self.parts.append(data)

def clean_text(value):
    if isinstance(value,list): value="; ".join(str(x) for x in value)
    parser=Text()
    parser.feed(str(value or ""))
    parser.close()
    return " ".join(" ".join(parser.parts).split())

def timestamp(value):
    try:
        dt=datetime.fromisoformat(str(value).replace("Z","+00:00"))
        return dt if dt.tzinfo else None
    except (ValueError,TypeError): return None

def fresh(value,now):
    dt=timestamp(value)
    return dt is not None and timedelta(0)<=now-dt<=JD_MAX_AGE

def additional_ats_identity(parsed):
    """Exact public role URLs observed in Workable and Teamtailor source feeds.

    Shortcodes are global within apply.workable.com. Teamtailor numeric
    role IDs are scoped to the observed board host. Never infer identity
    from an aggregator's unverified provider hint.
    """
    if parsed.fragment:
        return None
    if parsed.hostname == "apply.workable.com":
        match = re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)?j/([A-Za-z0-9]{10})(?:/apply)?/?", parsed.path)
        if match:
            return ("workable", match[1].upper())
    if re.fullmatch(r"[a-z0-9-]+\.teamtailor\.com", parsed.hostname or ""):
        match = re.fullmatch(r"/jobs/([0-9]+)(?:-[^/]+)?/?", parsed.path)
        if match:
            return (parsed.hostname, match[1])
    return None


def role_identity(row):
    url=row.get("url") or row.get("source_url") or row.get("freehire_url") or ""
    try:
        p=urlsplit(url)
        if p.scheme!="https" or not p.hostname or p.username or p.password or p.port not in (None,443): return None
        exact=identity(url) or additional_ats_identity(p)
    except (TypeError,ValueError,AttributeError): return None
    if exact: return ("exact",*exact)
    if p.hostname in {"freehire.me","www.freehire.me"}:
        m=re.fullmatch(r"/(?:api/v1/go|jobs)/([a-zA-Z0-9_-]+)",p.path.rstrip("/"))
        if m: return ("freehire",m[1].lower())
    # Unknown sites may use query/fragment as identity. Do not strip them.
    return ("literal",url)

def legacy_location_markets(value):
    """Frozen pre-#82 routing rules, solely for fingerprint compatibility."""
    text=clean_text(value)
    result=[]
    for market,pattern in (
      ("SG",r"\bSingapore\b|新加坡"),
      ("MY",r"\b(?:Malaysia|Kuala Lumpur|Penang|Selangor|Johor|Cyberjaya|Putrajaya)\b|马来西亚|吉隆坡|槟城"),
      ("CN",r"\b(?:China|Beijing|Shanghai|Shenzhen|Guangzhou|Hangzhou|Chengdu|Nanjing|Suzhou|Wuhan|Xi.an|Chongqing|Tianjin|Ningbo|Xiamen|Fuzhou|Hefei)\b|中国大陆|中国|北京|上海|深圳|广州|杭州|成都|南京|苏州|武汉|西安|重庆|天津|宁波|厦门|福州|合肥")):
        if re.search(pattern,text,re.I): result.append(market)
    return result

def location_markets(value, source_url=""):
    text=clean_text(value)
    result=set(legacy_location_markets(value))
    for market,pattern in (
      ("MY",r"\b(?:Petaling Jaya|Kelantan|Malacca|Melaka|Sarawak|Kuching)\b|八打灵再也|吉兰丹|马六甲|砂拉越|古晋"),
      ("CN",r"\b(?:Wuxi|Jiangsu)\b|无锡|江苏")):
        if re.search(pattern,text,re.I): result.add(market)
    if not result and urlsplit(source_url).hostname == "sg.jobstreet.com":
        if re.fullmatch(r"(?:[A-Za-z][A-Za-z .'\-]*,\s*)?(?:Central|West|East|North|North-East) Region(?: \(City Area\))?", text, re.I):
            result.add("SG")
    return [market for market in ("SG","MY","CN") if market in result]

def norm(value):
    return re.sub(r"[^\w]+","",clean_text(value).casefold())

def review_title(value):
    # Remove only explicitly recognized scheduling suffixes. Never remove
    # seniority, language, specialization or requisition identifiers.
    return norm(re.sub(r"\s*\((?:Singapore Time|US Pacific Time)\)\s*$", "", clean_text(value), flags=re.I))

def jd_shingles(text):
    tokens=re.findall(r"[a-z0-9]+|[\u3400-\u9fff]", text.casefold())
    return {tuple(tokens[i:i+4]) for i in range(len(tokens)-3)}

def duplicate_review(jobs, bodies):
    """Cross-source content overlap is a review signal, never identity."""
    buckets={}
    pairs=[]
    for job in jobs:
        job["duplicate_review"]=[]
        body=bodies.get(job["id"],"")
        grams=jd_shingles(body)
        if (job["identity_conflict"] or not job["company"] or not job["location_markets"]
                or len(grams)<100):
            continue
        buckets.setdefault(review_title(job["title"]),[]).append((job,grams))
    for candidates in buckets.values():
        for i,(a,ga) in enumerate(candidates):
            for b,gb in candidates[i+1:]:
                if norm(a["company"])==norm(b["company"]):
                    continue
                if not set(a["location_markets"]) & set(b["location_markets"]):
                    continue
                shared=len(ga & gb)
                overlap=shared/min(len(ga),len(gb))
                # Require substantial distinctive shared wording, not merely
                # identical titles or a short generic company introduction.
                if shared<50 or overlap<0.28:
                    continue
                evidence={"status":"POSSIBLE_DUPLICATE_REVIEW",
                          "method":"same_normalized_title_market_and_jd_4gram_containment",
                          "shared_4grams":shared,"containment":round(overlap,4)}
                for left,right in ((a,b),(b,a)):
                    left["duplicate_review"].append({**evidence,"other_id":right["id"],
                        "other_company":right["company"],"other_url":right["url"],
                        "other_title":right["title"]})
                pairs.append({"ids":sorted([a["id"],b["id"]]),**evidence})
    for job in jobs:
        job["duplicate_review"].sort(key=lambda x:x["other_id"])
        if job["duplicate_review"]:
            job["content_fingerprint"]=hashlib.sha256(json.dumps(
                [job["content_fingerprint"],job["duplicate_review"]],
                ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    return sorted(pairs,key=lambda p:p["ids"])

def build(rows,now,probes=()):
    groups={}; invalid=[]; sources=Counter(); missing=Counter(); conflicts=[]
    route_index={}
    for probe in probes:
        key=role_identity(probe)
        checked=timestamp(probe.get("checked_at"))
        if not key or key[0]!="exact" or not checked or checked>now:
            continue
        k=(key,norm(probe.get("title")),probe.get("evidence_source"))
        if k not in route_index or timestamp(route_index[k]["checked_at"])<checked:
            route_index[k]=probe
    for row in rows:
        key=role_identity(row)
        if not key or not clean_text(row.get("title")):
            invalid.append({"source":row.get("source"),"source_file":row.get("source_file"),"title":row.get("title"),"url":row.get("url") or row.get("source_url"),"reason":"MISSING_TITLE" if not clean_text(row.get("title")) else "INVALID_URL"}); continue
        sources[row.get("source","unknown")]+=1
        groups.setdefault(key,[]).append(row)
    jobs=[]; bodies={}
    for key,items in groups.items():
        # The strongest first-party observation supplies display fields, not eligibility.
        items.sort(key=lambda x: (x.get("source") in {"official-ats","jobpro-detail","jobpro-list"},
                    bool(x.get("company")),bool(x.get("location"))),reverse=True)
        primary=items[0]
        titles={norm(x.get("title")) for x in items if x.get("title")}
        conflict=len(titles)>1
        if conflict: conflicts.append({"identity":list(key),"titles":sorted({clean_text(x.get("title")) for x in items}),"sources":sorted({x.get("source","unknown") for x in items})})
        observations=[]
        for x in items:
            observations.append({k:x[k] for k in ("source","source_file","provider_source","external_id","market","url","source_url",
                "key","job_id","event_seq","observed_at","discovery_freshness","source_run_status","jd_kind","jd_checked_at","jd_ref","retained_jd_ref","posted_at","salary","salary_summary","salary_components","experience","education","employment_type","recruit_label","apply_url","location","company","title","matched_markets","countries","work_mode","source_credit") if x.get(k) is not None})
        markets=sorted({m for x in items for m in [x.get("market"), *(x.get("matched_markets") or [])] if m in MARKETS})
        locations=sorted({clean_text(x.get("location")) for x in items if clean_text(x.get("location"))})
        loc_markets=sorted({m for x in items for m in location_markets(x.get("location"),
                           x.get("url") or x.get("source_url") or x.get("freehire_url") or "")})
        full=[x for x in items if x.get("jd_kind")=="full_jd" and x.get("jd_ref") and fresh(x.get("jd_checked_at"),now) and x.get("discovery_freshness")!="RETAINED_UNVERIFIED"]
        jd=max(full,key=lambda x:timestamp(x["jd_checked_at"])) if full and not conflict else None
        routes=[]
        if not conflict:
            for evidence_source in ("api","browser"):
                p=route_index.get((key,norm(primary.get("title")),evidence_source))
                if p:
                    routes.append({"source":evidence_source,"status":p.get("status"),"checked_at":p["checked_at"],"fresh":fresh(p["checked_at"],now),"apply_url":p.get("apply_url_observed") or p.get("apply_url"),"title_match":p.get("title_match")})
        job={"id":"job:"+hashlib.sha256(json.dumps(key,ensure_ascii=False).encode()).hexdigest()[:24],
             "title":clean_text(primary.get("title")),"company":next((clean_text(x.get("company")) for x in items if clean_text(x.get("company"))),""),
             "url":primary.get("url") or primary.get("source_url") or primary.get("freehire_url"),
             "locations":locations,"observed_markets":markets,"location_markets":loc_markets,
             "location_status":"EXPLICIT_LOCATION_SIGNAL" if loc_markets else "UNRESOLVED",
             "identity_conflict":conflict,"identity_quality":"EXACT_ROLE" if key[0]=="exact" else ("AGGREGATOR_ID" if key[0]=="freehire" else "UNVERIFIED_URL"),"fresh_full_jd":bool(jd),"jd_ref":jd.get("jd_ref") if jd else None,
             "jd_checked_at":jd.get("jd_checked_at") if jd else None,
             "excerpt":clean_text(primary.get("excerpt"))[:600],
             "observations":observations,"application_evidence":routes}
        # Choose one attributable text observation; never blend conflicting titles.
        # Full/retained first-party text beats unverified API and excerpts.
        tag_rows=[x for x in items if norm(x.get("title"))==norm(primary.get("title"))]
        def provider_tags(row):
            tags=row.get("provider_role_tags")
            if (row.get("source")=="freehire" and isinstance(tags,dict)
                    and tags.get("text_evidence_grade")=="THIRD_PARTY_TEXT"):
                return tags
            return None
        tag_source=max(tag_rows,key=lambda x:(
            {"FIRST_PARTY_FULL":4,"FIRST_PARTY_RETAINED":3,"FIRST_PARTY_PARTIAL":2,"THIRD_PARTY_TEXT":1,"EXCERPT":0}.get(
                x.get("_tag_grade") or ("THIRD_PARTY_TEXT" if provider_tags(x) else None),-1),
            len(str(x.get("_tag_text") or ""))))
        tag_text=clean_text(tag_source.get("_tag_text") or tag_source.get("excerpt"))
        grade=tag_source.get("_tag_grade") or ("EXCERPT" if tag_text else "TITLE_ONLY")
        saved_tags=provider_tags(tag_source)
        # Compact evidence is not a full body for similarity or JD verification.
        if not saved_tags and grade in {"FIRST_PARTY_FULL","FIRST_PARTY_RETAINED","THIRD_PARTY_TEXT"} and len(tag_text)>=500:
            bodies[job["id"]]=tag_text
        job["role_tags"]=dict(saved_tags) if saved_tags else tag_role(job["title"],tag_text,grade,tag_source)
        job["role_tags"]["source_file"]=(tag_source.get("retained_jd_ref") or {}).get("path") or tag_source.get("source_file")
        job["role_tags"]["retained_jd_ref"]=tag_source.get("retained_jd_ref")
        job["role_tags"]["source"]=tag_source.get("source")
        job["role_tags"]["source_checked_at"]=tag_source.get("jd_checked_at") or tag_source.get("observed_at")
        job["role_tags"]["identity_conflict"]=conflict
        # Digest substantive evidence, not run time or mutable shard number.
        fingerprint_payload={"title":job["title"],"company":job["company"],"locations":locations,"markets":markets,"conflict":conflict,"jd":((jd or {}).get("jd_ref") or {}).get("sha256") if jd and isinstance(jd.get("jd_ref"),dict) else bool(jd),"source_states":sorted({(str(x.get("source")),str(x.get("source_run_status")),str(x.get("discovery_freshness"))) for x in items}),"routes":[(p["source"],p["status"],p["fresh"]) for p in routes],"role_tags":{k:v for k,v in job["role_tags"].items() if k!="source_checked_at"},"metadata":sorted({json.dumps({k:x.get(k) for k in ("salary","salary_summary","salary_components","employment_type","experience","education","posted_at","recruit_label")},ensure_ascii=False,sort_keys=True) for x in items})}
        # Preserve existing digests for roles whose routing is unchanged from
        # the pre-#82 baseline. Only materially different routes get a new key.
        legacy_markets=sorted({m for location in locations for m in legacy_location_markets(location)})
        if loc_markets != legacy_markets:
            fingerprint_payload["location_markets"]=loc_markets
        job["content_fingerprint"]=hashlib.sha256(json.dumps(fingerprint_payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        for field in ("company","locations","location_markets"):
            if not job[field]: missing[field]+=1
        jobs.append(job)
    review_pairs=duplicate_review(jobs,bodies)
    jobs.sort(key=lambda j:(not j["identity_conflict"],j["role_tags"]["ai_depth"] in {"MODEL_RESEARCH_OR_EVALUATION","AI_SYSTEM_DEVELOPMENT"},j["fresh_full_jd"],max((o.get("event_seq") or 0 for o in j["observations"]),default=0),j["id"]),reverse=True)
    valid=len(rows)-len(invalid)
    tag_counts={field:dict(Counter(j["role_tags"][field] for j in jobs)) for field in ("role_family","ai_depth","seniority","degree","employment","text_evidence_grade")}
    return jobs,{"input_observations":len(rows),"valid_observations":valid,"invalid_observations":len(invalid),"invalid_details":invalid,"conflict_details":conflicts,
        "unique_roles":len(jobs),"possible_duplicate_pairs":len(review_pairs),"possible_duplicate_roles":sum(bool(j["duplicate_review"]) for j in jobs),"duplicate_observations":valid-len(jobs),"identity_conflicts":sum(j["identity_conflict"] for j in jobs),
        "fresh_full_jd":sum(j["fresh_full_jd"] for j in jobs),"unverified_url_roles":sum(j["identity_quality"]=="UNVERIFIED_URL" for j in jobs),"fresh_api_evidence":sum(any(p["source"]=="api" and p["fresh"] for p in j["application_evidence"]) for j in jobs),"fresh_browser_evidence":sum(any(p["source"]=="browser" and p["fresh"] for p in j["application_evidence"]) for j in jobs),"missing_fields":dict(missing),"source_observations":dict(sources),"role_tag_counts":tag_counts}

def recover_freehire_events(root, after, through):
    """Recover original scored evidence, never re-score legacy compact events."""
    audit={"status":"NOT_SCANNED","events_without_evidence":0,
           "recovered_rows":0,"invalid_evidence_rows":0,"events_with_empty_evidence":0}
    if through is None or (after is not None and after>=through):
        return [],audit
    latest={}
    try:
        for event in iter_events(root):
            if not isinstance(event,dict): raise ValueError("invalid event")
            observed=timestamp(event.get("detected_at"))
            seq=event.get("seq")
            key=event.get("identity")
            if (observed is None or observed>through or
                (after is not None and observed<=after) or
                type(seq) is not int or not isinstance(key,str) or not key or
                event.get("kind") not in {"NEW","CHANGED"}):
                continue
            if key not in latest or seq>latest[key]["seq"]:
                latest[key]=event
    except (OSError,ValueError,TypeError,KeyError) as exc:
        audit["status"]="UNAVAILABLE:"+type(exc).__name__
        return [],audit
    audit["status"]="SCANNED_RETAINED_LOG"
    audit["latest_event_identities"]=len(latest)
    recovered=[]
    for event in sorted(latest.values(),key=lambda e:e["seq"],reverse=True):
        # Include the current batch in supersession, but not in recovery.
        if timestamp(event.get("detected_at"))>=through: continue
        evidence=event.get("candidate_rows")
        if not isinstance(evidence,list):
            audit["events_without_evidence"]+=1
            continue
        if not evidence:
            audit["events_with_empty_evidence"]+=1
        for row in evidence:
            if (not isinstance(row,dict) or row.get("event_seq")!=event["seq"] or
                (event.get("public_slug") and row.get("public_slug")!=event["public_slug"]) or
                not row.get("title") or not role_identity(row)):
                audit["invalid_evidence_rows"]+=1
                continue
            recovered.append((row,event["detected_at"]))
    return recovered,audit


def collect(root, now=None):
    now = now or datetime.now(timezone.utc)
    rows=[]; health={}; cache={}; run_health={}; probes=[]
    def read(rel):
        if rel in cache: return cache[rel]
        try:
            d=json.loads((root/rel).read_text())
            if not isinstance(d,dict): raise ValueError("not object")
            health[rel]="FILE_READ"
            cache[rel]=d
            return d
        except (OSError,ValueError,TypeError) as exc:
            health[rel]="UNAVAILABLE:"+type(exc).__name__
            cache[rel]={}
            return {}
    def add(raw,source,rel,**fields):
        if isinstance(raw,dict):
            # FreeHire is the observation channel; its upstream platform and
            # external ID are attributed hints, not verified canonical identity.
            if source=="freehire" and raw.get("source"):
                fields["provider_source"]=raw["source"]
            rows.append({**raw,**fields,"source":source,"source_file":rel})
    ats_health=read("feed/ats/health.json"); api_health=read("feed/market-api/health.json"); cn_health=read("feed/cn-native/health.json")
    run_health["ats"]={k:{"status":v.get("status"),"rows_read":v.get("rows_read")} for k,v in ats_health.get("boards",{}).items() if isinstance(v,dict)}
    run_health["market_api"]={m:{k:{f:v.get(f) for f in ("status","successful_pages","accepted_exact_urls")} for k,v in api_health.get(m,{}).items() if isinstance(v,dict)} for m in sorted(MARKETS)}
    run_health["cn_native"]=cn_health
    # DevGlobal is a supplementary aggregator, never employer-authored JD or apply proof.
    devglobal_health=read("feed/devglobal/health.json")
    run_health["devglobal"]=devglobal_health
    for market in ("SG","MY","CN"):
        rel=f"feed/devglobal/devglobal-{market.lower()}-candidates.json"; d=read(rel)
        report=devglobal_health.get(market,{})
        if d.get("market")!=market: continue
        observed=timestamp(d.get("observed_at"))
        checked=timestamp(report.get("observed_at"))
        current=(observed is not None and checked is not None and observed==checked
                 and bool(report.get("pages")) and fresh(d.get("observed_at"),now))
        freshness="OBSERVED_THIS_RUN" if current else "RETAINED_UNVERIFIED"
        for x in d.get("items",[]):
            if not isinstance(x,dict) or x.get("market")!=market: continue
            uid=str(x.get("source_id") or "")
            if not uid.isdigit() or x.get("url")!="https://devglobaljobs.com/jobs/detail/"+uid: continue
            add(x,"devglobal",rel,market=market,job_id=uid,observed_at=d.get("observed_at"),
                source_credit=d.get("source_credit"),source_run_status=report.get("coverage","UNKNOWN"),
                discovery_freshness=freshness,jd_kind="listing_only")
    # Delta is only the latest ingestion batch, not the current job universe.
    # Retain full-scan leads for recovery without implying that they are open.
    def freehire_rows(snapshot):
        return (x for x in [*snapshot.get("candidates",[]), *snapshot.get("unassigned_candidates",[])]
                if isinstance(x,dict))

    def freehire_keys(row):
        keys=set()
        slug=str(row.get("public_slug") or "").strip().lower()
        if slug: keys.add(("freehire-slug",slug))
        key=role_identity(row)
        if key: keys.add(key)
        return keys

    rel="feed/candidates.json"; d=read(rel)
    ingestion=read("health.json")
    last_success=timestamp(ingestion.get("last_success"))
    generated=timestamp(d.get("generated_at"))
    alignment=("UNKNOWN" if last_success is None or generated is None else
               "MATCHED" if last_success==generated else "MISMATCH")
    age=now-last_success if last_success is not None else None
    recency=("UNKNOWN" if age is None or age<timedelta(0) else
             "RECENT" if age<=FREEHIRE_MAX_AGE else "STALE")
    windows=ingestion.get("scan_windows")
    windows=windows if isinstance(windows,list) else []
    reported=ingestion.get("coverage_status")
    coverage="UNKNOWN"
    if windows and all(isinstance(w,dict) for w in windows):
        if reported=="REPORTED_WINDOWS_COMPLETE" and all(w.get("status")=="REPORTED_WINDOW_COMPLETE" for w in windows):
            coverage=reported
        elif reported=="PARTIAL_OR_UNSTABLE" or any(w.get("status") in {"CAPPED","UNSTABLE","NOT_SCANNED"} for w in windows):
            coverage="PARTIAL_OR_UNSTABLE"
    run_health["freehire"]={
        "last_success":ingestion.get("last_success"),"mode":ingestion.get("mode"),
        "requested_mode":ingestion.get("requested_mode"),"mode_reason":ingestion.get("mode_reason"),
        "previous_success_gap_hours":ingestion.get("previous_success_gap_hours"),
        "coverage_status":coverage,"scan_windows":windows,
        "markets":ingestion.get("markets"),"candidate_generated_at":d.get("generated_at"),
        "snapshot_alignment":alignment,"ingestion_recency":recency,
        "recency_threshold_hours":3,
    }
    delta_freshness=("OBSERVED_THIS_RUN" if alignment=="MATCHED" and recency=="RECENT" else
                     "RETAINED_UNVERIFIED" if alignment=="MISMATCH" or recency=="STALE" else "UNKNOWN")
    delta_status=coverage if alignment=="MATCHED" else "UNKNOWN"
    delta_keys=set()
    for x in freehire_rows(d):
        delta_keys.update(freehire_keys(x))
        add(x,"freehire",rel,observed_at=d.get("generated_at"),excerpt=x.get("description_excerpt"),
            source_run_status=delta_status,discovery_freshness=delta_freshness)

    rel="feed/coldstart.json"; snapshot=read(rel)
    recovered,audit=recover_freehire_events(root,timestamp(snapshot.get("generated_at")),generated)
    # Process descending event sequence. Allow multiple market observations
    # from the same event, but suppress older exact-identity duplicates.
    recovered_keys={}
    for x,observed in recovered:
        keys=freehire_keys(x)
        seq=x["event_seq"]
        if keys & delta_keys or any(k in recovered_keys and recovered_keys[k]!=seq for k in keys):
            continue
        for key in keys: recovered_keys[key]=seq
        journal_path = "feed/events.jsonl" if (root/"feed/events.jsonl").exists() else "feed/index.json"
        add(x,"freehire",journal_path,observed_at=observed,
            excerpt=x.get("description_excerpt"),discovery_freshness="RETAINED_UNVERIFIED",
            source_run_status="EVENT_CANDIDATE_RECOVERY",jd_kind="listing_only")
        audit["recovered_rows"]+=1
    run_health["freehire"]["event_recovery"]=audit
    health["feed/events.jsonl"]=audit["status"]
    for x in freehire_rows(snapshot):
        if freehire_keys(x) & (delta_keys | recovered_keys.keys()):
            continue
        add(x,"freehire",rel,observed_at=snapshot.get("generated_at"),
            excerpt=x.get("description_excerpt"),discovery_freshness="RETAINED_UNVERIFIED",
            source_run_status="COLDSTART_RECOVERY",jd_kind="listing_only")
    jd_index=read("feed/ats/jd/index.json")
    index={(x.get("key"),x.get("url"),norm(x.get("title"))):x for x in jd_index.get("jobs",[]) if isinstance(x,dict)}
    jd_parts={}
    for market in sorted(MARKETS):
        rel=f"feed/ats/markets/{market}.json"; d=read(rel)
        for x in d.get("jobs",[]):
            meta=index.get((x.get("key"),x.get("url"),norm(x.get("title"))),{})
            part=meta.get("part","")
            valid_part=isinstance(part,str) and re.fullmatch(r"(?:SG|CN|MY)-[0-9]{3}\.json",part)
            body={}
            if valid_part and part.startswith(market+"-"):
                if part not in jd_parts:
                    jd_parts[part]={ (j.get("key"),j.get("url"),norm(j.get("title"))):j for j in read("feed/ats/jd/"+part).get("jobs",[]) if isinstance(j,dict)}
                body=jd_parts[part].get((x.get("key"),x.get("url"),norm(x.get("title"))),{})
            description=body.get("description_text")
            complete=(x.get("evidence")=="full_jd" and meta.get("description_truncated") is False
                and body.get("description_truncated") is False and isinstance(description,str) and len(description.strip())>=350)
            board=str(x.get("key","")).split("|")
            board_key=board[1]+":"+board[0] if len(board)>=3 else ""
            board_status=run_health["ats"].get(board_key,{}).get("status","UNKNOWN")
            add(x,"official-ats",rel,market=market,observed_at=x.get("source_checked_at"),source_run_status=board_status,
                discovery_freshness="RETAINED_UNVERIFIED" if board_status=="PAUSED_POLICY" else "UNKNOWN",
                jd_kind="full_jd" if complete else ("partial_jd" if x.get("evidence")=="full_jd" else x.get("evidence")),jd_checked_at=meta.get("checked_at"),
                jd_ref={"path":"feed/ats/jd/"+part,"key":x.get("key"),"sha256":hashlib.sha256(description.encode()).hexdigest()} if complete else None,
                excerpt=x.get("description_excerpt"),_tag_text=description if isinstance(description,str) else x.get("description_excerpt"),
                _tag_grade="FIRST_PARTY_FULL" if complete else "FIRST_PARTY_RETAINED" if x.get("evidence")=="retained_jd" and description else "FIRST_PARTY_PARTIAL" if description else "EXCERPT")
        rel=f"feed/market-api/{market}.json"; d=read(rel)
        for x in d.get("jobs",[]):
            provider=str(x.get("source","")).split(":")[0]
            add(x,"market-api",rel,market=market,source_run_status=run_health["market_api"].get(market,{}).get(provider,{}).get("status","UNKNOWN"),jd_kind="listing_only",excerpt=x.get("description_excerpt"),_tag_text=x.get("api_description_text") or x.get("description_excerpt"),_tag_grade="THIRD_PARTY_TEXT" if x.get("api_description_text") else "EXCERPT")
    rel="feed/sg-research/current.json"; d=read(rel)
    for group in d.get("sources",[]):
        for x in group.get("jobs",[]):
            add(x,"sg-research",rel,market="SG",company=group.get("source"),observed_at=d.get("observed_at"),jd_kind="listing_only",excerpt=x.get("page_text_excerpt"),_tag_text=x.get("page_text_excerpt"),_tag_grade="FIRST_PARTY_PARTIAL" if x.get("job_page_verified") else "EXCERPT")
    rel="feed/cn-native/liepin-raw.json"; d=read(rel)
    latest=cn_health.get("liepin",{})
    retained=(timestamp(cn_health.get("checked_at")) is not None and timestamp(d.get("generatedAt")) is not None and timestamp(cn_health["checked_at"])>timestamp(d["generatedAt"]) and latest.get("jobs")==0)
    for x in d.get("jobs",[]): add(x,"liepin",rel,market="CN",observed_at=d.get("generatedAt"),source_run_status=latest.get("status","UNKNOWN"),discovery_freshness="RETAINED_UNVERIFIED" if retained else "UNKNOWN",posted_at=x.get("date"),jd_kind="listing_only")
    rel="feed/cn-native/platform-public.json"; d=read(rel)
    for group in d.get("sources",[]):
        for x in group.get("jobs",[]): add(x,group.get("source","cn-platform"),rel,market="CN",observed_at=x.get("observed_at") or (d.get("run_at") if x.get("discovery_freshness")=="OBSERVED_THIS_RUN" else None),source_run_status=group.get("coverage"),jd_kind="listing_only")
    for name in ("ai","agent","llm","nlp","eval","backend","swe"):
        rel=f"feed/cn-native/jobpro-{name}.json"; d=read(rel)
        report=cn_health.get("jobpro",{}).get(name,{})
        retained=report.get("retained_previous") is True
        status=report.get("status") or ("COMPLETE" if d.get("ok") is True and not d.get("failed") else "PARTIAL_OR_UNKNOWN")
        for group in d.get("results",[]):
            company=group.get("company")
            for x in group.get("positions",[]):
                url=official_url(company,x)
                if url: add(x,"jobpro-list",rel,url=url,company=company,market="CN",job_id=str(x.get("post_id")),location=x.get("work_cities"),source_run_status=status,discovery_freshness="RETAINED_UNVERIFIED" if retained else "UNKNOWN",jd_kind="listing_only")
    rel="feed/cn-native/jobpro-jd.json"; d=read(rel)
    for x in d.get("jobs",[]):
        valid=x.get("full_jd_complete") is True and x.get("description_truncated") is False and bool(x.get("full_jd_text"))
        add(x,"jobpro-detail",rel,market="CN",company=x.get("company_key"),jd_kind="full_jd" if valid else "listing_only",
            jd_checked_at=x.get("checked_at"),jd_ref={"path":rel,"job_id":x.get("job_id"),"sha256":hashlib.sha256(x["full_jd_text"].encode()).hexdigest()} if valid else None,excerpt=x.get("description_text"),_tag_text=x.get("full_jd_text"),_tag_grade="FIRST_PARTY_FULL" if valid else "FIRST_PARTY_PARTIAL")
    # Recover prior exact official JD text for currently observed listings when
    # current detail refresh did not succeed. It remains retained, never fresh.
    rel="feed/cn-native/jobpro-jd-state.json"
    state=read(rel).get("records",{})
    current_details={(x.get("company"),str(x.get("job_id")),x.get("url"),norm(x.get("title"))) for x in rows if x.get("source")=="jobpro-detail"}
    current_listings={(x.get("company"),str(x.get("job_id")),x.get("url"),norm(x.get("title"))):x for x in rows if x.get("source")=="jobpro-list"}
    for key,listing in current_listings.items():
        if key in current_details: continue
        record=state.get(str(key[0])+"|"+key[1],{})
        e=record.get("evidence") or {}
        if (e.get("url")!=key[2] or norm(e.get("title"))!=key[3]
            or str(e.get("job_id"))!=key[1] or e.get("company_key")!=key[0]
            or e.get("full_jd_complete") is not True or e.get("description_truncated") is not False
            or not e.get("full_jd_text") or not timestamp(e.get("checked_at"))): continue
        # The current public row is still just a listing; old body helps
        # classification, never fresh JD or application evidence.
        listing["_tag_text"]=e["full_jd_text"]
        listing["_tag_grade"]="FIRST_PARTY_RETAINED"
        listing["jd_checked_at"]=e["checked_at"]
        listing["retained_jd_ref"]={"path":rel,"record_key":str(key[0])+"|"+key[1],"sha256":hashlib.sha256(e["full_jd_text"].encode()).hexdigest()}
    for kind,rel in (("api","feed/ats/api-liveness.json"),("browser","feed/ats/application-probes.json")):
        for item in read(rel).get("jobs",[]):
            if isinstance(item,dict): probes.append({**item,"evidence_source":kind})
    return rows,health,run_health,probes

REVIEW_PAGE_SIZE = 150
REVIEW_COLUMNS = ("id","fingerprint","detail_path","company","title","url","locations",
                  "location_markets","observed_markets","identity_quality","identity_conflict",
                  "role_family","ai_depth","text_evidence_grade","seniority","degree",
                  "experience_min_mentions","employment","work_location_or_authorization_restriction",
                  "fresh_full_jd","source_states","route_statuses","evidence_quotes","provider_identities",
                  "posted_at","first_seen")

def review_priority(row):
    """Evidence-first review ordering, never an exclusion or live/fit claim."""
    r = dict(zip(REVIEW_COLUMNS, row))
    lower_priority = (
        r["identity_conflict"]
        or r["seniority"] == "SENIOR_TITLE"
        or r["degree"] in {"PHD_REQUIRED_SIGNAL", "PHD_TITLE_SIGNAL"}
        or r["employment"] == "INTERNSHIP"
        or any(n >= 3 for n in r["experience_min_mentions"])
    )
    ai_evidence = r["ai_depth"] in {"AI_SYSTEM_DEVELOPMENT", "MODEL_RESEARCH_OR_EVALUATION"}
    recent_observation = any(state == "OBSERVED_THIS_RUN" for _, state in r["source_states"])
    verified_route = any(fresh and status in {"LIVE_FORM", "API_LISTED"}
                         for _, status, fresh in r["route_statuses"])
    return (
        bool(lower_priority),
        not ai_evidence,
        not verified_route,
        not recent_observation,
        r["identity_quality"] != "EXACT_ROLE",
        not r["fresh_full_jd"],
        r["seniority"] != "EARLY_CAREER_TITLE",
        r["id"],
    )

def write_review_index(jobs, base, snapshot_id):
    """Compact routing index, not an eligibility or liveness verdict.
    Explicit-location roles appear in their indicated markets. Unresolved roles
    remain discoverable in observed markets and a separate UNRESOLVED lane.
    Stable id + fingerprint are the cursor; detail_path is snapshot-local.
    """
    buckets = {market: [] for market in ("SG", "MY", "CN", "UNRESOLVED")}
    for i, job in enumerate(jobs):
        tags = job["role_tags"]
        locations = job["location_markets"]
        markets = locations or job["observed_markets"]
        posted_dates = sorted(
            o["posted_at"].strip()
            for o in job["observations"]
            if isinstance(o.get("posted_at"), str) and o["posted_at"].strip()
        )
        seen_dates = sorted(
            o["observed_at"].strip()
            for o in job["observations"]
            if isinstance(o.get("observed_at"), str) and o["observed_at"].strip()
        )
        row = [job["id"], job["content_fingerprint"], f"feed/clean/roles-{i//25:04d}.json",
               job["company"], job["title"], job["url"], job["locations"],
               locations, job["observed_markets"], job["identity_quality"], job["identity_conflict"],
               tags.get("role_family"), tags.get("ai_depth"), tags.get("text_evidence_grade"),
               tags.get("seniority"), tags.get("degree"), tags.get("experience_min_mentions", []),
               tags.get("employment"), tags.get("work_location_or_authorization_restriction"),
               job["fresh_full_jd"],
               sorted({(o.get("source", ""), o.get("discovery_freshness") or "UNKNOWN")
                       for o in job["observations"]}),
               [[e["source"],e["status"],e["fresh"]] for e in job["application_evidence"]],
               [[e["field"],e["quote"][:120]] for e in tags.get("evidence", [])
                if e["field"] in {"ai_depth","role_family"}][:3],
               sorted({(o["provider_source"], o["external_id"])
                       for o in job["observations"]
                       if o.get("source")=="freehire"
                       and isinstance(o.get("provider_source"),str) and o["provider_source"].strip()
                       and isinstance(o.get("external_id"),str) and o["external_id"].strip()}),
               posted_dates[-1] if posted_dates else None,
               seen_dates[0] if seen_dates else None]
        for market in markets:
            if market in MARKETS: buckets[market].append(row)
        if not locations: buckets["UNRESOLVED"].append(row)
    result = {}
    current = set()
    for market, rows in buckets.items():
        rows.sort(key=review_priority)
        pages = []
        for offset in range(0, len(rows), REVIEW_PAGE_SIZE):
            name = f"review-{market}-{offset//REVIEW_PAGE_SIZE:03d}.json"
            page = rows[offset:offset+REVIEW_PAGE_SIZE]
            payload = json.dumps({"version":1,"snapshot_id":snapshot_id,"market":market,
                                  "columns":REVIEW_COLUMNS,"rows":page},
                                 ensure_ascii=False,separators=(",",":"))+"\n"
            _atomic_write_text(base/name,payload)
            current.add(name)
            pages.append({"path":"feed/clean/"+name,"count":len(page),
                          "sha256":hashlib.sha256(payload.encode()).hexdigest()})
        result[market] = {"count":len(rows),"pages":pages}
    for file in base.glob("review-*.json"):
        if file.name not in current: file.unlink()
    return {"version":1,"snapshot_id":snapshot_id,"page_size":REVIEW_PAGE_SIZE,
            "markets":result,"ordering":"evidence-first early-career technical review; all rows retained", "scope":"Discovery routing only; unknown locations retained, no eligibility or liveness verdict. Compare stable ID and fingerprint across pinned snapshots."}

def main():
    p=argparse.ArgumentParser(); p.add_argument("--root",type=Path,default=Path(".")); args=p.parse_args()
    start=time.monotonic()
    rows,health,run_health,probes=collect(args.root)
    jobs,audit=build(rows,datetime.now(timezone.utc),probes)
    if not jobs: raise SystemExit("No valid observations; preserve prior clean projection")
    base=args.root/"feed/clean"; base.mkdir(parents=True,exist_ok=True)
    parts=[]
    for offset in range(0,len(jobs),25):
        subset=jobs[offset:offset+25]; name=f"roles-{offset//25:04d}.json"
        payload=json.dumps({"version":1,"jobs":subset},ensure_ascii=False,indent=2)+"\n"
        _atomic_write_text(base/name,payload)
        parts.append({"path":"feed/clean/"+name,"count":len(subset),"sha256":hashlib.sha256(payload.encode()).hexdigest()})
    for file in base.glob("roles-*.json"):
        if "feed/clean/"+file.name not in {p["path"] for p in parts}: file.unlink()
    audit.update({"version":1,"generated_at":datetime.now(timezone.utc).isoformat(),"file_reads":health,"source_run_health":run_health,"parts":parts,"snapshot_id":hashlib.sha256(json.dumps(parts,sort_keys=True).encode()).hexdigest(),"consumption":"Pin one repository commit for index and shards; dedupe on id + content_fingerprint, never use ordinal shard as a durable cursor.",
        "projection_seconds":round(time.monotonic()-start,3),"scope":"latest firehose delta + retained scored event recovery + coldstart recovery + available source snapshots; legacy event evidence may be absent, location signals not work authorization, JD references not live routes"})
    audit["review_index"] = write_review_index(jobs, base, audit["snapshot_id"])
    _atomic_write_text(base/"index.json",json.dumps(audit,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps({k:v for k,v in audit.items() if k not in {"file_reads","source_run_health","parts"}},ensure_ascii=False))
if __name__=="__main__": main()
