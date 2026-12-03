#!/usr/bin/env python3
"""Public ATS-first job discovery. No browser, credentials or private applicant data.

This produces a *discovery feed*, not eligibility decisions or applications.
All ATS boards must be explicitly configured with their verified career URLs.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import signal
import time
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen, build_opener, HTTPRedirectHandler
from teamtailor_feed import teamtailor_rss, MAX_RAW as RSS_MAX_RAW
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent
API_TIMEOUT = 20
MAX_PAGES = 100
DETAIL_SUCCESS_TTL = timedelta(hours=20)
DETAIL_FAILURE_TTL = timedelta(hours=4)
MAX_BOARD_SECONDS = 40  # bounded failure isolation on GitHub's Linux runner
USER_AGENT = "job-resources-ats-discovery/1.0 (public-job-board-feed; GitHub Actions)"
ALLOWED_ATS = {"greenhouse", "ashby", "lever", "smartrecruiters", "workday", "workable", "teamtailor"}
AI_TERMS = re.compile(
    r"\b(llm|nlp|rag|genai|agentic|agents?|mcp|retrieval|"
    r"machine learning|deep learning|artificial intelligence|"
    r"generative ai|ai engineer|ml engineer|mlops|ai platform|"
    r"ai safety|ai evaluation|language model|applied ai|"
    r"data scientist|research engineer)\b|大模型|智能体|机器学习|人工智能|检索|算法|模型评测",
    re.I,
)
TECH_TITLES = re.compile(
    r"\b(software|backend|back.end|full.stack|fullstack|research|"
    r"scientist|data scientist|applied scientist|algorithm|data engineer|"
    r"platform engineer|ai|ml|nlp|engineer)\b|开发|工程师|研究员|科学家|算法",
    re.I,
)
# This is a conservative pre-review gate, not an eligibility decision.
# Seniority, user history and work authorization are decided downstream.
NON_ENGINEERING_TITLE = re.compile(
    r"\b(ceo|chief executive|chief of staff|chief technology|"
    r"vice president|vp|director|head of|business unit head|"
    r"engineering manager|product manager|product owner|product lead|"
    r"recruiter|talent acquisition|account executive|sales|"
    r"business development|designer|design lead|marketing|operations manager|"
    r"intern|internship)\b",
    re.I,
)
# An AI product name does not mean the engineer builds AI.
CORE_AI_ENGINEERING_TITLE = re.compile(
    r"\b(ai|ml|llm|nlp|machine learning|data scientist|research|"
    r"agentic|agents?|rag|retrieval|generative ai|model|algorithm)\b|"
    r"算法|大模型|智能体|机器学习|人工智能|检索|研究",
    re.I,
)

REGIONS = {
    "SG": re.compile(r"\bsingapore\b|\bsg\b|新加坡|ntu main campus", re.I),
    "MY": re.compile(
        r"\bmalaysia\b|\bmy\b|kuala lumpur|petaling jaya|shah alam|cyberjaya|"
        r"penang|selangor|johor|bayan lepas|kulim|george town|ipoh|putrajaya|alor setar",
        re.I,
    ),
    "CN": re.compile(
        r"\bchina\b|\bcn\b|prc|beijing|shanghai|shenzhen|hangzhou|chengdu|"
        r"guangzhou|suzhou|nanjing|wuhan|hefei|tianjin|xian|xi'an|"
        r"中国|北京|上海|深圳|杭州|成都|广州|苏州|南京|武汉|合肥|天津|西安",
        re.I,
    ),
}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def plain(value: object) -> str:
    value = str(value or "")
    parser = _Text()
    parser.feed(value)
    parser.close()
    return " ".join(html.unescape(" ".join(parser.parts)).split())


def request_json(url: str, *, payload: dict | None = None) -> object:
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers, method="POST" if data else "GET")
    for attempt in range(3):
        try:
            with urlopen(req, timeout=API_TIMEOUT) as response:
                return json.load(response)
        except HTTPError as exc:
            # Workday throttling is a stop signal, not a reason to retry aggressively.
            if exc.code == 429 and (urlparse(url).hostname or "").endswith(".myworkdayjobs.com"):
                raise
            if exc.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
        except (TimeoutError, URLError):
            if attempt == 2:
                raise
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError("unreachable retry state")


def validate(board: dict) -> None:
    if board.get("ats") not in ALLOWED_ATS:
        raise ValueError("Unsupported ATS")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", str(board.get("slug", ""))):
        raise ValueError("Invalid board slug")
    if not board.get("company") or not board.get("markets") or not set(board["markets"]) <= set(REGIONS):
        raise ValueError("Missing company or unsupported markets")
    if board["ats"] == "workable":
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", board["slug"]):
            raise ValueError("invalid Workable board slug")
    if board["ats"] == "teamtailor":
        if not re.fullmatch(r"[a-z0-9-]{1,63}", board["slug"]):
            raise ValueError("invalid Teamtailor board slug")
    if board["ats"] == "workday":
        parsed = urlparse(board.get("career_url", ""))
        if parsed.scheme != "https" or not re.fullmatch(
            r"[a-z0-9-]+\.wd[0-9]+\.myworkdayjobs\.com", parsed.hostname or ""
        ):
            raise ValueError("Workday URL must be a verified *.myworkdayjobs.com career URL")
        pieces = [p for p in parsed.path.split("/") if p]
        site = pieces[1] if pieces and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", pieces[0]) and len(pieces) > 1 else pieces[0] if pieces else ""
        if not site or not re.fullmatch(r"[A-Za-z0-9_-]+", site):
            raise ValueError("Workday career URL must contain the exact board site")


def ashby_job_identity(board: dict, item: dict) -> str:
    """Derive a stable role ID from an employer-hosted Ashby URL when API id is absent.

    A mismatched hostname, board or malformed role URL must not become a new
    public candidate. Empty/invalid identity fails the board scan closed.
    """
    url = str(item.get("jobUrl") or "")
    parsed = urlparse(url)
    parts = parsed.path.strip("/").split("/")
    if (parsed.scheme != "https" or parsed.hostname != "jobs.ashbyhq.com"
            or parsed.username or parsed.password or parsed.port not in (None, 443)
            or len(parts) != 2 or parts[0].casefold() != board["slug"].casefold()
            or not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", parts[1])):
        raise ValueError("Ashby posting has no valid employer-owned exact role URL")
    return str(item.get("id") or item.get("jobId") or parts[1].lower())


def ashby_compensation(item: dict) -> tuple[str, list[dict]]:
    """Preserve only public salary evidence, never infer eligibility."""
    c = item.get("compensation")
    if not isinstance(c, dict):
        return "", []
    summary = str(c.get("scrapeableCompensationSalarySummary") or "")[:500]
    components = c.get("summaryComponents")
    salary = []
    if isinstance(components, list):
        for component in components[:12]:
            if not isinstance(component, dict) or component.get("compensationType") != "Salary":
                continue
            salary.append({k: component[k] for k in
                           ("currencyCode", "interval", "minValue", "maxValue", "compensationType")
                           if k in component})
    return summary, salary


def retry_after_seconds(error, clock=None):
    value = str((error.headers or {}).get("Retry-After", "")).strip()
    try:
        return max(60, int(value))
    except ValueError:
        try:
            stamp = parsedate_to_datetime(value)
            return max(60, int((stamp - (clock or datetime.now(timezone.utc))).total_seconds()))
        except (TypeError, ValueError, OverflowError):
            return 900

def cooldown_active(until, clock):
    try:
        return datetime.fromisoformat(until) > datetime.fromisoformat(clock)
    except (ValueError, TypeError):
        return False


class PartialListing(RuntimeError):
    """A bounded Workday scan with recoverable rows; never implies closure."""
    def __init__(self, rows, errors, retry_after=0):
        super().__init__("; ".join(errors))
        self.rows = rows
        self.retry_after = retry_after


def lever_description(job: dict) -> str:
    """Lever puts requirements/responsibilities in lists, not the intro."""
    sections = [job.get("descriptionPlain") or job.get("description") or ""]
    for section in job.get("lists") or []:
        if not isinstance(section, dict):
            continue
        sections.extend([section.get("text") or "", section.get("content") or ""])
    sections.append(job.get("additionalPlain") or job.get("additional") or "")
    return "\n".join(str(part) for part in sections if part)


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


def workable_snapshot_rows(board, data):
    """One observation per shortcode and explicit market; no last-row-wins."""
    grouped = {}
    for raw in workable_rows(board, data):
        market = raw["market"]
        if not market:
            continue
        key = (raw["id"], market)
        if key not in grouped:
            grouped[key] = dict(raw, _locations={raw["location"]})
        else:
            prior = grouped[key]
            # Multiple location variants must agree on substantive role metadata.
            for field in ("title", "url", "apply_url", "description", "posted_at", "employment"):
                if prior[field] != raw[field]:
                    raise ValueError("conflicting Workable role metadata in one market")
            prior["_locations"].add(raw["location"])
    result = []
    for key in sorted(grouped):
        raw = grouped[key]
        raw["location"] = "; ".join(sorted(raw.pop("_locations") - {""}))
        result.append(raw)
    return result


class RSSNoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_rss(url):
    req = Request(url, headers={"User-Agent":USER_AGENT,"Accept":"application/rss+xml"})
    with build_opener(RSSNoRedirect).open(req, timeout=API_TIMEOUT) as response:
        if response.geturl() != url or "application/rss+xml" not in response.headers.get("Content-Type",""):
            raise ValueError("unexpected Teamtailor response")
        raw = response.read(RSS_MAX_RAW + 1)
    if len(raw) > RSS_MAX_RAW:
        raise ValueError("Teamtailor RSS exceeds size limit")
    return raw


def teamtailor_listing(board, page_size=100, max_pages=10):
    """Bounded pagination; repeated/oversized pages fail closed.

    Never treat an offset scan as a guaranteed consistent snapshot.
    """
    base = "https://" + board["slug"] + ".teamtailor.com/jobs.rss"
    seen_guid, seen_route = set(), set()
    result = []
    short = False
    for page in range(max_pages):
        url = base + "?offset=" + str(page * page_size) + "&per_page=" + str(page_size)
        try:
            rows = teamtailor_rss(request_rss(url), url)
        except ET.ParseError as exc:
            raise ValueError("invalid Teamtailor RSS") from exc
        if not rows:
            return result
        if short or len(rows) > page_size:
            raise ValueError("inconsistent Teamtailor page size")
        for row in rows:
            guid = row["id"]
            route_id = re.match(r"/jobs/(\d+)",urlparse(row["url"]).path)[1]
            if guid in seen_guid or route_id in seen_route:
                raise ValueError("repeated Teamtailor role across pages")
            seen_guid.add(guid)
            seen_route.add(route_id)
            grouped = {}
            for loc in row["locations"]:
                market = loc["market"]
                if market in board["markets"]:
                    grouped.setdefault(market,set()).add(", ".join(x for x in (loc["city"],loc["country"]) if x))
            for market, locations in sorted(grouped.items()):
                result.append({"id":guid,"title":row["title"],"url":row["url"],
                               "location":"; ".join(sorted(locations)),"market":market,
                               "description":row["description"],"posted_at":row["published_at"],
                               "remote_status":row["remote_status"]})
        short = len(rows) < page_size
    raise PartialListing(result,["Teamtailor pagination cap reached; completeness unverified"])


def snapshot_key(board, raw):
    key = board["slug"].lower() + "|" + board["ats"] + "|" + str(raw.get("id"))
    if board["ats"] in {"workable", "teamtailor"}:
        key += "|" + str(raw.get("market"))
    return key


def listing(board: dict) -> list[dict]:
    validate(board)
    ats, slug = board["ats"], quote(board["slug"])
    if ats == "teamtailor":
        return teamtailor_listing(board)
    if ats == "workable":
        data = request_json("https://apply.workable.com/api/v1/widget/accounts/" + slug + "?details=true")
        return workable_snapshot_rows(board, data)
    if ats == "greenhouse":
        data = request_json("https://boards-api.greenhouse.io/v1/boards/" + slug + "/jobs?content=true")
        rows = data["jobs"]
        return [{"id": str(j["id"]), "title": j.get("title", ""), "location": (j.get("location") or {}).get("name", ""),
                 "description": j.get("content", ""), "url": j.get("absolute_url", ""),
                 "posted_at": j.get("updated_at", ""), "employment": ""} for j in rows]
    if ats == "ashby":
        data = request_json("https://api.ashbyhq.com/posting-api/job-board/" + slug + "?includeCompensation=true")
        rows = data["jobs"]
        result = []
        for j in rows:
            # Include published direct-link-only roles, without claiming that
            # the final application is available. Their status stays distinct.
            identity = ashby_job_identity(board, j)
            salary_summary, salary_components = ashby_compensation(j)
            result.append({"id": identity, "title": j.get("title", ""),
                           "location": j.get("location", ""),
                           "description": j.get("descriptionPlain") or j.get("descriptionHtml", ""),
                           "url": j.get("jobUrl", ""), "apply_url": j.get("applyUrl") or "",
                           "posted_at": j.get("publishedDate", ""),
                           "employment": j.get("employmentType", ""),
                           "listing_visibility": ("DIRECT_LINK_ONLY" if j.get("isListed") is False
                                                  else "PUBLIC_LISTED"),
                           "salary_summary": salary_summary,
                           "salary_components": salary_components})
        return result
    if ats == "lever":
        rows = request_json("https://api.lever.co/v0/postings/" + slug + "?mode=json")
        return [{"id": str(j.get("id", "")), "title": j.get("text", ""),
                 "location": (j.get("categories") or {}).get("location", ""),
                 "description": lever_description(j),
                 "url": j.get("hostedUrl", ""), "apply_url": j.get("applyUrl") or "",
                 "posted_at": j.get("createdAt", ""),
                 "employment": (j.get("categories") or {}).get("commitment", "")} for j in rows]
    if ats == "smartrecruiters":
        base = "https://api.smartrecruiters.com/v1/companies/" + slug + "/postings"
        result: list[dict] = []
        offset = 0
        for _ in range(MAX_PAGES):
            data = request_json(base + "?limit=100&offset=" + str(offset))
            if not isinstance(data, dict) or "content" not in data or "totalFound" not in data:
                raise ValueError("SmartRecruiters unexpected listing schema")
            rows = data.get("content") or []
            for j in rows:
                loc = j.get("location") or {}
                result.append({"id": str(j.get("id", "")), "title": j.get("name", ""),
                    "location": ", ".join(str(loc.get(k) or "") for k in ("city", "region", "country") if loc.get(k)),
                    "description": "", "url": j.get("postingUrl") or "https://jobs.smartrecruiters.com/" + slug + "/" + str(j.get("id", "")),
                    "detail_url": j.get("ref") or "",
                    "posted_at": j.get("releasedDate", ""), "employment": j.get("typeOfEmployment", "")})
            offset += len(rows)
            total = int(data.get("totalFound", offset))
            if offset >= total:
                return result
            if not rows:
                raise RuntimeError("SmartRecruiters empty page before total")
        raise RuntimeError("SmartRecruiters page cap reached; do not treat as exhausted")
    # Workday CXS. Huge global boards (e.g. Micron) need smaller, exact
    # public searchText windows to avoid the ~2000-result API search cap.
    # A complete targeted search is NOT a complete employer-wide scan.
    parsed = urlparse(board["career_url"])
    host, tenant = parsed.hostname, parsed.hostname.split(".")[0]
    pieces = [p for p in parsed.path.split("/") if p]
    site = pieces[1] if pieces[0].count("-") == 1 and len(pieces) > 1 else pieces[0]
    api = "https://" + host + "/wday/cxs/" + tenant + "/" + site
    result = {}
    terms = board.get("search_terms") or [""]
    errors = []
    retry_after = 0
    for term in terms:
        try:
            with board_deadline(25):
                offset = 0
                for _ in range(MAX_PAGES):
                    data = request_json(api + "/jobs", payload={
                        "appliedFacets": {}, "limit": 20, "offset": offset, "searchText": term
                    })
                    if not isinstance(data, dict) or "jobPostings" not in data or "total" not in data:
                        raise ValueError("Workday unexpected listing schema")
                    rows = data.get("jobPostings") or []
                    for j in rows:
                        external = j.get("externalPath", "")
                        url = ("https://" + host + "/" + site + external) if external.startswith("/") else ""
                        item = {"id": str(j.get("jobId") or external or ""),
                            "title": j.get("title", ""),
                            "location": j.get("locationsText") or ", ".join(j.get("locations") or []),
                            "description": "", "url": url,
                            "detail_url": api + external if external.startswith("/") else "",
                            "posted_at": j.get("postedOn", ""), "employment": ""}
                        if item["id"]:
                            result[item["id"]] = item
                    offset += len(rows)
                    total = int(data.get("total", offset))
                    if offset >= total:
                        break
                    if not rows:
                        raise RuntimeError("Workday empty page before total for " + repr(term))
                    time.sleep(0.8)
                else:
                    raise RuntimeError("Workday search window exceeded page cap: " + repr(term))
        except (ValueError, KeyError, TypeError, HTTPError, URLError, TimeoutError, RuntimeError, OSError) as exc:
            errors.append(f"{term!r}: {type(exc).__name__}: {str(exc)[:160]}")
            if isinstance(exc, HTTPError) and exc.code == 429:
                # Retain earlier rows but defer remaining windows on this board.
                retry_after = retry_after_seconds(exc)
                errors.append("remaining Workday keyword windows deferred after HTTP 429")
                break
    if errors:
        raise PartialListing(list(result.values()), errors, retry_after)
    return list(result.values())


def market_for(location: str, board: dict) -> str | None:
    hits = [m for m in board["markets"] if REGIONS[m].search(location)]
    return hits[0] if len(hits) == 1 else None



def detail_age(record: dict, clock: str) -> timedelta | None:
    try:
        now = datetime.fromisoformat(clock.replace("Z", "+00:00"))
        last = datetime.fromisoformat(str(record.get("attempted_at") or "").replace("Z", "+00:00"))
        age = now-last
        return age if age>=timedelta(0) else None
    except (ValueError,TypeError):
        return None


def detail_due(record: dict, clock: str) -> bool:
    age = detail_age(record,clock)
    ttl = DETAIL_SUCCESS_TTL if record.get("status")=="OK" else DETAIL_FAILURE_TTL
    return age is None or age>=ttl


def enrich_listed_details(board: dict, rows: list[dict], *, limit: int = 10, clock: str | None = None, metrics: dict | None = None) -> int:
    """Best-effort first-party JD hydration for ATS that list metadata only.

    A detail request failure MUST NOT invalidate a complete board listing.
    Hard source limits and a short per-job timeout avoid starving other boards.
    This fetches only public ATS data; no browser, login or applicant details.
    """
    ats = board["ats"]
    if ats not in ("smartrecruiters", "workday"):
        return 0
    eligible = [
        row for row in rows
        if not row.get("description")
        and market_for(plain(row.get("location")), board)
        and CORE_AI_ENGINEERING_TITLE.search(plain(row.get("title")))
        and not NON_ENGINEERING_TITLE.search(plain(row.get("title")))
    ]
    mature = re.compile(r"\b(senior|staff|principal|lead|director|head|fellow|sr\.?|vp)\b", re.I)
    eligible.sort(key=lambda r: (
        str(r.get("jd_attempted_at") or ""),
        bool(mature.search(plain(r.get("title")))),
        not bool(AI_TERMS.search(plain(r.get("title")))),
        plain(r.get("title")),
    ))
    clock = clock or datetime.now(timezone.utc).isoformat(timespec="seconds")
    metrics = metrics if metrics is not None else {}
    due = [r for r in eligible if detail_due(r.get("_detail_record",{}),clock)]
    metrics.update({"eligible":len(eligible),"cooldown_skipped":len(eligible)-len(due),
                    "due":len(due),"attempted":0,"failed":0,"deferred_budget":max(0,len(due)-limit)})
    enriched = 0
    for row in due[:limit]:
        row["jd_attempted_at"] = clock
        row["_detail_attempted"] = True
        row["_detail_status"] = "FAILED"
        metrics["attempted"] += 1
        if ats == "smartrecruiters":
            # Construct the first-party API URL, do not trust arbitrary ref URLs.
            url = ("https://api.smartrecruiters.com/v1/companies/"
                   + quote(board["slug"]) + "/postings/" + quote(str(row["id"])))
        else:
            url = str(row.get("detail_url") or "")
            host = urlparse(board["career_url"]).hostname
            if urlparse(url).scheme != "https" or urlparse(url).hostname != host:
                continue
        try:
            with board_deadline(4):
                item = request_json(url)
            if not isinstance(item, dict):
                continue
            if ats == "smartrecruiters":
                sections = (item.get("jobAd") or {}).get("sections") or {}
                if not isinstance(sections, dict):
                    continue
                detail = " ".join(
                    str((sections.get(section) or {}).get("text") or "")
                    for section in ("jobDescription", "qualifications", "additionalInformation")
                    if isinstance(sections.get(section), dict)
                )
                location = item.get("location") or {}
                if isinstance(location, dict) and location.get("city"):
                    row["location"] = ", ".join(str(location.get(k) or "")
                        for k in ("city", "region", "country") if location.get(k))
            else:
                info = item.get("jobPostingInfo") or {}
                if not isinstance(info, dict):
                    continue
                detail = info.get("jobDescription") or ""
                if info.get("timeType"):
                    row["employment"] = str(info["timeType"])
            if plain(detail):
                row["description"] = detail
                enriched += 1
                row["_detail_status"] = "OK"
        except (HTTPError, URLError, TimeoutError, RuntimeError, KeyError, TypeError, ValueError, OSError) as exc:
            # Do not turn a rate limit into a burst of detail requests.
            if ats == "workday" and isinstance(exc, HTTPError) and exc.code == 429:
                break
            # A temporarily restricted detail API is a documented listing-only lead.
            continue
    metrics["failed"] = metrics["attempted"]-enriched
    metrics["deferred_budget"] = len(due)-metrics["attempted"]
    return enriched


def normalize(board: dict, raw: dict, now: str, previous: dict | None = None) -> dict | None:
    title = plain(raw.get("title"))
    loc = plain(raw.get("location"))
    # Opt-in sources collect explicit-market observations; role signals are
    # review metadata, not an upstream eligibility/retention gate.
    opt_in = board["ats"] in {"workable","teamtailor"}
    market = raw.get("market") if opt_in else market_for(loc, board)
    if market not in board["markets"]:
        market = None
    if not market or not title:
        return None
    technical = bool(TECH_TITLES.search(title) and not NON_ENGINEERING_TITLE.search(title))
    if not opt_in and not technical:
        return None
    desc = plain(raw.get("description"))
    previous = previous or {}
    retained = False
    if (not desc and previous.get("description_text") and previous.get("title") == title
            and previous.get("location") == loc and previous.get("url") == raw.get("url")):
        desc = previous["description_text"]
        retained = True
    primary = bool(CORE_AI_ENGINEERING_TITLE.search(title) and AI_TERMS.search(title))
    jd_ai = bool(AI_TERMS.search(desc))
    ai_signal = technical and (primary or jd_ai)
    my_secondary = technical and market == "MY" and board.get("my_swe")
    if not opt_in and not (ai_signal or my_secondary):
        return None
    url = str(raw.get("url") or "")
    if not url.startswith("https://") or not raw.get("id"):
        return None
    lane = "AI" if ai_signal else "MY_SWE_SECONDARY" if my_secondary else "GENERAL"
    # Keep the historical heuristic only as a review hint, never a fit verdict.
    priority = "HIGH" if ai_signal and primary else "MEDIUM" if ai_signal else "LOW"
    key = snapshot_key(board, raw)
    digest = hashlib.sha256(json.dumps([title, loc, desc[:8000], url, str(raw.get("employment") or ""),
                                         str(raw.get("apply_url") or ""), str(raw.get("salary_summary") or ""),
                                         raw.get("salary_components") or []],
                ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()[:20]
    return {
        "key": key, "company": board["company"], "ats": board["ats"], "market": market,
        "job_id": str(raw["id"]), "title": title, "location": loc, "url": url,
        "employment_type": str(raw.get("employment") or ""),
        "apply_url": str(raw.get("apply_url") or ""),
        "listing_visibility": str(raw.get("listing_visibility") or "PUBLIC_LISTED"),
        "salary_summary": str(raw.get("salary_summary") or "")[:500],
        "salary_components": (raw.get("salary_components") or [])[:12],
        "posted_at": str(raw.get("posted_at") or ""), "lane": lane,
        "source_checked_at": now,
        "triage_priority": priority,
        "description_excerpt": desc[:240],
        "description_text": desc[:12000],
        "description_truncated": len(desc) > 12000 or (retained and bool(previous.get("description_truncated"))),
        "evidence": "retained_jd" if retained else "full_jd" if desc and len(desc) <= 12000 else "partial_jd" if desc else "listing_only",
        "jd_checked_at": (previous.get("jd_checked_at") or previous.get("source_checked_at", "")) if retained else now if desc else "",
        "jd_attempted_at": raw.get("jd_attempted_at") or previous.get("jd_attempted_at") or "",
        "fingerprint": digest,
        "first_seen_at": (previous or {}).get("first_seen_at", now),
    }


def read_json(path: Path, default: dict) -> dict:
    return json.loads(path.read_text()) if path.is_file() else default


def write_if_changed(path: Path, data: dict) -> bool:
    value = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if path.is_file() and path.read_text() == value:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value)
    return True



@contextmanager
def board_deadline(seconds: int = MAX_BOARD_SECONDS):
    """Bound one employer board on the Ubuntu Actions runner, not whole ingestion.

    Preserve previous board data on deadline failures. The timer is local to the
    active Python main thread and is unavailable on some non-Unix platforms.
    """
    if not hasattr(signal, "SIGALRM"):
        yield
        return
    prior_handler = signal.getsignal(signal.SIGALRM)

    def expire(_signum, _frame):
        raise TimeoutError("ATS board exceeded " + str(seconds) + "s time budget")

    signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, prior_handler)


def run(root: Path, config: list[dict], *, clock: str | None = None, discovery: dict | None = None, paused_ats: set[str] | None = None) -> dict:
    clock = clock or datetime.now(timezone.utc).isoformat(timespec="seconds")
    target = root / "feed" / "ats"
    old = read_json(target / "current.json", {"version": 1, "jobs": []})
    old_by = {j["key"]: j for j in old["jobs"]}
    # Recover public full-JD evidence from last successful sharded snapshot.
    # An unavailable board must keep prior evidence; no false closure on outage.
    jd_index = read_json(target / "jd" / "index.json", {"parts": []})
    for part in jd_index.get("parts", []):
        rel = part.get("path", "")
        if not re.fullmatch(r"(?:SG|MY|CN)-[0-9]{3}\.json", rel):
            continue
        for item in read_json(target / "jd" / rel, {"jobs": []}).get("jobs", []):
            job = old_by.get(item.get("key", ""))
            if job is not None and not job.get("description_text"):
                job["description_text"] = item.get("description_text", "")
    new_by = dict(old_by)
    statuses = {}
    previous_health = read_json(target / "health.json", {"boards": {}}).get("boards", {})
    attempts = read_json(target / "detail-attempts.json", {"records": {}}).get("records", {})
    attempts = {k:v for k,v in attempts.items() if isinstance(v,dict) and (age:=detail_age(v,clock)) is not None and age<timedelta(days=30)}
    seen_board_ids = set()
    for board in config:
        board_id = str(board.get("ats", "unknown")) + ":" + str(board.get("slug", "unknown")).lower()
        if board_id in seen_board_ids:
            raise ValueError("Duplicate board " + board_id)
        seen_board_ids.add(board_id)
        prior_status = previous_health.get(board_id, {})
        if board.get("ats") in (paused_ats or set()):
            statuses[board_id] = {"status": "PAUSED_POLICY", "rows_read": 0,
                                  "reason": "Source temporarily paused; previous records retained",
                                  "last_status": prior_status.get("status")}
            continue
        if board.get("ats") == "workday" and cooldown_active(prior_status.get("retry_after_until"), clock):
            statuses[board_id] = dict(prior_status, status="DEFERRED_RATE_LIMIT",
                                      error="Workday Retry-After cooldown; retained previous records")
            continue
        try:
            validate(board)
            partial_error = None
            retry_after = 0
            try:
                if board["ats"] == "workday":
                    rows = listing(board)  # each search window has its own deadline
                else:
                    with board_deadline():
                        rows = listing(board)
            except PartialListing as exc:
                rows = exc.rows
                partial_error = str(exc)
                retry_after = exc.retry_after
            throttled = bool(board["ats"] == "workday" and partial_error and "HTTP Error 429" in partial_error)
            for raw in rows:
                prior_key = snapshot_key(board, raw)
                prior = old_by.get(prior_key, {})
                if prior.get("url") == raw.get("url") and prior.get("title") == plain(raw.get("title")):
                    raw["jd_attempted_at"] = prior.get("jd_attempted_at") or prior.get("jd_checked_at") or (prior.get("source_checked_at") if prior.get("description_text") else "")
                record=attempts.get(prior_key,{})
                if record.get("url")==raw.get("url") and record.get("title")==plain(raw.get("title")):
                    raw["_detail_record"]=record
                    raw["jd_attempted_at"]=record.get("attempted_at","")
                elif prior.get("url")==raw.get("url") and prior.get("title")==plain(raw.get("title")) and prior.get("description_text") and not prior.get("description_truncated"):
                    raw["_detail_record"]={"attempted_at":prior.get("jd_checked_at"),"status":"OK"}
            detail_metrics={}
            enriched = 0 if throttled else enrich_listed_details(board, rows, clock=clock, metrics=detail_metrics)
            for raw in rows:
                if raw.get("_detail_attempted"):
                    key=snapshot_key(board, raw)
                    attempts[key]={"url":raw.get("url"),"title":plain(raw.get("title")),
                                   "attempted_at":raw["jd_attempted_at"],"status":raw["_detail_status"]}
            candidates = {}
            for raw in rows:
                prior_key = snapshot_key(board, raw)
                norm = normalize(board, raw, clock, old_by.get(prior_key))
                if norm is not None:
                    candidates[norm["key"]] = norm
            # Workable widget responses lack a verified completeness counter.
            # Until completeness is proven, a successful read can add/update but
            # never remove prior observations. Mark it partial, not exhausted.
            if board["ats"] in {"workable","teamtailor"} and partial_error is None:
                partial_error = "Listing completeness unverified; retained prior observations"
            # Replace only the successfully enumerated board; a failed board NEVER creates fake closures.
            if partial_error is None:
                for key in list(new_by):
                    if key.startswith(board["slug"].lower() + "|" + board["ats"] + "|"):
                        del new_by[key]
            new_by.update(candidates)
            statuses[board_id] = {"status": "PARTIAL" if partial_error and (rows or board["ats"] in {"workable","teamtailor"}) else "FAILED" if partial_error else "COMPLETE", "rows_read": len(rows),
                                  "candidates": len(candidates), "full_jds_hydrated": enriched,
                                  "scope": "targeted_keywords" if board.get("search_terms") else "whole_board", "detail_requests":detail_metrics}
            if partial_error:
                statuses[board_id]["error"] = partial_error
            if retry_after:
                statuses[board_id]["retry_after_until"] = (datetime.fromisoformat(clock) + timedelta(seconds=retry_after)).isoformat()
        except (ValueError, KeyError, TypeError, HTTPError, URLError, TimeoutError, RuntimeError) as exc:
            statuses[board_id] = {"status": "FAILED", "error": type(exc).__name__ + ": " + str(exc)[:180]}
    for board_id, status in statuses.items():
        if status["status"] != "COMPLETE":
            print(json.dumps({"board": board_id, **status}), flush=True)
    events = []
    baseline = not (target / "current.json").exists()
    for key, job in sorted(new_by.items()):
        old_job = old_by.get(key)
        if old_job is None:
            events.append({"kind": "BASELINE" if baseline else "NEW", **job})
        elif old_job["fingerprint"] != job["fingerprint"]:
            events.append({"kind": "CHANGED", **job})
    # Closures only derive from successful, full board snapshots.
    for key, job in sorted(old_by.items()):
        if key not in new_by:
            events.append({"kind": "REMOVED_FROM_FEED", "key": key, "company": job["company"],
                           "market": job["market"], "title": job["title"], "url": job["url"]})
    # Public ATS JD records are source evidence, not a second application queue.
    # Keep every file below the GitHub connector's practical fetch size limit.
    documents = {"SG": [], "MY": [], "CN": []}
    for job in sorted(new_by.values(), key=lambda j: j["key"]):
        if job.get("description_text"):
            documents[job["market"]].append({
                "key": job["key"], "title": job["title"],
                "url": job["url"], "description_text": job["description_text"],
                "description_truncated": job.get("description_truncated", False),
            })
    parts = []
    # Public batch manifest supports O(1) exact role -> file lookup downstream;
    # this is source provenance only, not applicant ranking or fit.
    lookup = []
    source_verified_at = {job["key"]: job.get("jd_checked_at") or job.get("source_checked_at")
                          for job in new_by.values()}
    for market in ("SG", "MY", "CN"):
        for i in range(0, len(documents[market]), 10):
            relative = market + "-" + str(i // 10).zfill(3) + ".json"
            chunk = documents[market][i:i + 10]
            write_if_changed(target / "jd" / relative, {"version": 1, "jobs": chunk})
            parts.append({"market": market, "path": relative, "count": len(chunk)})
            lookup.extend({"market": market, "part": relative, "key": item["key"],
                           "title": item["title"], "url": item["url"],
                           "checked_at": source_verified_at.get(item["key"]),
                           "description_truncated": item["description_truncated"]}
                          for item in chunk)
    write_if_changed(target / "jd" / "index.json",
                     {"version": 2, "parts": parts, "jobs": lookup})
    # The complete candidate index stays small and readable by GitHub tools.
    # Consumers join full text via jd/index.json -> named part -> exact key.
    current = {"version": 1, "jobs": [
        {key: value for key, value in job.items() if key != "description_text"}
        for job in sorted(new_by.values(), key=lambda j: j["key"])
    ]}
    change = {"version": 1, "events": [
        {key: value for key, value in event.items() if key != "description_text"}
        for event in events
    ]}
    health = {"version": 1, "boards": statuses,
              "complete": all(x["status"] in ("COMPLETE", "PAUSED_POLICY") for x in statuses.values()),
              "coverage_scope": "active attempted boards only",
              "paused_boards": sum(x["status"] == "PAUSED_POLICY" for x in statuses.values())}
    if discovery is not None:
        for key in discovery["selected"]:
            status = statuses.get(key, {})
            discovery["boards"][key]["last_attempted_at"] = clock
            discovery["boards"][key]["last_result"] = status.get("status", "UNKNOWN")
            discovery["boards"][key]["last_rows_read"] = status.get("rows_read", 0)
            discovery["boards"][key]["last_candidates"] = status.get("candidates", 0)
        for key in discovery["deferred"]:
            statuses[key] = dict(previous_health.get(key, {}), status="DEFERRED_ROTATION",
                                 error="Not scanned in this bounded run; previous records retained")
        health["discovery"] = {"registered": len(discovery["boards"]),
            "selected": discovery["selected"], "deferred": len(discovery["deferred"]),
            "seed_reads": discovery["seed_reads"]}
        write_if_changed(target / "discovered-boards.json", discovery)
    # Bounded market-sized indexes avoid connector truncation as employer
    # coverage expands. Keep current.json for existing consumers.
    for market in ("SG", "MY", "CN"):
        write_if_changed(target / "markets" / (market + ".json"), {
            "version": 1, "market": market,
            "jobs": [job for job in current["jobs"] if job["market"] == market],
        })
    write_if_changed(target / "current.json", current)
    write_if_changed(target / "changes.json", change)
    write_if_changed(target / "health.json", health)
    write_if_changed(target / "detail-attempts.json", {"version":1,"records":attempts})
    print(json.dumps({"boards": len(statuses), "status": health["complete"], "jobs": len(new_by),
                      "events": {k: sum(x["kind"] == k for x in events) for k in ("BASELINE", "NEW", "CHANGED", "REMOVED_FROM_FEED")},
                      "failures": [k for k, v in statuses.items() if v["status"] not in ("COMPLETE", "DEFERRED_ROTATION", "PAUSED_POLICY")],
                      "rotation_deferred": sum(v["status"] == "DEFERRED_ROTATION" for v in statuses.values())}))
    return {"health": health, "events": events, "jobs": len(new_by)}



# Discover new public boards from exact role links already observed by collectors.
# Only documented HTTPS ATS hosts are accepted; never follow arbitrary seed URLs.
DISCOVERED_BOARD_LIMIT = 8  # 48 bounded probes/day at six scheduled runs
_DISCOVERY_HOSTS = {
    "job-boards.greenhouse.io": "greenhouse",
    "boards.greenhouse.io": "greenhouse",
    "jobs.ashbyhq.com": "ashby",
    "jobs.lever.co": "lever",
    "jobs.smartrecruiters.com": "smartrecruiters",
}
_DISCOVERY_UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"

def board_seed(url):
    try:
        p = urlparse(str(url or ""))
        kind = _DISCOVERY_HOSTS.get(p.hostname)
        if p.scheme != "https" or not kind or p.username or p.password or p.port not in (None, 443):
            return None
        slug = r"([A-Za-z0-9_.-]+)"
        pattern = {
            "greenhouse": slug + r"/jobs/(\d+)(?:/apply)?",
            "ashby": slug + "/" + _DISCOVERY_UUID + r"(?:/application)?",
            "lever": slug + "/" + _DISCOVERY_UUID + r"(?:/apply)?",
            "smartrecruiters": slug + r"/\d{10,}(?:-[^/]+)?",
        }[kind]
        match = re.fullmatch(pattern, p.path.strip("/"))
        if not match or match[1] in (".", ".."):
            return None
        return kind, match[1]
    except (ValueError, TypeError):
        return None

def discover_boards(root, configured, clock, limit=DISCOVERED_BOARD_LIMIT):
    """Return bounded rotating public board probes plus persistent discovery metadata.

    Seed-company text is not employer identity proof. The board owner slug is
    used as the public label; keep the source label and exact seed URL as evidence.
    All target markets are screened using actual first-party listing locations.
    """
    known = {b["ats"] + ":" + b["slug"].lower() for b in configured}
    path = root / "feed" / "ats" / "discovered-boards.json"
    registry = read_json(path, {"boards": {}}).get("boards", {})
    registry = {k: v for k, v in registry.items() if k not in known}
    counts = {}
    paths = ["feed/market-api/" + m + ".json" for m in REGIONS]
    paths += ["feed/candidates.json", "feed/coldstart.json"]
    for rel in paths:
        try:
            data = read_json(root / rel, {})
            rows = data.get("jobs", data.get("candidates", []))
            if not isinstance(rows, list):
                raise ValueError("missing row list")
        except (OSError, ValueError, TypeError, AttributeError):
            counts[rel] = {"status": "READ_FAILED", "rows": 0}
            continue
        counts[rel] = {"status": "READ" if (root / rel).exists() else "MISSING", "rows": len(rows)}
        for row in rows:
            if not isinstance(row, dict):
                continue
            loc = plain(row.get("location"))
            if not any(pattern.search(loc) for pattern in REGIONS.values()):
                continue
            # Aggregators may retain their own redirect in source_url while
            # url/apply_url carries the exact public employer role. Only
            # allowlisted exact ATS routes may become a board seed.
            url = None
            seed = None
            for candidate_url in (row.get("source_url"), row.get("url"), row.get("apply_url")):
                candidate_seed = board_seed(candidate_url)
                if candidate_seed:
                    url, seed = candidate_url, candidate_seed
                    break
            if not seed:
                continue
            kind, slug = seed
            key = kind + ":" + slug.lower()
            if key in known or key in registry:
                continue
            registry[key] = {"ats": kind, "slug": slug, "company": slug,
                "markets": list(REGIONS), "career_url": "https://" + urlparse(url).hostname + "/" + slug,
                "seed_url": url, "seed_source": rel, "seed_company_label": plain(row.get("company"))[:150],
                "first_seen_at": clock, "last_attempted_at": ""}
    ordered = sorted(registry, key=lambda k: (registry[k].get("last_attempted_at", ""),
                                            registry[k].get("first_seen_at", ""), k))
    selected = ordered[:max(0, limit)]
    return [registry[k] for k in selected], {"version": 1, "generated_at": clock,
        "seed_reads": counts, "boards": registry, "selected": selected,
        "deferred": ordered[len(selected):]}

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=ROOT / "ats_boards.json")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    clock = datetime.now(timezone.utc).isoformat(timespec="seconds")
    discovered, discovery = discover_boards(args.root, config["boards"], clock)
    print(json.dumps({"discovery": {"registered": len(discovery["boards"]),
          "selected": discovery["selected"], "deferred": len(discovery["deferred"]),
          "seed_reads": discovery["seed_reads"]}}), flush=True)
    result = run(args.root, config["boards"] + discovered, clock=clock, discovery=discovery,
                 paused_ats=set(config.get("paused_ats", [])))
    # A partial source scan is visible as workflow failure, but preserves successful board deltas.
    return 0 if result["health"]["complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
