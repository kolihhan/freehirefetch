#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Callable

import candidate_snapshot
import freehire_fetch as worker

SG_CATEGORY_SHARDS = (
    (
        "software_engineering",
        "backend",
    ),
    (
        "data_engineering",
        "data_science",
        "data_analytics",
        "ml_ai",
        "ai_engineering",
    ),
    ("qa",),
    (
        "security",
        "solutions_engineering",
        "devops",
        "sre",
        "network_engineering",
    ),
    ("frontend", "fullstack", "mobile"),
)
BROAD_CATEGORIES = tuple(
    category
    for shard in SG_CATEGORY_SHARDS
    for category in shard
)
# Isolate China's AI/data roles from the broad 10k search window.
# Preserve the rest of the engineering taxonomy in a second window.
CN_CATEGORY_SHARDS = (
    SG_CATEGORY_SHARDS[1],
    tuple(c for c in BROAD_CATEGORIES if c not in SG_CATEGORY_SHARDS[1]),
)
SG_TITLE_QUERIES = (
    'title:"research engineer" OR title:"research assistant" OR title:"applied scientist" OR title:"research associate" OR title:"research scientist"',
    'title:"LLM engineer" OR title:"AI engineer" OR title:"agent engineer" OR title:"NLP engineer"',
)
CN_TITLE_QUERIES = ("title:大模型 OR title:智能体 OR title:自然语言处理",)
BOOTSTRAP_EMIT_DAYS = 30

AI_CANDIDATE_MIN_SCORE = candidate_snapshot.AI_CANDIDATE_MIN_SCORE
AI_CANDIDATE_LIMIT_PER_MARKET = candidate_snapshot.AI_CANDIDATE_LIMIT_PER_MARKET
AI_CANDIDATE_EXCERPT_CHARS = candidate_snapshot.AI_CANDIDATE_EXCERPT_CHARS
ai_relevance = candidate_snapshot.ai_relevance
build_candidate_snapshot = candidate_snapshot.build_candidate_snapshot

_ORIGINAL_FETCH_MARKET = worker.fetch_market
_ORIGINAL_RUN = worker.run
_CAPTURED_JOBS: dict[str, list[dict]] = {}


def _capturing_fetch_market(
    fetch_json: Callable[[dict[str, object]], dict],
    country: str,
    mode: str,
    max_rows: int = worker.API_MAX_ROWS,
    page_size: int = worker.API_MAX_PAGE_SIZE,
    coverage: list[dict] | None = None,
) -> list[dict]:
    jobs = _ORIGINAL_FETCH_MARKET(
        fetch_json,
        country,
        mode,
        max_rows=max_rows,
        page_size=page_size,
        coverage=coverage,
    )
    _CAPTURED_JOBS[country.upper()] = [dict(job) for job in jobs]
    return jobs


def _latest_run_events(health: dict, events: list[dict]) -> dict[str, dict]:
    emitted = int(health.get("new") or 0) + int(health.get("changed") or 0)
    if emitted <= 0:
        return {}

    last_seq = int(health.get("last_seq") or 0)
    first_seq = last_seq - emitted + 1
    latest: dict[str, dict] = {}
    for event in events:
        seq = int(event.get("seq") or 0)
        identity = str(event.get("identity") or "")
        if first_seq <= seq <= last_seq and identity and event.get("kind") in {"NEW", "CHANGED"}:
            latest[identity] = event
    return latest


def _restore_previous_evidence(events: list[dict], snapshot: dict, previous_success: str | None) -> int:
    """Migrate only the last verified, still-retained pre-journal snapshot."""
    if not previous_success or snapshot.get("generated_at") != previous_success:
        return 0
    by_seq: dict[int, list[dict]] = {}
    for row in [*snapshot.get("candidates", []), *snapshot.get("unassigned_candidates", [])]:
        if not isinstance(row, dict):
            continue
        seq = row.get("event_seq")
        if type(seq) is int:
            by_seq.setdefault(seq, []).append(row)
    restored = 0
    for event in events:
        if ("candidate_rows" in event or event.get("detected_at") != previous_success
                or event.get("kind") not in {"NEW", "CHANGED"}):
            continue
        rows = [row for row in by_seq.get(event.get("seq"), [])
                if row.get("identity") == event.get("identity")
                and row.get("event_kind") == event.get("kind")
                and (not event.get("public_slug") or row.get("public_slug") == event["public_slug"])
                and row.get("title")]
        if rows:
            event["candidate_rows"] = rows
            restored += len(rows)
    return restored


