"""Select statistics jobs cheaply. Only the locked child may decide to contact a source."""

import argparse
from datetime import date, datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from collection_checkpoint import incomplete, restore
from collection_incident_issues import access_holds
from collection_domains import PENDING_STATS
from collection_retry import Retry, SECONDS
from release_calendar import deadline
from project_collection_schedule import check_matrix_size, read_cache_pages, timestamp
from source_registry import SOURCES, SCHEDULED_SOURCE_IDS, sale_offer_application_through, timing_source


PREFIX = "source-check-v1-"
MARKER = re.compile(r"[0-9]+-[0-9]+-(initial|complete)-(.+)")


def selected_sources(source, due_only):
    if source == "all":
        return list(SCHEDULED_SOURCE_IDS)
    if due_only:
        raise ValueError("Scheduled recovery requires source=all")
    if source == "development-projects":
        return []
    if source not in SCHEDULED_SOURCE_IDS:
        raise ValueError("Unknown statistics source")
    return [source]


def next_check(source, checked, now):
    """Apply the same boundary to the schedule snapshot and to the locked child."""
    return deadline(source, SOURCES[source].interval_hours, checked, now)


def state_deadline(source, value, now, *, stage="initial"):
    if stage == "initial":
        retry = Retry.decode(value, now.timestamp(), source=source)
        if retry:
            return retry.deadline
    return next_check(source, int(value) if SECONDS.fullmatch(value) else None, now)


def before_expiry(source, when):
    through = sale_offer_application_through(source)
    if not through:
        return True
    japan = timezone(timedelta(hours=9))
    return when < datetime.combine(date.fromisoformat(through) + timedelta(days=1), time.min, japan)


def locked_due(source, marker, now, *, retry_only=False):
    if not before_expiry(source, now):
        return False
    if not marker.is_file():
        return not retry_only
    value = marker.read_bytes().rstrip(b"\n").decode("ascii", errors="replace")
    if retry_only and not Retry.decode(value, now.timestamp(), source=source):
        return False
    return state_deadline(source, value, now) <= now


def deadlines(sources, pages, ref, now, *, retry_only=(), prioritize=False):
    """Use the newest *state* per source, including a retry after an earlier success."""
    if not isinstance(pages, list):
        raise ValueError("Expected a list of GitHub cache pages")
    latest = {}
    prefixes = {s: f"{PREFIX}{timing_source(s)}-" for s in (*sources, *retry_only)}
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("actions_caches"), list):
            raise ValueError("Invalid GitHub cache page")
        for entry in page["actions_caches"]:
            if not isinstance(entry, dict) or entry["ref"] != ref:
                continue
            key = entry["key"]
            for source, prefix in prefixes.items():
                if not key.startswith(prefix):
                    continue
                created = timestamp(entry["created_at"])
                match = MARKER.fullmatch(key[len(prefix):])
                # Old markers didn't expose the file contents in their name.
                # An old/unknown key, a retry, or an ambiguous tie must reach the child.
                due = state_deadline(source, match[2], now, stage=match[1]) if match and created <= now else now
                if source in retry_only and not (match and created <= now and match[1] == "initial"
                                                 and Retry.decode(match[2], now.timestamp())):
                    due = None
                immediate_retry = not match or match[2] == "retry"
                if source not in latest or created > latest[source][0]:
                    latest[source] = created, due, immediate_retry
                elif created == latest[source][0] and due != latest[source][1]:
                    latest[source] = created, None if source in retry_only else now, True
                break
    missing_backup = incomplete(pages)
    result = {source: latest.get(source, (None, now))[1] for source in sources
              if not missing_backup or source in latest}
    result.update({key: latest[key][1] for key in retry_only if key in latest and latest[key][1] is not None})
    eligible = {source: due for source, due in result.items() if before_expiry(source, max(now, due))}
    if prioritize:
        # Timed checks and Retry-After windows first. Untimed parser failures
        # are due on every run. Rotate them by oldest attempt behind new series
        # so one broken table cannot monopolise a publisher's slots.
        def priority(key):
            if key not in latest:
                return (1, now, now)
            created, due, immediate = latest[key]
            return (2 if immediate else 0, due, created)

        order = sorted(eligible, key=priority)
        return {key: eligible[key] for key in order}
    return eligible


def due_sources(sources, pages, ref, now):
    return [key for key, due in deadlines(sources, pages, ref, now).items() if due <= now]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default="all")
    parser.add_argument("--due-only", action="store_true")
    parser.add_argument("--ref", default=os.environ.get("GITHUB_REF"))
    parser.add_argument("--now", help="ISO 8601 with timezone for offline simulations")
    parser.add_argument("--cache-pages", type=Path, help="Use a local JSON array of Actions cache pages")
    parser.add_argument("--retry-only", action="store_true")
    parser.add_argument("--locked-check", type=Path, help="Check the restored marker inside one collector lock")
    args = parser.parse_args()
    try:
        now = timestamp(args.now) if args.now else datetime.now(timezone.utc)
        if args.locked_check is not None:
            if args.source not in SOURCES or args.cache_pages or args.due_only:
                raise ValueError("The locked check requires one registered statistics source")
            if args.source in PENDING_STATS:
                print("false")
                return
            if not args.now:
                restore(args.source, args.ref, args.locked_check, recheck_cache=True)
            due = locked_due(args.source, args.locked_check, now, retry_only=args.retry_only)
            print("true" if due and args.source not in access_holds() else "false")
            return
        sources = selected_sources(args.source, args.due_only)
        if args.source in PENDING_STATS:
            raise ValueError("Publisher awaits approval for Actions collection")
        sources = [key for key in sources if key not in PENDING_STATS]
        if args.due_only and not (args.ref or "").startswith("refs/heads/"):
            raise ValueError("Expected the default branch ref")
    except ValueError as error:
        parser.error(str(error))
    if args.due_only:
        try:
            pages = (json.loads(args.cache_pages.read_text(encoding="utf-8")) if args.cache_pages
                     else read_cache_pages(args.ref, prefix=PREFIX, timeout=30))
            sources = due_sources(sources, pages, args.ref, now)
        except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError, AttributeError):
            if args.cache_pages:
                parser.error("Invalid cache fixture")
            if os.getenv("COLLECTION_CLOCKS") == "v1":
                parser.error("Cannot verify timing metadata. Retry the scheduled check later.")
            print("::warning::Cannot read statistics timing metadata. Checking each source under its lock.",
                  file=sys.stderr)
            sources = due_sources(sources, [], args.ref, now)
        holds = access_holds()
        sources = [key for key in sources if key not in holds]
    check_matrix_size(parser, sources)
    print(json.dumps(sources, separators=(",", ":")))


if __name__ == "__main__":
    main()
