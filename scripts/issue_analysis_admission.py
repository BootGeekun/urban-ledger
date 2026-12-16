"""Reserve incident analysis attempts using the workflow's existing GitHub run numbers."""

from datetime import datetime, timedelta, timezone
import re
import time

from collection_incident_issues import (
    BOT_ID, BOT_LOGIN, OCCURRENCE, _bot_authored, _bot_incident, _has_marker, _matches, _pages,
)


JST = timezone(timedelta(hours=9))
ANALYSIS = ".github/workflows/analyze-issues.yml"
MARKER = "<!-- collection-analysis:v1 -->"
TITLE = re.compile(r"Issue analysis / (history|incident) / ([1-9][0-9]{0,15})(?: / retry ([1-9][0-9]{0,19}))?")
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


def admit(read, repo, operation, issue, *, run_id, run_number, now, retry_run_id=""):
    """Allow brief GitHub indexing lag. Only the uncached read operations are repeated."""
    for attempt in range(6):
        try:
            return _check(read, repo, operation, issue, run_id, run_number, now, retry_run_id)
        except HistoryPending:
            if attempt == 5:
                raise
            time.sleep(2)


def already_diagnosed(api, repo, issue):
    comments = f"/repos/{repo}/issues/{issue}/comments"
    return any(_bot_authored(row) and _has_marker(row, MARKER) for row in _pages(api, comments))


def _run_history(read, repo, run_number=None):
    """Read a contiguous history starting at this run, or the newest during reconciliation."""
    endpoint = f"/repos/{repo}/actions/workflows/analyze-issues.yml/runs?per_page=100"
    page = 0
    by_number = {}
    number = run_number
    while number is None or number > 0:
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
            if number is None:
                if not by_number:
                    return
                number = max(by_number)
        yield by_number[number]
        number -= 1


def _reservations(history, cutoff, previous=None):
    for row in history:
        when = _stamp(row["created_at"])
        if previous is not None and when > previous:
            raise ValueError("Unexpected analysis run chronology")
        if when < cutoff:
            break
        previous = when
        if row["head_branch"] != "main" or row["event"] != "workflow_dispatch" or not _run_actor(row)[1]:
            continue
        title = row["display_title"]
        if title in PENDING_TITLES:
            raise HistoryPending("Waiting for a prior dispatch title")
        if title in {"Issue analysis / connect / 0", "Issue analysis / probe / 0"}:
            continue
        match = TITLE.fullmatch(title)
        if not match:
            raise ValueError("Unrecognized analysis reservation")
        if match[1] == "incident":
            yield match[2], when, row, match[3]


def pending_incidents(api, repo, *, exclude=()):
    """Find open bot incidents missed by the hand-off. Admission rechecks races before inference."""
    pending = {}
    for item in _pages(api, f"/repos/{repo}/issues", "?state=open"):
        number = item.get("number")
        if (type(number) is not int or not 0 < number <= 9007199254740991 or number in exclude
                or item.get("state") != "open" or item.get("locked") or not _bot_incident(item)
                or "<!-- collection-recovered:" in item["body"] or len(_matches(item, OCCURRENCE)) != 1):
            continue
        if item.get("comments") != 0 and already_diagnosed(api, repo, number):
            continue
        pending[str(number)] = item
    if pending:
        oldest = min(_stamp(item["created_at"]) for item in pending.values())
        history = _run_history(lambda url: api("GET", url), repo)
        for number, when, _, retry in _reservations(history, oldest):
            if not retry and number in pending and when >= _stamp(pending[number]["created_at"]):
                del pending[number]
                if not pending:
                    break
    return list(pending.values())


def _failed_handoff(read, repo, original, retry_run_id):
    """Allow an explicit recovery only if the original run never created a writer job."""
    if (not original or str(original["id"]) != retry_run_id or original.get("path") != ANALYSIS
            or original.get("run_attempt") != 1 or original.get("status") != "completed"
            or original.get("conclusion") != "failure"):
        return False
    result = read(f"/repos/{repo}/actions/runs/{retry_run_id}/attempts/1/jobs?per_page=100")
    jobs = result["jobs"]
    if result["total_count"] != 1 or len(jobs) != 1:
        return False
    job = jobs[0]
    return (job["run_id"] == original["id"] and job["run_attempt"] == 1 and job["name"] == "diagnose"
            and job["status"] == "completed" and job["conclusion"] == "success")


def _check(read, repo, operation, issue, run_id, run_number, now, retry_run_id):
    """Reserve on dispatch, including queued, cancelled and failed attempts.

    The workflow is serialized, but runners are not necessarily granted in order.
    Reading one contiguous window also detects a missing predecessor.
    """
    if operation not in {"incident", "history", "probe"}:
        raise ValueError("Invalid analysis operation")
    if retry_run_id and (operation != "incident" or not re.fullmatch(r"[1-9][0-9]{0,19}", retry_run_id)):
        raise ValueError("Invalid hand-off recovery")
    if run_number < 1:
        raise ValueError("Ambiguous run history")
    current = now.astimezone(JST)
    history = _run_history(read, repo, run_number)
    own = next(history)
    if own.get("display_title") in PENDING_TITLES:
        raise HistoryPending("Waiting for this dispatch to appear")
    created = _stamp(own["created_at"])
    suffix = f" / retry {retry_run_id}" if retry_run_id else ""
    if ((own["id"], own["run_attempt"], own["event"], own["head_branch"], own["path"],
         own["display_title"]) != (run_id, 1, "workflow_dispatch", "main", ANALYSIS,
                                   f"Issue analysis / {operation} / {issue}{suffix}")):
        raise ValueError("Unexpected analysis run")
    login, is_bot = _run_actor(own)
    if (operation == "history" and login != repo.split("/", 1)[0].casefold()
            or operation != "history" and not is_bot):
        raise ValueError("Unexpected analysis run actor")
    if created > current + timedelta(minutes=1) or current - created >= MAX_AGE:
        return "stale dispatch"
    cutoff = current - MAX_AGE
    if operation == "incident":
        item = read(f"/repos/{repo}/issues/{issue}")
        if item.get("state") != "open":
            return "incident no longer open"
        if item.get("locked"):
            return "incident locked"
        if "<!-- collection-recovered:" in (item.get("body") or ""):
            return "incident recovered"
        cutoff = _stamp(item["created_at"])
        if cutoff > created:
            return "issue postdates dispatch"
        if item.get("comments") != 0 and already_diagnosed(lambda _, url: read(url), repo, issue):
            return "already posted"

    original = None
    for reserved, _, row, retry in _reservations(history, cutoff, created):
        if operation != "incident" or reserved != issue:
            continue
        if retry:
            if retry == retry_run_id:
                return "duplicate recovery"
            continue
        if not retry_run_id:
            return "duplicate incident"
        # History is newest first. Only the first ordinary dispatch could have inferred.
        original = row
    if retry_run_id and not _failed_handoff(read, repo, original, retry_run_id):
        return "unverified failed hand-off"
    return None
