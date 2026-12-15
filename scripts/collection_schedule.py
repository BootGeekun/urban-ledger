"""Schedule the next batch from the same successful checks used by the collectors."""

from datetime import datetime, timedelta, timezone
import json
import os
import subprocess
import time

import project_collection_schedule as projects
import statistics_schedule as statistics
from collection_incident_issues import access_holds
from source_registry import RETRY_ONLY_IDS, SCHEDULED_SOURCE_IDS


TIMERS = (73, 133, 193, 373, 613, 793)
WINDOW = timedelta(minutes=13)
CACHE_ERRORS = (KeyError, TypeError, ValueError, AttributeError, OSError, subprocess.SubprocessError)


def timer_for(remaining):
    """Round up, except when a single short sleep can bridge the gap."""
    for minutes in TIMERS:
        if remaining <= timedelta(minutes=minutes) + WINDOW:
            return minutes
    return TIMERS[-1]


def project_deadlines(now, successes, attempted):
    sources = sorted(projects.BOOTSTRAP_PHASES)
    deadlines = projects.deadlines(sources, successes, now, attempted)
    # A pair already started in this window. Do not postpone all remaining
    # unobserved collectors until the next statistics check.
    if len(deadlines) < len(sources) and not deadlines.keys() - successes.keys():
        tick = (now - projects.EPOCH) // projects.TICK
        start = projects.EPOCH + (tick + 1) * projects.TICK
        future = projects.deadlines(sources, successes, start)
        deadlines.update({key: start for key in future.keys() - successes.keys()})
    return deadlines


def read_deadlines(ref):
    # Failure in one family must not suppress the other. On unknown timing,
    # retain the child workflow's locked check and retry at the shortest timer.
    try:
        stats = projects.read_cache_pages(ref, prefix=statistics.PREFIX)
    except CACHE_ERRORS:
        stats = None
    try:
        notices = projects.read_cache_pages(ref)
    except CACHE_ERRORS:
        notices = None
    now = datetime.now(timezone.utc)
    try:
        stats = statistics.deadlines(SCHEDULED_SOURCE_IDS, stats, ref, now, retry_only=RETRY_ONLY_IDS)
    except CACHE_ERRORS:
        print("::warning::Cannot read statistics history. Rechecking under each source lock.")
        stats = statistics.deadlines(SCHEDULED_SOURCE_IDS, [], ref, now)
    try:
        successes, attempted = projects.cache_history(notices, ref, now)
        notices = project_deadlines(now, successes, attempted)
    except CACHE_ERRORS:
        print("::warning::Cannot read collector history. Delegating to the project planner.")
        notices = dict.fromkeys(projects.BOOTSTRAP_PHASES, now)
        successes = None
    return now, stats, notices, successes


def batch(now, stats, notices):
    """Freeze membership once, including the exact 13-minute boundary."""
    limit = now + WINDOW
    sources = [key for key, due in stats.items() if due <= limit]
    collectors = [key for key, due in notices.items() if due <= limit]
    wake = max([now] + [stats[k] for k in sources] + [notices[k] for k in collectors])
    return sources, collectors, wake


def next_timer(ref):
    now, stats, notices, _ = read_deadlines(ref)
    try:
        holds = access_holds()
    except CACHE_ERRORS:
        # Keep the reservation chain alive. The next batch must verify holds before contacting sites.
        print("::warning::Cannot read open access holds. Retrying the schedule at the shortest timer.")
        return TIMERS[0]
    eligible = [due - now for table in (stats, notices) for key, due in table.items() if key not in holds]
    return timer_for(min(eligible)) if eligible else TIMERS[-1]


def plan():
    now, stats, notices, successes = read_deadlines(os.environ["GITHUB_REF"])
    sources, collectors, wake = batch(now, stats, notices)
    if successes is not None and (wake - projects.EPOCH) // projects.TICK != (now - projects.EPOCH) // projects.TICK:
        # Bootstrap eligibility changes at the boundary. The snapshot contains
        # no attempts in the new window, and the existing wake time still applies.
        collectors = projects.due_sources(sorted(projects.BOOTSTRAP_PHASES), successes, wake)
    holds = access_holds()
    sources = [source for source in sources if source not in holds]
    collectors = [source for source in collectors if source not in holds]
    pause = max(0, min(WINDOW.total_seconds(), wake.timestamp() - time.time()))
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as summary:
        print(f"統計 {len(sources)}件、開発計画 {len(collectors)}件。まとめて確認するため {pause:.1f}秒待機。", file=summary)
    if pause:
        time.sleep(pause)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as output:
        print("sources=" + json.dumps(sources), file=output)
        print("collectors=" + json.dumps(collectors), file=output)


if __name__ == "__main__":
    plan()
