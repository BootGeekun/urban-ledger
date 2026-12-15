"""Check consecutive collection outcomes against GitHub Actions attempt history."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import chain
from urllib.parse import urlencode

from collection_failure_signals import (
    CENSUS, DISCOVERY, FAILURES, FETCH_STEPS, HISTORY, REGULAR, RETAIL,
    classify_failure, failed_jobs, successful_steps,
)
from collection_retry import ISSUE_THRESHOLD, Retry, retry_delay, retry_kind


PAGE_SIZE = 100
# Allow four weekly census checks plus room for delayed or skipped runs.
LOOKBACK = timedelta(days=35)
EVENTS = {"schedule", "workflow_dispatch"}
RECORD_STEPS = {
    "check": "Record the source check retry state",
    "prepare": "Record the source stage result",
    "review": "Record the source stage result",
    "collect": "Record the project collection retry state",
}


class RetryHistoryUnavailable(ValueError):
    """The exact eligibility of the failed attempt cannot be established."""


@dataclass(frozen=True)
class PriorRetry:
    started: datetime
    completed: datetime
    attempt: str
    kind: str
    state: Retry | None
    missing_state: bool


def retry_record_step(failed, job):
    if failed.step in FETCH_STEPS and (name := RECORD_STEPS.get(failed.stage)):
        return next((step for step in job.get("steps") or () if step.get("name") == name), None)
    return None


def _parents(source, stage):
    if stage in {"plan", "collect", "publish"}:
        return REGULAR, DISCOVERY, HISTORY
    if stage == "access":
        return (DISCOVERY,)
    if source == "development-projects":
        return DISCOVERY, HISTORY
    if source == "census-small-areas":
        return CENSUS, REGULAR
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


def _trusted_run(run, repo, workflow, default_branch):
    path = run.get("path", "").partition("@")[0]
    head_repo = (run.get("head_repository") or {}).get("full_name") or ""
    return (path == f".github/workflows/{workflow}" and head_repo.casefold() == repo.casefold()
            and run.get("event") in EVENTS and run.get("head_branch") == default_branch)


def _attempts(api, repo, run, default_branch, earliest, current_start, parents):
    actions = f"/repos/{repo}/actions"
    created = f"{earliest:%Y-%m-%dT%H:%M:%SZ}..{current_start:%Y-%m-%dT%H:%M:%SZ}"
    seen = set()
    for workflow in parents:
        runs = _pages(api, f"{actions}/workflows/{workflow}/runs", "workflow_runs",
                      branch=default_branch, created=created)
        for latest in chain(runs, (run,)):
            run_id = latest["id"]
            if run_id in seen or not _trusted_run(latest, repo, workflow, default_branch):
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
                yield workflow, attempt_url, outcome, started, completed


def _job_interval(job, current_id, earliest, current_start):
    if job.get("id") == current_id:
        return None
    started = _time(job.get("started_at"))
    completed = _time(job.get("completed_at"))
    if (started is not None and completed is not None and started <= completed
            and started < current_start and earliest <= completed <= current_start):
        return started, completed
    return None


def _later_reset(reset, completed):
    return completed if reset is None else max(reset, completed)


def _effective_retry(failures, eligible_at, started):
    return failures == 0 or (eligible_at is not None and started >= eligible_at)


def _could_reach_threshold(retries):
    return len(retries) >= ISSUE_THRESHOLD - 1 or any(row.state or row.missing_state for row in retries)


def _replay(retries, current_start):
    failures = 0
    eligible_at = None
    uncertain = False
    counted_attempts = set()
    for row in sorted(retries, key=lambda retry: (retry.completed, retry.started)):
        if row.attempt in counted_attempts:
            continue
        if row.state:
            failures = row.state.failures
            eligible_at = datetime.fromtimestamp(row.state.due, timezone.utc) if row.state.due else None
            uncertain = False
        elif row.missing_state:
            uncertain = True
        elif _effective_retry(failures, eligible_at, row.started):
            failures += 1
            delay = retry_delay(row.kind, failures)
            eligible_at = row.completed + delay if delay is not None else None
        else:
            continue
        counted_attempts.add(row.attempt)
    if uncertain:
        raise RetryHistoryUnavailable("historical retry timing is unavailable")
    return failures >= ISSUE_THRESHOLD - 1 and _effective_retry(failures, eligible_at, current_start)


def previous_matches(api, repo, run, job, failed, cause, default_branch, log_for, *, read_retry=None):
    """Return whether the current retryable failure counts and reaches the issue threshold.

    Order attempts by source job completion because unrelated matrix jobs can
    finish much later. Measure cooldowns from the last counted job's completion.
    """
    if not cause.transient:
        return False
    job = job or {}
    current_start = _time(failed.started_at or job.get("started_at") or run.get("run_started_at"))
    if current_start is None:
        return False
    earliest = current_start - LOOKBACK
    target = failed.source, failed.stage
    affected_step = (*target, failed.step)
    attempts = sorted(_attempts(api, repo, run, default_branch, earliest, current_start, _parents(*target)),
                      key=lambda attempt: attempt[4] or current_start, reverse=True)
    reset = None
    retries = []
    successful_runs = []
    seen_jobs = set()
    for workflow, url, outcome, attempt_start, attempt_end in attempts:
        if reset is not None and attempt_end is not None and attempt_end <= reset:
            break
        if outcome == "success":
            successful_runs.append((workflow, url, attempt_end))
            continue
        jobs = list(_pages(api, f"{url}/jobs", "jobs"))
        by_id = {item["id"]: item for item in jobs}
        for item in jobs:
            if affected_step in successful_steps(workflow, item):
                interval = _job_interval(item, job.get("id"), earliest, current_start)
                if interval is not None:
                    reset = _later_reset(reset, interval[1])
        for candidate in failed_jobs(workflow, jobs, outcome):
            if (candidate.source, candidate.stage) != target:
                continue
            if candidate.job_id is None:
                if attempt_start is None or attempt_end is None or not earliest <= attempt_end < current_start:
                    continue
                interval = attempt_start, attempt_end
            else:
                if candidate.job_id in seen_jobs:
                    continue
                interval = _job_interval(by_id[candidate.job_id], job.get("id"), earliest, current_start)
            if interval is None or (reset is not None and interval[1] <= reset):
                continue
            if candidate.job_id is not None:
                seen_jobs.add(candidate.job_id)
            log = log_for(candidate.job_id) if candidate.job_id is not None and candidate.conclusion != "timed_out" else ""
            previous_job = by_id.get(candidate.job_id, {})
            same_step = candidate.step == failed.step
            state = read_retry(url, candidate, previous_job, log) if read_retry and same_step else None
            if state and state.stage != candidate.stage:
                # A probe could not change another stage's held state.
                continue
            previous_cause = classify_failure(candidate, log)
            missing_state = (same_step and not state and retry_record_step(candidate, previous_job) is not None
                             and (previous_cause.transient or not log))
            if same_step and (state or missing_state or previous_cause.transient):
                retries.append(PriorRetry(*interval, url, retry_kind(previous_cause.label), state, missing_state))
            elif not previous_cause.transient:
                reset = _later_reset(reset, interval[1])

    retries = [retry for retry in retries if reset is None or retry.started >= reset]
    if not _could_reach_threshold(retries):
        return False

    # Successful runs cannot raise the count. Look at their jobs only if the
    # failed runs supplied enough candidates to reach the threshold.
    for workflow, url, completed in successful_runs:
        if completed is not None and completed <= min(retry.started for retry in retries):
            break
        previous_reset = reset
        for item in _pages(api, f"{url}/jobs", "jobs"):
            interval = _job_interval(item, job.get("id"), earliest, current_start)
            if interval is not None and affected_step in successful_steps(workflow, item):
                reset = _later_reset(reset, interval[1])
        if reset != previous_reset:
            retries = [retry for retry in retries if retry.started >= reset]
            if not _could_reach_threshold(retries):
                return False

    return _replay(retries, current_start)


def _later_jobs(api, actions, latest, run, failed_at):
    run_id = latest["id"]
    latest_attempt = latest["run_attempt"]
    earlier = run["run_attempt"] if run_id == run["id"] else 0
    for number in range(latest_attempt, earlier, -1):
        url = f"{actions}/runs/{run_id}/attempts/{number}"
        detail = latest if number == latest_attempt else api("GET", url)
        conclusion = detail.get("conclusion")
        if conclusion is not None:
            updated = _time(detail.get("updated_at"))
            if updated is not None and updated <= failed_at:
                break
            if conclusion != "success" and conclusion not in FAILURES:
                continue
        # A source job can finish while the workflow is still running other jobs.
        yield from _pages(api, f"{url}/jobs", "jobs")


def later_success(api, repo, run, job, failed, default_branch) -> bool:
    """Check whether a delayed report arrived after a verified recovery."""
    failed_at = _time((job or {}).get("completed_at") or run.get("updated_at"))
    if failed_at is None:
        return False
    actions = f"/repos/{repo}/actions"
    # Include runs created the previous day that could still be checking this source.
    # The date boundary lets an audit reuse the same listings across occurrences.
    earliest = max(failed_at.date() - timedelta(days=1), datetime.now(timezone.utc).date() - LOOKBACK)
    created = f">={earliest:%Y-%m-%d}T00:00:00Z"
    target = failed.source, failed.stage, failed.step
    created_at = _time(run.get("created_at"))
    seen = set()
    for workflow in _parents(*target[:2]):
        runs = _pages(api, f"{actions}/workflows/{workflow}/runs", "workflow_runs",
                      branch=default_branch, created=created)
        if _trusted_run(run, repo, workflow, default_branch) and (created_at is None or created_at.date() < earliest):
            # A rerun keeps the original creation date and might be absent from the list.
            latest = api("GET", f"{actions}/runs/{run['id']}")
            runs = chain((latest,), runs)
        for latest in runs:
            if latest["id"] in seen or not _trusted_run(latest, repo, workflow, default_branch):
                continue
            seen.add(latest["id"])
            for item in _later_jobs(api, actions, latest, run, failed_at):
                if target not in successful_steps(workflow, item):
                    continue
                for step in item.get("steps") or ():
                    started = _time(step.get("started_at") or item.get("started_at"))
                    if (started is not None and started > failed_at
                            and target in successful_steps(workflow, {**item, "steps": [step]})):
                        return True
    return False
