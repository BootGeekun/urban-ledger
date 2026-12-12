"""Check consecutive collection outcomes against GitHub Actions attempt history."""

from datetime import datetime, timedelta
from itertools import chain
from urllib.parse import urlencode

from collection_failure_signals import (
    CENSUS, DISCOVERY, FAILURES, HISTORY, REGULAR, RETAIL,
    classify_failure, failed_jobs, succeeded_attempts,
)


PAGE_SIZE = 100
# Two weeks cover the weekly check interval for the slowest recurring sources.
LOOKBACK = timedelta(days=14)
EVENTS = {"schedule", "workflow_dispatch"}


def _parents(source, stage):
    if stage in {"plan", "collect", "publish"}:
        return REGULAR, DISCOVERY, HISTORY
    if stage == "access":
        return (DISCOVERY,)
    if source == "development-projects":
        return DISCOVERY, HISTORY
    if source == "census-small-areas":
        return (CENSUS,)
    if source == "retail-rent":
        return REGULAR, RETAIL
    return (REGULAR,)


def _time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def _pages(api, endpoint, key, **query):
    page = 1
    while True:
        params = urlencode({**query, "per_page": PAGE_SIZE, "page": page})
        batch = api("GET", f"{endpoint}?{params}")[key]
        yield from batch
        if len(batch) < PAGE_SIZE:
            return
        page += 1


def _attempts(api, repo, run, default_branch, earliest, current_start, parents):
    actions = f"/repos/{repo}/actions"
    created = f"{earliest:%Y-%m-%dT%H:%M:%SZ}..{current_start:%Y-%m-%dT%H:%M:%SZ}"
    seen = set()
    for workflow in parents:
        runs = _pages(api, f"{actions}/workflows/{workflow}/runs", "workflow_runs",
                      branch=default_branch, created=created)
        for latest in chain(runs, (run,)):
            path = latest.get("path", "").partition("@")[0]
            head_repo = (latest.get("head_repository") or {}).get("full_name", repo)
            run_id = latest["id"]
            if (run_id in seen or path != f".github/workflows/{workflow}" or head_repo.casefold() != repo.casefold()
                    or latest.get("event") not in EVENTS or latest.get("head_branch") != default_branch):
                continue
            seen.add(run_id)
            latest_attempt = latest["run_attempt"]
            first_attempt = latest_attempt
            if run_id == run["id"]:
                first_attempt = min(latest_attempt, run["run_attempt"] - 1)
            for number in range(first_attempt, 0, -1):
                attempt_url = f"{actions}/runs/{run_id}/attempts/{number}"
                detail = latest if number == latest_attempt else api("GET", attempt_url)
                outcome = detail.get("conclusion")
                if outcome not in FAILURES and outcome != "success":
                    continue
                started = _time(detail.get("run_started_at"))
                if started is not None and started >= current_start:
                    continue
                completed = _time(detail.get("updated_at"))
                if completed is not None and completed < earliest:
                    break
                yield workflow, attempt_url, outcome, completed


def _job_completion(job, current_id, earliest, current_start):
    if job.get("id") == current_id:
        return None
    started = _time(job.get("started_at"))
    completed = _time(job.get("completed_at"))
    if (started is not None and started < current_start
            and completed is not None and earliest <= completed <= current_start):
        return completed
    return None


def previous_matches(api, repo, run, job, failed, cause, default_branch, log_for):
    """Return whether the preceding meaningful source-stage attempt failed the same way.

    Use source job completion times so runs containing different matrix jobs can
    overlap without shifting the order of attempts for a particular source.
    """
    if not cause.transient:
        return False
    job = job or {}
    current_start = _time(job.get("started_at") or run.get("run_started_at"))
    if current_start is None:
        return False
    earliest = current_start - LOOKBACK
    target = failed.source, failed.stage
    attempts = sorted(_attempts(api, repo, run, default_branch, earliest, current_start, _parents(*target)),
                      key=lambda attempt: attempt[3] or current_start, reverse=True)
    previous = None
    successful = []
    for workflow, url, outcome, attempt_end in attempts:
        if previous is not None and attempt_end is not None and attempt_end < previous[0]:
            break
        if outcome == "success":
            successful.append((workflow, url, attempt_end))
            continue
        jobs = list(_pages(api, f"{url}/jobs", "jobs"))
        by_id = {item["id"]: item for item in jobs}
        for candidate in failed_jobs(workflow, jobs, outcome):
            if (candidate.source, candidate.stage) != target:
                continue
            if candidate.job_id is None:
                completed = attempt_end if attempt_end and earliest <= attempt_end < current_start else None
            else:
                completed = _job_completion(by_id[candidate.job_id], job.get("id"), earliest, current_start)
            if completed is not None and (previous is None or completed > previous[0]):
                previous = completed, candidate
        for item in jobs:
            if target in succeeded_attempts(workflow, [item]):
                completed = _job_completion(item, job.get("id"), earliest, current_start)
                if completed is not None:
                    successful.append((workflow, None, completed))

    if previous is None:
        return False
    when, candidate = previous
    if candidate.step != failed.step:
        return False
    log = log_for(candidate.job_id) if candidate.job_id is not None and candidate.conclusion != "timed_out" else ""
    if classify_failure(candidate, log) != cause:
        return False
    for workflow, url, completed in successful:
        if completed is not None and completed < when:
            continue
        if url is None:
            return False
        for item in _pages(api, f"{url}/jobs", "jobs"):
            completed = _job_completion(item, job.get("id"), earliest, current_start)
            if completed is not None and completed >= when and target in succeeded_attempts(workflow, [item]):
                return False
    return True
