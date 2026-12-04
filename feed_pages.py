#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path

DEFAULT_PAGE_SIZE = 50
# Leave headroom below GitHub's 100 MiB per-blob limit.
MAX_MONOLITH_BYTES = 90 * 1024 * 1024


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


def _jsonl(rows: list[dict]) -> str:
    return "".join(
        json.dumps(row, ensure_ascii=False, separators=(",", ":"), sort_keys=True, default=str) + "\n"
        for row in rows
    )


def iter_events(root: Path, *, allow_empty: bool = False):
    """Read the working/legacy monolith, or validated published sequence pages."""
    feed = root / "feed"
    monolith = feed / "events.jsonl"
    if monolith.exists():
        with monolith.open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    yield json.loads(line)
        return

    index_path = feed / "index.json"
    if not index_path.exists() and allow_empty:
        health_path = root / "health.json"
        health = json.loads(health_path.read_text(encoding="utf-8")) if health_path.exists() else {}
        if health.get("retained_events", 0) or any((feed / "pages").glob("*.jsonl")):
            raise ValueError("journal index missing despite retained event evidence")
        return
    index = json.loads(index_path.read_text(encoding="utf-8"))
    previous = None
    first = None
    total = 0
    for page in index["pages"]:
        lo, hi, count = page["first_seq"], page["last_seq"], page["count"]
        expected = f"feed/pages/{lo:010d}-{hi:010d}.jsonl"
        if page["path"] != expected or type(count) is not int or count < 1:
            raise ValueError("invalid journal page metadata")
        rows = []
        with (root / expected).open(encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                event = json.loads(line)
                seq = event.get("seq") if isinstance(event, dict) else None
                if type(seq) is not int or (previous is not None and seq <= previous):
                    raise ValueError("non-increasing journal sequence")
                if first is None:
                    first = seq
                previous = seq
                rows.append(event)
        if len(rows) != count or rows[0]["seq"] != lo or rows[-1]["seq"] != hi:
            raise ValueError("journal page count or sequence mismatch")
        total += len(rows)
        yield from rows
    if total and (first != index["first_seq"] or previous != index["last_seq"]):
        raise ValueError("journal index sequence mismatch")
    health_path = root / "health.json"
    if health_path.exists():
        health = json.loads(health_path.read_text(encoding="utf-8"))
        if "retained_events" in health and health["retained_events"] != total:
            raise ValueError("journal retention count mismatch")


def build_pages(root: Path, page_size: int = DEFAULT_PAGE_SIZE, *,
                max_monolith_bytes: int = MAX_MONOLITH_BYTES) -> dict:
    if page_size < 1:
        raise ValueError("page_size must be >= 1")

    feed_dir = root / "feed"
    events_path = feed_dir / "events.jsonl"
    health_path = root / "health.json"
    pages_dir = feed_dir / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)

    health = json.loads(health_path.read_text(encoding="utf-8")) if health_path.exists() else {}
    events: list[dict] = []
    for event in iter_events(root, allow_empty=True):
        if not isinstance(event, dict) or type(event.get("seq")) is not int:
            raise ValueError("every feed event must be an object with integer seq")
        events.append(event)

    events.sort(key=lambda event: event["seq"])
    seqs = [event["seq"] for event in events]
    if len(seqs) != len(set(seqs)):
        raise ValueError("duplicate seq in feed/events.jsonl")

    desired_paths: set[Path] = set()
    pages: list[dict] = []
    for start in range(0, len(events), page_size):
        chunk = events[start : start + page_size]
        first_seq = chunk[0]["seq"]
        last_seq = chunk[-1]["seq"]
        rel_path = Path("feed") / "pages" / f"{first_seq:010d}-{last_seq:010d}.jsonl"
        page_path = root / rel_path
        _atomic_write_text(page_path, _jsonl(chunk))
        desired_paths.add(page_path)
        pages.append(
            {
                "path": rel_path.as_posix(),
                "first_seq": first_seq,
                "last_seq": last_seq,
                "count": len(chunk),
            }
        )

    for stale in pages_dir.glob("*.jsonl"):
        if stale not in desired_paths:
            stale.unlink()

    first_seq = events[0]["seq"] if events else int(health.get("first_seq") or 0)
    last_seq = events[-1]["seq"] if events else int(health.get("last_seq") or 0)
    index = {
        "first_seq": first_seq,
        "last_seq": last_seq,
        "page_size": page_size,
        "pages": pages,
    }
    _atomic_write_text(
        feed_dir / "index.json",
        json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )
    # The page index is now complete; keep the redundant legacy file only
    # while it is small enough to publish. Never trim retained events for size.
    if events_path.exists() and events_path.stat().st_size > max_monolith_bytes:
        events_path.unlink()
    return index


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build small sequence-addressable pages from the public FreeHire event feed."
    )
    parser.add_argument("--root", default=".")
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE)
    args = parser.parse_args(argv)
    index = build_pages(Path(args.root), page_size=args.page_size)
    print(json.dumps(index, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
