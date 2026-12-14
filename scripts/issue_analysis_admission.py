"""Reserve incident analysis attempts using the workflow's existing GitHub run numbers."""

from datetime import datetime, timedelta, timezone
import re
import time

from collection_incident_issues import BOT_ID, BOT_LOGIN


JST = timezone(timedelta(hours=9))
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


def _run_actor(row):
    actor = row.get("actor") or {}
    login, actor_id = actor.get("login"), actor.get("id")
    if not isinstance(login, str) or not login.strip() or type(actor_id) is not int or actor_id < 1:
        raise ValueError("Missing analysis run actor")
    is_bot = login.casefold() == BOT_LOGIN.casefold()
    if is_bot != (actor_id == BOT_ID):
        raise ValueError("Conflicting analysis run actor")
    return login.casefold(), is_bot


def admit(read, repo, operation, issue, *, run_id, run_number, now):
    """Allow brief GitHub indexing lag. Only the uncached read operations are repeated."""
    for attempt in range(6):
        try:
            return _check(read, repo, operation, issue, run_id, run_number, now)
        except HistoryPending:
            if attempt == 5:
                raise
            time.sleep(2)


def _run_history(read, repo, run_number):
    """Yield a contiguous history starting at this run, loading older pages on demand."""
    endpoint = f"/repos/{repo}/actions/workflows/analyze-issues.yml/runs?per_page=100"
    page = 0
    by_number = {}
    for number in range(run_number, 0, -1):
        while number not in by_number:
            if page and (len(by_number) < 100 or number >= min(by_number)):
                message = ("Waiting for this dispatch to appear" if number == run_number
                           else "Incomplete analysis history")
                raise HistoryPending(message)
            page += 1
            suffix = f"&page={page}" if page > 1 else ""
            rows = read(endpoint + suffix)["workflow_runs"]
            older = {row["run_number"]: row for row in rows}
            if len(older) != len(rows):
                raise ValueError("Ambiguous run history")
            if by_number and older and max(older) >= min(by_number):
                raise HistoryPending("Ambiguous run history across pages")
            by_number = older
        yield by_number[number]


def _check(read, repo, operation, issue, run_id, run_number, now):
    """Reserve on dispatch, including queued, cancelled and failed attempts.

    The workflow is serialized, but runners are not necessarily granted in order.
    Reading one contiguous window also detects a missing predecessor.
    """
    if operation not in {"incident", "history", "probe"}:
        raise ValueError("Invalid analysis operation")
    if run_number < 1:
        raise ValueError("Ambiguous run history")
    current = now.astimezone(JST)
    history = _run_history(read, repo, run_number)
    own = next(history)
    if own.get("display_title") in PENDING_TITLES:
        raise HistoryPending("Waiting for this dispatch to appear")
    created = _stamp(own["created_at"])
    if ((own["id"], own["run_attempt"], own["event"], own["head_branch"], own["path"],
         own["display_title"]) != (run_id, 1, "workflow_dispatch", "main", ANALYSIS,
                                   f"Issue analysis / {operation} / {issue}")):
        raise ValueError("Unexpected analysis run")
    login, is_bot = _run_actor(own)
    if (operation == "history" and login != repo.split("/", 1)[0].casefold()
            or operation != "history" and not is_bot):
        raise ValueError("Unexpected analysis run actor")
    if created > current + timedelta(minutes=1):
        return "stale dispatch"
    if operation == "incident":
        item = read(f"/repos/{repo}/issues/{issue}")
        if item.get("state") != "open":
            return "incident no longer open"
        if item.get("locked"):
            return "incident locked"
        opened = _stamp(item["created_at"])
        if opened > created or current - opened >= MAX_AGE:
            return "outside the new-issue window"

    previous = created
    for row in history:
        when = _stamp(row["created_at"])
        if when > previous:
            raise ValueError("Unexpected analysis run chronology")
        if when < current - MAX_AGE:
            break
        previous = when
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
        if operation == "incident" and match.groups() == ("incident", issue):
            if _run_actor(row)[1]:
                return "duplicate incident"
    return None
