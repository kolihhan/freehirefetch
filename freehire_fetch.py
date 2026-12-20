#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from feed_pages import iter_events

API_URL = "https://freehire.me/api/v1/jobs/search"
API_MAX_ROWS = 10_000
API_MAX_PAGE_SIZE = 100
DELTA_OPEN_WITHIN_DAYS = 2
# Recover before a missed schedule exceeds the two-day delta overlap.
DELTA_CATCHUP_HOURS = 36
BOOTSTRAP_EMIT_DAYS = 7
RETENTION_DAYS = 30
VISA_EVIDENCE_FINGERPRINT_VERSION = 1
DEFAULT_CATEGORIES = (
    "backend",
    "fullstack",
    "data_engineering",
    "ml_ai",
    "ai_engineering",
    "solutions_engineering",
    "devops",
    "sre",
)
MARKET_CATEGORY_SHARDS: dict[str, tuple[tuple[str, ...], ...]] = {}
MARKET_TITLE_QUERIES: dict[str, tuple[str, ...]] = {}

_TITLE_HARD_DROP = re.compile(
    r"\b(staff|principal|lead|director|manager|intern|internship)\b|\bhead\s+of\b",
    re.IGNORECASE,
)
_SENIOR_TITLE_HINT = re.compile(r"\bsenior\b", re.IGNORECASE)
_HARD_SENIORITY_HINTS = {"senior", "lead", "staff", "principal", "c_level", "manager", "director"}
_AGENCY_HINTS = {"agency", "outstaff", "outsource", "outsourcing"}
_VISA_NEGATIVE = re.compile(
    r"\b(?:unable|cannot|can't|do\s+not|don't|does\s+not|doesn't|will\s+not|won't)\b.{0,24}\b(?:sponsor|provide|offer|support)\w*\b.{0,40}\b(?:visa|visas|work\s+permit|employment\s+pass|s\s*pass)\b"
    r"|\bno\s+(?:visa\s+)?sponsorship\b"
    r"|\bvisa\s+sponsorship\s*[:=-]\s*(?:no|false|none|not\s+available)\b"
    r"|\bmust\s+(?:already\s+)?(?:have|hold)\b.{0,40}\b(?:work\s+authorization|work\s+permit|employment\s+pass|s\s*pass)\b"
    r"|\b(?:existing|current)\s+work\s+authorization\s+(?:is\s+)?required\b"
    r"|不(?:提供|办理|支持|协助).{0,12}(?:签证|工作许可|工作许可证)"
    r"|需(?:已有|持有).{0,12}(?:工作许可|工作许可证|签证)",
    re.IGNORECASE,
)
_VISA_AMBIGUOUS = re.compile(
    r"\bmay\s+(?:be\s+able\s+to\s+)?(?:sponsor|provide|offer|support)\b"
    r"|\bsponsorship\s+may\b"
    r"|\b(?:visa\s+sponsorship|work\s+visa|work\s+permit)\b.{0,40}\b(?:may|might|considered|case[- ]by[- ]case)\b"
    r"|(?:签证|工作许可).{0,12}(?:视情况|可考虑|酌情)",
    re.IGNORECASE,
)
_VISA_POSITIVE = re.compile(
    r"\b(?:offer|offers|offered|provide|provides|provided|support|supports|supported)\b.{0,40}\bvisa\s+sponsorship\b"
    r"|\bvisa\s+sponsorship\b.{0,40}\b(?:available|provided|offered|supported)\b"
    r"|\bvisa\s+sponsorship\s*[:=-]\s*(?:yes|true)\b"
    r"|\b(?:offer|offers|offered|provide|provides|provided|support|supports|supported|sponsor|sponsors|sponsored)\b.{0,40}\b(?:work\s+visa|work\s+permit|work(?:ing)?\s+pass|employment\s+pass|s\s*pass)\b"
    r"|\b(?:work\s+visa|work\s+permit|work(?:ing)?\s+pass|employment\s+pass|s\s*pass)\b.{0,40}\b(?:available|provided|offered|supported|sponsored)\b"
    r"|\bsupport\w*\b.{0,20}\brelocation\b.{0,20}\bvisas?\b"
    r"|(?:提供|办理|协助办理|支持办理).{0,12}(?:工作签证|工作许可|工作许可证|外国人工作许可|签证)",
    re.IGNORECASE,
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_iso(value: object) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def page_offsets(max_rows: int = API_MAX_ROWS, page_size: int = API_MAX_PAGE_SIZE) -> list[int]:
    if page_size < 1 or page_size > API_MAX_PAGE_SIZE:
        raise ValueError("page_size must be between 1 and 100")
    max_rows = max(0, min(max_rows, API_MAX_ROWS))
    return list(range(0, max_rows, page_size))


def build_params(
    country: str,
    mode: str,
    offset: int,
    page_size: int = API_MAX_PAGE_SIZE,
    categories: tuple[str, ...] | None = None,
    query: str | None = None,
) -> dict[str, object]:
    params: dict[str, object] = {
        "countries": country.upper(),
        "sort": "created_at",
        "order": "desc",
        "limit": page_size,
        "offset": offset,
    }
    if query:
        # Independent title recovery: upstream category may be wrong or missing.
        params["q"] = query
    else:
        params["category"] = ",".join(categories or DEFAULT_CATEGORIES)
    if mode == "delta":
        params["open_within_days"] = DELTA_OPEN_WITHIN_DAYS
    elif mode not in {"bootstrap", "full"}:
        raise ValueError(f"unsupported mode: {mode}")
    return params


def http_fetch(params: dict[str, object], timeout: int = 30, retries: int = 2) -> dict:
    url = f"{API_URL}?{urlencode(params)}"
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            request = Request(url, headers={"User-Agent": "kolihhan-freehirefetch/1.0"})
            with urlopen(request, timeout=timeout) as response:
                if response.status < 200 or response.status >= 300:
                    raise RuntimeError(f"FreeHire HTTP {response.status}")
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"FreeHire request failed after {retries + 1} attempts: {last_error}")


