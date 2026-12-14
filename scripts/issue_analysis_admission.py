"""Bound billable attempts using the analysis workflow's existing GitHub run numbers."""

from datetime import datetime, timedelta, timezone
import re
import time


JST = timezone(timedelta(hours=9))
DAILY_LIMIT = 3
ANALYSIS = ".github/workflows/analyze-issues.yml"
TITLE = re.compile(r"Issue analysis / (history|incident) / ([1-9][0-9]{0,15})")
MAX_AGE = timedelta(hours=24)
PENDING_TITLES = (None, "", "Analyze collection issues")


class HistoryPending(ValueError):
    pass


def _stamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("Missing time zone")
    return stamp.astimezone(JST)


def admit(read, repo, operation, issue, *, run_id, run_number, now):
    """Allow brief GitHub indexing lag. Only the uncached read operations are repeated."""
    for attempt in range(6):
        try:
            return _check(read, repo, operation, issue, run_id, run_number, now)
        except HistoryPending:
            if attempt == 5:
                raise
            time.sleep(2)


def _check(read, repo, operation, issue, run_id, run_number, now):
    """Reserve on dispatch, not success. Missing or ambiguous history cannot authorise a call.

    The workflow is serialized, but runners are not necessarily granted in order.
    Count all earlier dispatches, including queued, cancelled and failed attempts.
    Reading one contiguous window also detects a missing predecessor.
    """
    if operation not in {"incident", "history", "probe"}:
        raise ValueError("Invalid analysis operation")
    current = now.astimezone(JST)
    day = current.replace(hour=0, minute=0, second=0, microsecond=0)
    endpoint = f"/repos/{repo}/actions/workflows/analyze-issues.yml/runs?per_page=100"
    rows = read(endpoint)["workflow_runs"]
    by_number = {row["run_number"]: row for row in rows}
    if len(by_number) != len(rows) or run_number < 1:
        raise ValueError("Ambiguous run history")
    own = by_number.get(run_number)
    if not own or own.get("display_title") in PENDING_TITLES:
        raise HistoryPending("Waiting for this dispatch to appear")
    created = _stamp(own["created_at"])
    if ((own["id"], own["run_attempt"], own["event"], own["head_branch"], own["path"],
         own["display_title"]) != (run_id, 1, "workflow_dispatch", "main", ANALYSIS,
                                   f"Issue analysis / {operation} / {issue}")):
        raise ValueError("Unexpected analysis run")
    if created.date() != day.date() or created > current + timedelta(minutes=1):
        return "stale dispatch"
    if operation == "incident":
        item = read(f"/repos/{repo}/issues/{issue}")
        if item.get("state") != "open":
            return "incident no longer open"
        opened = _stamp(item["created_at"])
        if opened > created or current - opened >= MAX_AGE:
            return "outside the new-issue window"

    used = 0
    for number in range(run_number - 1, 0, -1):
        row = by_number.get(number)
        if row is None:
            raise HistoryPending("Incomplete analysis history")
        when = _stamp(row["created_at"])
        if when < current - MAX_AGE:
            break
        if row["head_branch"] != "main" or row["event"] != "workflow_dispatch":
            continue
        title = row["display_title"]
        if title in PENDING_TITLES:
            raise HistoryPending("Waiting for a prior dispatch title")
        if title in {"Issue analysis / connect / 0", "Issue analysis / probe / 0"}:
            continue
        match = TITLE.fullmatch(title)
        if not match:
            raise ValueError("Unrecognized analysis reservation")
        if operation == "incident" and match[2] == issue:
            return "duplicate incident"
        if when >= day:
            used += 1
    if operation != "probe" and used >= DAILY_LIMIT:
        return "daily limit reached"
    return None