def _read_object(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _record_candidate_evidence(root: Path, events: list[dict], snapshot: dict, *, dirty: bool = False, emitted_range: tuple[int, int] | None = None) -> None:
    """Retain the actual scored candidate rows on their existing event sequence."""
    by_seq: dict[int, list[dict]] = {}
    for row in [*snapshot.get("candidates", []), *snapshot.get("unassigned_candidates", [])]:
        seq = row.get("event_seq")
        if isinstance(seq, int) and not isinstance(seq, bool):
            by_seq.setdefault(seq, []).append(row)
    if not by_seq and not dirty and emitted_range is None:
        return
    missing = set(by_seq)
    for event in events:
        seq = event.get("seq")
        if seq in by_seq:
            event["candidate_rows"] = by_seq[seq]
            missing.discard(seq)
        elif (emitted_range is not None and type(seq) is int
              and emitted_range[0] <= seq <= emitted_range[1]
              and event.get("kind") in {"NEW", "CHANGED"}):
            # Empty means this emitted sequence has no row in the selected
            # snapshot, not that its job is closed or personally ineligible.
            event["candidate_rows"] = []
    if missing:
        raise ValueError("Candidate evidence references missing event sequences")
    worker._atomic_write_text(root / "feed" / "events.jsonl", worker._events_jsonl(events))


def _prepare_jobs_for_snapshot(*, latest_events: dict[str, dict] | None) -> tuple[dict[str, list[dict]], dict[str, int], dict[str, int]]:
    eligible_jobs: dict[str, list[dict]] = {}
    raw_counts: dict[str, int] = {}
    hard_drop_counts: dict[str, int] = {}

    for market in ("SG", "CN", "MY"):
        captured = _CAPTURED_JOBS.get(market, [])
        raw_counts[market] = len(captured)
        prepared: list[dict] = []
        hard_drops = 0
        for source_job in captured:
            identity = worker.job_identity(source_job)
            event = latest_events.get(identity) if latest_events is not None else None
            if latest_events is not None and event is None:
                continue
            hard_drop, flags = worker.machine_flags(source_job)
            if hard_drop:
                hard_drops += 1
                continue
            job = dict(source_job)
            job["_flags"] = flags
            if event is not None:
                job["_event_kind"] = event.get("kind")
                job["_event_seq"] = event.get("seq")
            prepared.append(job)
        eligible_jobs[market] = prepared
        hard_drop_counts[market] = hard_drops

    return eligible_jobs, raw_counts, hard_drop_counts


def _write_coldstart_snapshot(root: Path, health: dict) -> None:
    eligible_jobs, raw_counts, hard_drop_counts = _prepare_jobs_for_snapshot(latest_events=None)
    snapshot = candidate_snapshot.build_candidate_snapshot(
        eligible_jobs,
        generated_at=str(health.get("last_success") or ""),
        mode="coldstart",
    )
    snapshot["raw_counts"] = raw_counts
    snapshot["title_hard_drop_counts"] = hard_drop_counts
    candidate_snapshot._atomic_write_text(
        root / "feed" / "coldstart.json",
        json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True, default=str) + "\n",
    )


def _run_with_candidate_snapshot(
    mode: str,
    root: Path,
    fetch_json: Callable[[dict[str, object]], dict] = worker.http_fetch,
    now=None,
) -> dict:
    root = Path(root)
    previous_snapshot = _read_object(root / "feed" / "candidates.json")
    previous_success = _read_object(root / "health.json").get("last_success")
    _CAPTURED_JOBS.clear()
    health = _ORIGINAL_RUN(mode, root, fetch_json=fetch_json, now=now)
    mode = health["mode"]  # Effective mode may be a long-gap full catch-up.
    _, events, _ = worker.load_public_state(root)
    latest_events = _latest_run_events(health, events)

    eligible_jobs, _, _ = _prepare_jobs_for_snapshot(latest_events=latest_events)
    snapshot = candidate_snapshot.build_candidate_snapshot(
        eligible_jobs,
        generated_at=str(health.get("last_success") or ""),
        mode=mode,
    )
    restored = _restore_previous_evidence(events, previous_snapshot, previous_success)
    emitted = int(health.get("new") or 0) + int(health.get("changed") or 0)
    last_seq = int(health.get("last_seq") or 0)
    emitted_range = (last_seq - emitted + 1, last_seq) if emitted else None
    _record_candidate_evidence(root, events, snapshot, dirty=bool(restored),
                               emitted_range=emitted_range)
    candidate_snapshot.write_candidate_snapshot(root, snapshot)

    if mode == "full":
        _write_coldstart_snapshot(root, health)

    return health


def configure_worker() -> None:
    worker.DEFAULT_CATEGORIES = BROAD_CATEGORIES
    worker.MARKET_CATEGORY_SHARDS = {
        "SG": SG_CATEGORY_SHARDS,
        "CN": CN_CATEGORY_SHARDS,
        "MY": SG_CATEGORY_SHARDS,
    }
    worker.MARKET_TITLE_QUERIES = {"CN": CN_TITLE_QUERIES, "SG": SG_TITLE_QUERIES, "MY": SG_TITLE_QUERIES}
    worker.BOOTSTRAP_EMIT_DAYS = BOOTSTRAP_EMIT_DAYS
    worker.fetch_market = _capturing_fetch_market
    worker.run = _run_with_candidate_snapshot


def main(argv: list[str] | None = None) -> int:
    configure_worker()
    return worker.main(argv)


if __name__ == "__main__":
    sys.exit(main())