def _fetch_category_window(
    fetch_json: Callable[[dict[str, object]], dict],
    country: str,
    mode: str,
    categories: tuple[str, ...],
    max_rows: int,
    page_size: int,
    query: str | None = None,
    coverage: list[dict] | None = None,
) -> list[dict]:
    cap = max(0, min(max_rows, API_MAX_ROWS))
    jobs: list[dict] = []
    totals: list[int] = []
    identities: set[str] = set()
    short_page_retries = 0
    # A mutable offset is necessary when a short upstream page forces a smaller retry.
    # Never accept a short nonterminal page or advance past unverified rows.
    page_offsets(max_rows=0, page_size=page_size)  # Validate the requested size.
    offset = 0
    active_page_size = page_size
    while offset < cap:
        limit = min(active_page_size, cap - offset)
        for attempt in range(2):
            payload = fetch_json(build_params(country, mode, offset, limit,
                                              categories=categories, query=query))
            if not isinstance(payload, dict):
                raise RuntimeError("FreeHire returned malformed payload")
            meta = payload.get("meta")
            data = payload.get("data")
            if not isinstance(meta, dict) or not isinstance(data, list):
                raise RuntimeError("FreeHire response missing data/meta")
            ignored = meta.get("ignored_params") or []
            if ignored:
                raise RuntimeError(f"FreeHire ignored requested params: {', '.join(map(str, ignored))}")
            if not isinstance(meta.get("total"), int) or isinstance(meta["total"], bool) or meta["total"] < 0:
                raise RuntimeError("FreeHire response missing or invalid total")
            total = meta["total"]
            if len(data) > limit or any(not isinstance(item, dict) for item in data):
                raise RuntimeError("FreeHire returned invalid page rows")
            if len(data) < limit and offset + len(data) < total:
                if attempt == 0:
                    short_page_retries += 1
                    # Large windows sometimes return short pages; retry the same
                    # offset with a smaller request, never skipping the missing tail.
                    if limit >= 50:
                        limit = max(25, limit // 2)
                        active_page_size = limit
                    continue
                raise RuntimeError(f"FreeHire short nonterminal page: {country} offset={offset}, rows={len(data)}, total={total}")
            break
        totals.append(total)
        jobs.extend(data)
        identities.update(job_identity(job) for job in data)
        if offset + len(data) >= total or len(jobs) >= cap:
            break
        offset += len(data)

    duplicate_rows = len(jobs) - len(identities)
    if not totals:
        status = "NOT_SCANNED"
    elif short_page_retries or duplicate_rows or len(set(totals)) > 1 or len(jobs) > totals[-1]:
        status = "UNSTABLE"
    elif len(jobs) < totals[-1]:
        status = "CAPPED"
    else:
        status = "REPORTED_WINDOW_COMPLETE"
    if coverage is not None:
        coverage.append({
            "country": country, "query": query,
            "categories": list(categories) if not query else [],
            "pages": len(totals), "row_cap": cap,
            "reported_total_first": totals[0] if totals else None,
            "reported_total_last": totals[-1] if totals else None,
            "rows": len(jobs), "unique_rows": len(identities),
            "duplicate_rows": duplicate_rows, "status": status,
            "short_page_retries": short_page_retries,
        })
    return jobs


def fetch_market(
    fetch_json: Callable[[dict[str, object]], dict],
    country: str,
    mode: str,
    max_rows: int = API_MAX_ROWS,
    page_size: int = API_MAX_PAGE_SIZE,
    coverage: list[dict] | None = None,
) -> list[dict]:
    country = country.upper()
    shards = MARKET_CATEGORY_SHARDS.get(country)
    title_queries = MARKET_TITLE_QUERIES.get(country, ())
    if not shards and not title_queries:
        return _fetch_category_window(
            fetch_json,
            country,
            mode,
            DEFAULT_CATEGORIES,
            max_rows,
            page_size,
            coverage=coverage,
        )

    jobs: list[dict] = []
    seen_identities: set[str] = set()
    windows = [(categories, None) for categories in (shards or (DEFAULT_CATEGORIES,))]
    windows.extend(((), query) for query in title_queries)
    for categories, query in windows:
        shard_jobs = _fetch_category_window(
            fetch_json,
            country,
            mode,
            categories,
            max_rows,
            page_size,
            query=query,
            coverage=coverage,
        )
        for job in shard_jobs:
            identity = job_identity(job)
            if identity in seen_identities:
                continue
            seen_identities.add(identity)
            jobs.append(job)
    return jobs


def machine_flags(job: dict) -> tuple[bool, list[str]]:
    title = str(job.get("title") or "").strip()
    enrichment = job.get("enrichment") if isinstance(job.get("enrichment"), dict) else {}
    flags: list[str] = []
    hard_drop = bool(_TITLE_HARD_DROP.search(title))
    if hard_drop:
        flags.append("title_hard_drop")
    if _SENIOR_TITLE_HINT.search(title):
        flags.append("senior_title_hint")

    years = enrichment.get("experience_years_min")
    if isinstance(years, (int, float)) and years >= 5:
        flags.append("experience_5_plus_hint")
    if str(enrichment.get("seniority") or "").lower() in _HARD_SENIORITY_HINTS:
        flags.append("seniority_hint")
    if str(enrichment.get("company_type") or "").lower() in _AGENCY_HINTS:
        flags.append("agency_or_outstaff_hint")
    if any(key in enrichment for key in ("visa_sponsorship", "work_authorization", "sponsorship")):
        flags.append("visa_hint")
    return hard_drop, flags


def visa_evidence(description: object) -> tuple[str, list[str]]:
    text = " ".join(str(description or "").split())
    if not text:
        return "none", []
    sentences = [match.group(0).strip() for match in re.finditer(r"[^.!?。！？]+(?:[.!?。！？]+|$)", text) if match.group(0).strip()]
    evidence: list[str] = []
    signals: set[str] = set()
    for sentence in sentences:
        signal = None
        if _VISA_NEGATIVE.search(sentence):
            signal = "negative"
        elif _VISA_AMBIGUOUS.search(sentence):
            signal = "ambiguous"
        elif _VISA_POSITIVE.search(sentence):
            signal = "positive"
        if signal:
            signals.add(signal)
            evidence.append(sentence)
    if "negative" in signals:
        return "negative", evidence[:4]
    if "ambiguous" in signals:
        return "ambiguous", evidence[:4]
    if "positive" in signals:
        return "positive", evidence[:4]
    return "none", []


def _norm(value: object) -> str:
    return " ".join(str(value or "").strip().lower().split())


def job_identity(job: dict) -> str:
    slug = _norm(job.get("public_slug"))
    if slug:
        return slug
    parts = [
        _norm(job.get("company_name") or job.get("company")),
        _norm(job.get("title")),
        _norm(job.get("location") or job.get("market")),
        _norm(job.get("external_id") or job.get("source_job_id") or job.get("source_url")),
    ]
    return "fallback:" + hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def content_fingerprint(job: dict) -> str:
    enrichment = job.get("enrichment") if isinstance(job.get("enrichment"), dict) else {}
    meaningful = {
        "title": job.get("title"),
        "company": job.get("company_name") or job.get("company"),
        "location": job.get("location"),
        "description": job.get("description"),
        "source_url": job.get("source_url") or job.get("apply_url") or job.get("application_url"),
        "freehire_url": job.get("freehire_url") or job.get("url"),
        "external_id": job.get("external_id") or job.get("source_job_id"),
        "employment_type": enrichment.get("employment_type") or job.get("employment_type"),
        "seniority": enrichment.get("seniority"),
        "experience_years_min": enrichment.get("experience_years_min"),
        "company_type": enrichment.get("company_type"),
    }
    visa_signal, _ = visa_evidence(job.get("description"))
    if visa_signal != "none":
        meaningful["visa_evidence_version"] = VISA_EVIDENCE_FINGERPRINT_VERSION
    raw = json.dumps(meaningful, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _bootstrap_recent(job: dict, now: datetime) -> bool:
    first_seen = _parse_iso(job.get("created_at"))
    if first_seen is None:
        return True
    return first_seen >= now - timedelta(days=BOOTSTRAP_EMIT_DAYS)


def _canonical_source_url(job: dict) -> object:
    return job.get("url") or job.get("source_url") or job.get("apply_url") or job.get("application_url")


def _canonical_freehire_url(job: dict) -> str | None:
    slug = job.get("public_slug")
    return f"https://freehire.me/jobs/{slug}" if slug else None


def classify_events(jobs: list[dict], seen: dict, now_iso: str, bootstrap: bool) -> tuple[list[dict], dict]:
    now = _parse_iso(now_iso) or _utcnow()
    next_seen = {key: dict(value) for key, value in seen.items()}
    events: list[dict] = []
    for job in jobs:
        identity = job_identity(job)
        fingerprint = content_fingerprint(job)
        hard_drop, flags = machine_flags(job)
        previous = next_seen.get(identity)
        category = str(job.get("category") or "").strip().lower()
        kind = None
        if previous is None:
            kind = "NEW"
        elif (previous.get("fingerprint") != fingerprint
              or ("category" in previous and previous["category"] != category)):
            kind = "CHANGED"

        # Refresh observation time even when no content event is emitted.
        # Otherwise unchanged active jobs can age out after a partial scan.
        next_seen[identity] = {
            "fingerprint": fingerprint,
            # Seed legacy entries without replaying unchanged historical jobs.
            # Later provider category corrections can change candidate selection.
            "category": category,
            "last_seen": now_iso,
            "public_slug": job.get("public_slug"),
            "market": job.get("market") or job.get("country") or job.get("countries"),
        }

        if hard_drop or kind is None:
            continue
        if bootstrap and kind == "NEW" and not _bootstrap_recent(job, now):
            continue

        enrichment = job.get("enrichment") if isinstance(job.get("enrichment"), dict) else {}
        visa_signal, visa_matches = visa_evidence(job.get("description"))
        events.append(
            {
                "kind": kind,
                "identity": identity,
                "market": job.get("market") or job.get("country") or job.get("countries"),
                "public_slug": job.get("public_slug"),
                "company": job.get("company_name") or job.get("company"),
                "title": job.get("title"),
                "location": job.get("location"),
                "countries": job.get("countries"),
                "source": job.get("source"),
                "external_id": job.get("external_id") or job.get("source_job_id"),
                "source_url": _canonical_source_url(job),
                "freehire_url": _canonical_freehire_url(job),
                "created_at": job.get("created_at"),
                "posted_at": job.get("posted_at"),
                "work_mode": job.get("work_mode"),
                "category": job.get("category"),
                "employment_type": enrichment.get("employment_type") or job.get("employment_type"),
                "visa_signal": visa_signal,
                "visa_evidence": visa_matches,
                "visa_hint": "visa_hint" in flags,
                "detected_at": now_iso,
                "fingerprint": fingerprint,
                "flags": flags,
            }
        )
    return events, next_seen


def _compact_event(event: dict) -> dict:
    compact = dict(event)
    legacy_job = compact.pop("job", None)
    if isinstance(legacy_job, dict):
        compact.setdefault("public_slug", legacy_job.get("public_slug"))
        compact.setdefault("company", legacy_job.get("company_name") or legacy_job.get("company"))
        compact.setdefault("title", legacy_job.get("title"))
        compact.setdefault("location", legacy_job.get("location"))
        compact.setdefault("countries", legacy_job.get("countries"))
        compact.setdefault("source", legacy_job.get("source"))
        compact.setdefault("external_id", legacy_job.get("external_id") or legacy_job.get("source_job_id"))
        if not compact.get("source_url"):
            compact["source_url"] = _canonical_source_url(legacy_job)
        if compact.get("public_slug"):
            compact["freehire_url"] = f"https://freehire.me/jobs/{compact['public_slug']}"
        compact.setdefault("created_at", legacy_job.get("created_at"))
        compact.setdefault("posted_at", legacy_job.get("posted_at"))
        compact.setdefault("work_mode", legacy_job.get("work_mode"))
        compact.setdefault("category", legacy_job.get("category"))
    return compact


def apply_retention(
    seen: dict,
    events: list[dict],
    now: datetime,
    current_identities: set[str],
) -> tuple[dict, list[dict]]:
    cutoff = now.astimezone(timezone.utc) - timedelta(days=RETENTION_DAYS)

    kept_events: list[dict] = []
    for event in events:
        detected = _parse_iso(event.get("detected_at"))
        if detected is None or detected >= cutoff:
            kept_events.append(event)

    kept_seen: dict = {}
    for identity, entry in seen.items():
        last_seen = _parse_iso(entry.get("last_seen")) if isinstance(entry, dict) else None
        if identity in current_identities or last_seen is None or last_seen >= cutoff:
            kept_seen[identity] = entry
    return kept_seen, kept_events


def load_public_state(root: Path) -> tuple[dict, list[dict], dict]:
    seen_path = root / "state" / "seen.json"
    events_path = root / "feed" / "events.jsonl"
    health_path = root / "health.json"

    if seen_path.exists():
        seen = json.loads(seen_path.read_text(encoding="utf-8"))
    else:
        seen = {}

    events: list[dict] = []
    if events_path.exists() or (root / "feed" / "index.json").exists():
        events = list(iter_events(root))

    if health_path.exists():
        health = json.loads(health_path.read_text(encoding="utf-8"))
    else:
        health = {}
    return seen, events, health


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def _events_jsonl(events: list[dict]) -> str:
    return "".join(json.dumps(event, ensure_ascii=False, separators=(",", ":"), sort_keys=True, default=str) + "\n" for event in events)


def run(
    mode: str,
    root: Path,
    fetch_json: Callable[[dict[str, object]], dict] = http_fetch,
    now: datetime | None = None,
) -> dict:
    if mode not in {"bootstrap", "delta", "full"}:
        raise ValueError(f"unsupported mode: {mode}")
    started = time.monotonic()
    now = (now or _utcnow()).astimezone(timezone.utc)
    now_iso = _iso(now)
    previous_seen, previous_events, previous_health = load_public_state(root)
    previous_events = [_compact_event(event) for event in previous_events]
    requested_mode = mode
    previous_success = _parse_iso(previous_health.get("last_success"))
    gap_hours = ((now - previous_success).total_seconds() / 3600
                 if previous_success is not None and previous_success <= now else None)
    mode_reason = "REQUESTED"
    if mode == "delta" and gap_hours is not None and gap_hours >= DELTA_CATCHUP_HOURS:
        mode = "full"
        mode_reason = "DELTA_GAP_CATCHUP"

    scan_windows: list[dict] = []
    market_jobs = {
        market: fetch_market(fetch_json, market, mode, coverage=scan_windows)
        for market in ("SG", "CN", "MY")
    }

    next_seen = {key: dict(value) for key, value in previous_seen.items()}
    new_events: list[dict] = []
    market_stats: dict[str, dict[str, int]] = {}
    current_identities: set[str] = set()

    for market in ("SG", "CN", "MY"):
        jobs = []
        hard_drops = 0
        for source_job in market_jobs[market]:
            job = dict(source_job)
            job.setdefault("market", market)
            jobs.append(job)
            current_identities.add(job_identity(job))
            if machine_flags(job)[0]:
                hard_drops += 1
        classified, next_seen = classify_events(jobs, next_seen, now_iso, bootstrap=(mode in {"bootstrap", "full"}))
        new_events.extend(classified)
        market_stats[market] = {"fetched": len(jobs), "title_hard_drops": hard_drops}

    last_seq = int(previous_health.get("last_seq") or max((int(e.get("seq", 0)) for e in previous_events), default=0))
    new_count = 0
    changed_count = 0
    for event in new_events:
        last_seq += 1
        event["seq"] = last_seq
        if event["kind"] == "NEW":
            new_count += 1
        elif event["kind"] == "CHANGED":
            changed_count += 1

    combined_events = previous_events + new_events
    retention_current = current_identities if mode in {"bootstrap", "full"} else set(next_seen)
    next_seen, combined_events = apply_retention(next_seen, combined_events, now, retention_current)
    first_seq = int(combined_events[0]["seq"]) if combined_events else (last_seq + 1 if last_seq else 0)
    health = {
        "last_success": now_iso,
        "mode": mode,
        "requested_mode": requested_mode,
        "mode_reason": mode_reason,
        "previous_success_gap_hours": round(gap_hours, 3) if gap_hours is not None else None,
        "markets": market_stats,
        "scan_windows": scan_windows,
        "coverage_status": ("REPORTED_WINDOWS_COMPLETE" if scan_windows and all(
            w["status"] == "REPORTED_WINDOW_COMPLETE" for w in scan_windows
        ) else "PARTIAL_OR_UNSTABLE"),
        "new": new_count,
        "changed": changed_count,
        "first_seq": first_seq,
        "last_seq": last_seq,
        "retained_events": len(combined_events),
        "duration_seconds": round(time.monotonic() - started, 3),
    }

    _atomic_write_text(root / "state" / "seen.json", json.dumps(next_seen, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str) + "\n")
    _atomic_write_text(root / "feed" / "events.jsonl", _events_jsonl(combined_events))
    _atomic_write_text(root / "health.json", json.dumps(health, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n")
    return health


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fetch and deduplicate FreeHire SG/CN/MY engineering jobs.")
    parser.add_argument("--mode", choices=("bootstrap", "delta", "full"), default="delta")
    parser.add_argument("--root", default=".", help="Repository root containing feed/, state/, health.json")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    health = run(args.mode, Path(args.root))
    print(json.dumps(health, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())