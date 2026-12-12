"""Select project sources by elapsed time since their last successful check."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess


TICK = timedelta(hours=3)
EPOCH = datetime(1970, 1, 1, 0, 13, tzinfo=timezone.utc)
CHECK_INTERVAL = timedelta(days=6, hours=13)
BOOTSTRAP_TICKS = 7
HISTORY_SOURCES = frozenset({
    "osaka-naniwasuji", "osaka-retail-new-fy2026", "tokyo-yurakucho", "tokyo-yurakucho-progress",
})

# Sources without any timing record start two at a time on different hosts.
BOOTSTRAP_PHASES = {
    "osaka-city-planning-inspections": 0, "osaka-pref-eia": 0,
    "osaka-city-eia": 1, "nagoya-eia": 1,
    "nagoya-planning-notices": 2, "aichi-eia": 2,
    "mlit-urban-certifications": 3, "osaka-retail-new-fy2026": 3,
    "tokyo-planning-council": 4, "osaka-naniwasuji": 4,
    "tokyo-eia": 5, "tokyo-yurakucho": 5,
    "yokohama-eia": 6, "tokyo-yurakucho-progress": 6,
}
DISCOVERY_SOURCES = BOOTSTRAP_PHASES.keys() - HISTORY_SOURCES
FAMILIES = {"all": BOOTSTRAP_PHASES.keys(), "discovery": DISCOVERY_SOURCES, "history": HISTORY_SOURCES}
MARKER_PREFIX = "project-collection-"
MARKER = re.compile(rf"{MARKER_PREFIX}(success|retry)-v1-([a-z0-9-]+)-[0-9]+-[0-9]+")


def selected_sources(family, source):
    selected = FAMILIES[family]
    if source is None:
        return sorted(selected)
    if source not in selected:
        raise ValueError(f"Unknown {family} source: {source!r}")
    return [source]


def timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def cache_history(pages, expected_ref, now):
    """An explicit None marks a source attempted but without a retained success."""
    if not isinstance(pages, list):
        raise ValueError("Expected an array of GitHub Actions cache pages")
    successes = {}
    attempted = set()
    start = EPOCH + ((now - EPOCH) // TICK) * TICK
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("actions_caches"), list):
            raise ValueError("Invalid GitHub Actions cache page")
        for entry in page["actions_caches"]:
            match = MARKER.fullmatch(entry["key"])
            if entry["ref"] != expected_ref or not match:
                continue
            outcome, source = match.groups()
            if source not in BOOTSTRAP_PHASES:
                continue
            created = timestamp(entry["created_at"])
            if created > now:
                continue
            if created >= start:
                attempted.add(source)
            last = successes.setdefault(source, None)
            if outcome == "success" and (last is None or last < created):
                successes[source] = created
    return successes, attempted


def bootstrap_phase(successes, now, attempted):
    """Reuse an otherwise empty window for the nearest missed pair of new sources."""
    tick = (now - EPOCH) // TICK
    start = EPOCH + tick * TICK
    # Consider the whole roster even when rechecking one source under its lock.
    # Do not start another pair in the fallback run even if both first attempts failed.
    pending = {
        phase for source, phase in BOOTSTRAP_PHASES.items()
        if source not in successes or source in attempted or (successes[source] is not None and successes[source] >= start)
    }
    return min(pending, key=lambda phase: (tick - phase) % BOOTSTRAP_TICKS, default=None)


def due_sources(sources, successes, now, attempted=()):
    phase = bootstrap_phase(successes, now, attempted)
    due = []
    for source in sources:
        if source not in successes:
            if BOOTSTRAP_PHASES[source] == phase:
                due.append(source)
            continue
        last = successes[source]
        if last is None or now - last >= CHECK_INTERVAL:
            due.append(source)
    return due


def read_cache_pages(expected_ref, *, prefix=MARKER_PREFIX, timeout=30):
    repo = os.environ["GITHUB_REPOSITORY"]
    response = subprocess.check_output([
        "gh", "api", "--method", "GET", "--paginate", f"/repos/{repo}/actions/caches",
        "--jq", "{actions_caches: .actions_caches} | @json",
        "-f", f"ref={expected_ref}", "-f", f"key={prefix}", "-F", "per_page=100",
    ], timeout=timeout)
    return [json.loads(page) for page in response.splitlines()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=("due", "force"))
    parser.add_argument("--family", required=True, choices=FAMILIES)
    parser.add_argument("--source")
    parser.add_argument("--cache-pages", type=Path)
    parser.add_argument("--now", help="ISO 8601 time with timezone (defaults to current UTC)")
    parser.add_argument("--ref", default=os.environ.get("GITHUB_REF"),
                        help="Default branch ref whose cache markers count (defaults to GITHUB_REF)")
    args = parser.parse_args()
    try:
        sources = selected_sources(args.family, args.source)
        if args.mode == "due":
            if not (args.ref or "").startswith("refs/heads/"):
                raise ValueError("A default branch ref is required to read cache pages")
            now = timestamp(args.now) if args.now else datetime.now(timezone.utc)
            if args.cache_pages:
                pages = json.loads(args.cache_pages.read_text(encoding="utf-8"))
            else:
                pages = read_cache_pages(args.ref)
            successes, attempted = cache_history(pages, args.ref, now)
            sources = due_sources(sources, successes, now, attempted)
    except (KeyError, OSError, subprocess.SubprocessError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(sources))


if __name__ == "__main__":
    main()
