"""Schedule the next batch from the same successful checks used by the collectors."""

from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
import subprocess
import time

import project_collection_schedule as projects
import statistics_schedule as statistics
from collection_checkpoint import incomplete
from collection_domains import PENDING_STATS, STAT_DOMAINS
from collection_incident_issues import access_holds
from source_registry import RETRY_ONLY_IDS, SCHEDULED_SOURCE_IDS


TIMERS = (73, 133, 193, 373, 613, 793)
WINDOW = timedelta(minutes=13)
# Actions rejects matrices above 256. Keep the handoff short, especially on a
# cold start. Unselected IDs retain their clocks so the next reservation sees them.
WAVE_LIMIT = 64
PER_STAT_DOMAIN = 2
CACHE_ERRORS = (KeyError, TypeError, ValueError, AttributeError, OSError, subprocess.SubprocessError)


def timer_for(remaining):
    """Round up, except when a single short sleep can bridge the gap."""
    for minutes in TIMERS:
        if remaining <= timedelta(minutes=minutes) + WINDOW:
            return minutes
    return TIMERS[-1]


def project_deadlines(now, successes, attempted, *, blocked=()):
    # A refused source whose cache expired cannot claim an entire bootstrap window.
    blocked = projects.PENDING_PROJECTS.union(blocked)
    sources = sorted(projects.BOOTSTRAP_PHASES.keys() - blocked)
    deadlines = projects.deadlines(sources, successes, now, attempted, blocked=blocked)
    # A pair already started in this window. Do not postpone all remaining
    # unobserved collectors until the next statistics check.
    if len(deadlines) < len(sources) and not deadlines.keys() - successes.keys():
        tick = (now - projects.EPOCH) // projects.TICK
        start = projects.EPOCH + (tick + 1) * projects.TICK
        future = projects.deadlines(sources, successes, start, blocked=blocked)
        deadlines.update({key: start for key in future.keys() - successes.keys()})
    return deadlines


def read_deadlines(ref, *, blocked=()):
    # A verified empty history is a first run. An unavailable history may hide
    # a Retry-After and must not turn every missing marker into an immediate job.
    protected = os.getenv("COLLECTION_CLOCKS") == "v1"
    try:
        stats = projects.read_cache_pages(ref, prefix=statistics.PREFIX)
    except CACHE_ERRORS:
        stats = None
    try:
        notices = projects.read_cache_pages(ref)
    except CACHE_ERRORS:
        notices = None
    now = datetime.now(timezone.utc)
    partial = incomplete(stats) or incomplete(notices)
    try:
        stats = statistics.deadlines(SCHEDULED_SOURCE_IDS, stats, ref, now, retry_only=RETRY_ONLY_IDS, prioritize=True)
    except CACHE_ERRORS:
        if protected:
            print("::warning::Cannot read current statistics clocks. Deferring this family.")
            stats, partial = {}, True
        else:
            print("::warning::Cannot read statistics history. Rechecking under each source lock.")
            stats = statistics.deadlines(SCHEDULED_SOURCE_IDS, [], ref, now)
    try:
        successes, attempted = projects.cache_history(notices, ref, now)
        if incomplete(notices):
            notices = projects.deadlines(sorted(successes), successes, now, attempted,
                                         blocked=projects.PENDING_PROJECTS.union(blocked))
        else:
            notices = project_deadlines(now, successes, attempted, blocked=blocked)
    except CACHE_ERRORS:
        if protected:
            print("::warning::Cannot read current project clocks. Deferring this family.")
            notices = {}
        else:
            print("::warning::Cannot read collector history. Delegating to the project planner.")
            notices = dict.fromkeys(projects.BOOTSTRAP_PHASES, now)
        successes = None
    # Never introduce an unverified bootstrap group when crossing a tick.
    return now, stats, notices, None if partial else successes


def batch(now, stats, notices):
    """Freeze membership once, including the exact 13-minute boundary."""
    limit = now + WINDOW
    sources = []
    selected = Counter()
    # The clock reader orders existing deadlines first, then unobserved sources.
    for key, due in stats.items():
        if len(sources) == WAVE_LIMIT:
            break
        if due > limit:
            continue
        domain = STAT_DOMAINS.get(key, key)
        if selected[domain] < PER_STAT_DOMAIN:
            sources.append(key)
            selected[domain] += 1
    collectors = [key for key, due in notices.items() if due <= limit][:WAVE_LIMIT]
    wake = max([now] + [stats[k] for k in sources] + [notices[k] for k in collectors])
    return sources, collectors, wake


def next_timer(ref):
    try:
        holds = access_holds() | PENDING_STATS | projects.PENDING_PROJECTS
    except CACHE_ERRORS:
        # Keep the reservation chain alive. The next batch must verify holds before contacting sites.
        print("::warning::Cannot read open access holds. Retrying the schedule at the shortest timer.")
        return TIMERS[0]
    now, stats, notices, successes = read_deadlines(ref, blocked=holds)
    if successes is None:
        return TIMERS[0]
    eligible = [due - now for table in (stats, notices) for key, due in table.items() if key not in holds]
    return timer_for(min(eligible)) if eligible else TIMERS[-1]


def plan():
    holds = access_holds() | PENDING_STATS | projects.PENDING_PROJECTS
    now, stats, notices, successes = read_deadlines(os.environ["GITHUB_REF"], blocked=holds)
    stats = {k: due for k, due in stats.items() if k not in holds}
    notices = {k: due for k, due in notices.items() if k not in holds}
    sources, collectors, wake = batch(now, stats, notices)
    if successes is not None and (wake - projects.EPOCH) // projects.TICK != (now - projects.EPOCH) // projects.TICK:
        # Bootstrap eligibility changes at the boundary. The snapshot contains
        # no attempts in the new window, and the existing wake time still applies.
        collectors = projects.due_sources(sorted(projects.BOOTSTRAP_PHASES), successes, wake,
                                          blocked=holds)[:WAVE_LIMIT]
    deferred = sum(due <= now + WINDOW for due in stats.values()) - len(sources)
    pause = max(0, min(WINDOW.total_seconds(), wake.timestamp() - time.time()))
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as summary:
        print(f"統計 {len(sources)}件、開発計画 {len(collectors)}件。まとめて確認するため {pause:.1f}秒待機。", file=summary)
        if deferred:
            print(f"同じ配布元への集中を避け、統計 {deferred}件は次回以降に再判定します。", file=summary)
    if pause:
        time.sleep(pause)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as output:
        print("sources=" + json.dumps(sources), file=output)
        print("collectors=" + json.dumps(collectors), file=output)


if __name__ == "__main__":
    plan()
