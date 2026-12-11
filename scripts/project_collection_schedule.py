"""Plan official project checks on a continuous three-hour UTC clock.

Sources with no success marker bootstrap on their phase modulo seven, including
retries until their first recorded success. A stale marker instead makes the
source eligible on every tick after its nominal slot until it succeeds.
"""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess


TICK = timedelta(hours=3)
EPOCH = datetime(1970, 1, 1, 0, 13, tzinfo=timezone.utc)
SHORT_PERIOD = 7
LONG_PERIOD = 49
SHORT_SOURCES = frozenset({
    "nagoya-planning-notices", "osaka-city-planning-inspections", "tokyo-planning-council",
})
HISTORY_SOURCES = frozenset({
    "osaka-naniwasuji", "osaka-retail-new-fy2026", "tokyo-yurakucho", "tokyo-yurakucho-progress",
})

# Each offset is stable across UTC dates. Bootstrap spreads two sources over
# each residue modulo seven and keeps sources of the same publisher apart.
SOURCE_PHASES = {
    "osaka-city-planning-inspections": 0,
    "nagoya-planning-notices": 2,
    "tokyo-planning-council": 4,
    "mlit-urban-certifications": 3,
    "yokohama-eia": 6,
    "osaka-city-eia": 8,
    "osaka-naniwasuji": 11,
    "osaka-pref-eia": 14,
    "aichi-eia": 16,
    "tokyo-eia": 19,
    "osaka-retail-new-fy2026": 24,
    "nagoya-eia": 29,
    "tokyo-yurakucho": 33,
    "tokyo-yurakucho-progress": 41,
}
DISCOVERY_SOURCES = SOURCE_PHASES.keys() - HISTORY_SOURCES
FAMILIES = {"all": SOURCE_PHASES.keys(), "discovery": DISCOVERY_SOURCES, "history": HISTORY_SOURCES}
SUCCESS_KEY_PREFIX = "project-collection-success-v1-"
SUCCESS_KEY = re.compile(rf"{SUCCESS_KEY_PREFIX}([a-z0-9-]+)-[0-9]+-[0-9]+")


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


def latest_successes(pages, expected_ref, now):
    if not isinstance(pages, list):
        raise ValueError("Expected an array of GitHub Actions cache pages")
    successes = {}
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("actions_caches"), list):
            raise ValueError("Invalid GitHub Actions cache page")
        for entry in page["actions_caches"]:
            key = SUCCESS_KEY.fullmatch(entry["key"])
            if entry["ref"] != expected_ref or not key or key[1] not in SOURCE_PHASES:
                continue
            source = key[1]
            created = timestamp(entry["created_at"])
            if created <= now and (source not in successes or successes[source] < created):
                successes[source] = created
    return successes


def period_ticks(source):
    return SHORT_PERIOD if source in SHORT_SOURCES else LONG_PERIOD


def cycle_number(source, instant):
    """Return the source's nominal cycle number for a timezone-aware instant."""
    return ((instant - EPOCH) // TICK - SOURCE_PHASES[source]) // period_ticks(source)


def due_sources(sources, successes, now):
    tick = (now - EPOCH) // TICK
    due = []
    for source in sources:
        phase = SOURCE_PHASES[source]
        last = successes.get(source)
        if last is None:
            if (tick - phase) % SHORT_PERIOD == 0:
                due.append(source)
            continue
        nominal_tick = cycle_number(source, now) * period_ticks(source) + phase
        # A success shortly before the nominal slot already checked this cycle.
        if last < EPOCH + (nominal_tick - 1) * TICK:
            due.append(source)
    return due


def read_cache_pages(expected_ref, source):
    repo = os.environ["GITHUB_REPOSITORY"]
    prefix = f"{SUCCESS_KEY_PREFIX}{source}-" if source else SUCCESS_KEY_PREFIX
    response = subprocess.check_output([
        "gh", "api", "--method", "GET", "--paginate", f"/repos/{repo}/actions/caches",
        "--jq", "{actions_caches: .actions_caches} | @json",
        "-f", f"ref={expected_ref}", "-f", f"key={prefix}", "-F", "per_page=100",
    ])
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
                pages = read_cache_pages(args.ref, args.source)
            sources = due_sources(sources, latest_successes(pages, args.ref, now), now)
    except (KeyError, OSError, subprocess.CalledProcessError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(sources))


if __name__ == "__main__":
    main()
