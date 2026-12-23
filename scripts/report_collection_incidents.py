"""Record failures from trusted default-branch collection runs. Dispatch is read-only."""

from datetime import datetime, timezone
from functools import lru_cache
import json
import os
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from collection_failure_history import RetryHistoryUnavailable, later_success, previous_matches, retry_record_step
from collection_failure_signals import (
    ANSI, FAILURES, FETCH_STEPS, REGULAR, STAMP, WORKFLOWS, Cause, classify_failure, failed_jobs,
    stored_original_match, successful_steps,
)
from collection_incident_issues import BOT_ID, BOT_LOGIN, close_recovered, open_retry_issues, upsert_issue
from collection_retry import ISSUE_THRESHOLD, Retry
from collection_reservation import TIMERS, TITLE, run_history
from issue_analysis_admission import pending_incidents
from source_registry import timing_source


API_ROOT = "https://api.github.com"
LOG_LIMIT = 512 * 1024
RETRY_SAVE_STEPS = {
    "Save this source's timing state", "Save the retry separately from successful checks",
    "Record success or keep the source eligible to retry",
}
RETRY_LOG_PREFIX = "Collection retry state: "


class GitHub:
    def __init__(self, token, repo):
        self.token = token
        self.prefix = f"/repos/{repo}/"
        self.repo = repo
        self.candidates = []

    def request(self, method, endpoint, payload=None, headers=None):
        if not endpoint.startswith(self.prefix):
            raise ValueError("Expected an endpoint in the current repository")
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(API_ROOT + endpoint, method=method, data=data, headers={
            "Accept": "application/vnd.github+json", "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28", **(headers or {}),
        })
        # Job logs redirect to signed storage URLs. Only api.github.com gets the token.
        request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        return urlopen(request, timeout=25)

    @lru_cache(maxsize=160)
    def _actions_metadata(self, endpoint):
        with self.request("GET", endpoint) as response:
            return json.load(response)

    def __call__(self, method, endpoint, *, payload=None):
        if method == "GET" and endpoint.startswith(self.prefix + "actions/"):
            return self._actions_metadata(endpoint)
        with self.request(method, endpoint, payload) as response:
            result = json.load(response)
            if method == "POST" and endpoint == self.prefix + "issues" and response.status == 201:
                self.queue_analysis(result)
            return result

    def queue_analysis(self, issue):
        """Forward only the ID of a created or reconciled GitHub Actions incident."""
        number = issue.get("number")
        actor = issue.get("user") or {}
        if (type(number) is not int or not 0 < number <= 9007199254740991 or number in self.candidates
                or "pull_request" in issue or issue.get("state") != "open"
                or (actor.get("id"), actor.get("login"), actor.get("type")) != (BOT_ID, BOT_LOGIN, "Bot")):
            return
        self.candidates.append(number)
        # Publish as we go so a later sibling failure cannot discard the successful creations.
        if output := os.getenv("GITHUB_OUTPUT"):
            try:
                with open(output, "a", encoding="utf-8") as stream:
                    stream.write(f"candidates={json.dumps(self.candidates)}\n")
            except OSError:
                print("::warning::Could not request incident analysis.", file=sys.stderr)

    @lru_cache(maxsize=12)
    def log_for(self, job_id):
        if not job_id:
            return ""
        try:
            with self.request("GET", f"{self.prefix}actions/jobs/{int(job_id)}/logs",
                              headers={"Range": f"bytes=-{LOG_LIMIT}"}) as response:
                # A server can ignore Range. Bound memory and keep the tail for cleanup/failure steps.
                tail = b""
                for chunk in iter(lambda: response.read(LOG_LIMIT), b""):
                    tail = (tail + chunk)[-LOG_LIMIT:]
                return tail.decode("utf-8", errors="replace")
        except (HTTPError, URLError, TimeoutError, ConnectionError, OSError):
            print(f"Job {job_id}: logs unavailable, using Actions metadata.", file=sys.stderr)
            return ""


def positive_id(value):
    if not re.fullmatch(r"[1-9][0-9]*", str(value)):
        raise ValueError("Expected a positive run ID and attempt")
    return int(value)


def saved_retry_step(job):
    return any(step.get("name") in RETRY_SAVE_STEPS and step.get("conclusion") == "success"
               for step in job.get("steps") or ())


def retry_applies(retry, failure):
    return retry.stage == failure.stage or (retry.early and not retry.due
                                            and "collect" not in {retry.stage, failure.stage})


def recorded_retry(api, repo, branch, run_id, attempt, failure, job):
    """Read this attempt's exact decision, including Retry-After and manual probes."""
    if failure.step not in FETCH_STEPS:
        return None
    if not saved_retry_step(job):
        return None
    name = failure.source if failure.stage == "collect" else timing_source(failure.source)
    suffix = f"{name}-{run_id}-{attempt}-"
    prefix = ("project-collection-retry-v1-" + suffix if failure.stage == "collect"
              else "source-check-v1-" + suffix + "initial-")
    ref = f"refs/heads/{branch}"
    query = urlencode({"ref": ref, "key": prefix + "r2-", "sort": "created_at", "direction": "desc"})
    try:
        records = api("GET", f"/repos/{repo}/actions/caches?{query}")["actions_caches"]
        if not isinstance(records, list):
            raise ValueError("Expected cache records")
    except (KeyError, TypeError, ValueError, URLError, OSError):
        print("::warning::Retry cache unavailable. Checking the timing step log.", file=sys.stderr)
        return None
    now = datetime.now(timezone.utc).timestamp()
    newest_first = sorted((row for row in records if isinstance(row, dict)),
                          key=lambda row: str(row.get("created_at", "")), reverse=True)
    for entry in newest_first:
        key = entry.get("key")
        if entry.get("ref") == ref and isinstance(key, str) and key.startswith(prefix):
            retry = Retry.decode(key[len(prefix):], now)
            if retry and retry_applies(retry, failure):
                return retry
    return None


def logged_retry(failure, job, log):
    """Read an exact decision only from the completed timing script's log group."""
    step = retry_record_step(failure, job)
    if not (step and step.get("conclusion") == "success" and failure.completed_at
            and step.get("started_at") and step.get("completed_at")):
        return None
    try:
        end_of_fetch, started, completed = map(datetime.fromisoformat, (
            failure.completed_at, step["started_at"], step["completed_at"],
        ))
    except (TypeError, ValueError):
        return None
    if any(stamp.tzinfo is None for stamp in (end_of_fetch, started, completed)) or not end_of_fetch <= started <= completed:
        return None

    argument = '"$GITHUB_JOB"' if failure.stage in {"prepare", "review"} else failure.stage
    command = f"##[group]Run python3 -B scripts/record_collection_retry.py {argument}"
    start_epoch, end_epoch = int(started.timestamp()), int(completed.timestamp())
    first_stamp = started.astimezone(timezone.utc).isoformat()[:19]
    last_stamp = completed.astimezone(timezone.utc).isoformat()[:19]
    records = []
    in_group = False
    for raw in log.splitlines():
        line = ANSI.sub("", raw)
        if not (stamp := STAMP.match(line)) or not first_stamp <= stamp[1] <= last_stamp:
            continue
        line = line[stamp.end():]
        if line.startswith("##[group]"):
            in_group = line == command
            if in_group:
                records.clear()
        elif in_group and line.startswith(RETRY_LOG_PREFIX):
            records.append(line.removeprefix(RETRY_LOG_PREFIX))
    if len(records) != 1:
        return None
    retry = Retry.decode(records[0], end_epoch)
    if retry and retry_applies(retry, failure) and (retry.early or start_epoch <= retry.last):
        return retry
    return None


def recover(api, repo, branch, path, jobs, dry_run):
    successes = {}
    for job in jobs:
        if not (when := job.get("started_at")):
            continue
        for target in successful_steps(path, job):
            stamp = datetime.fromisoformat(when)
            successes[target] = max(successes.get(target, stamp), stamp)
    if not successes:
        return []
    issues = open_retry_issues(api, repo, branch=branch, targets=successes)
    return close_recovered(api, repo, issues, successes, dry_run=dry_run)


def report(api, repo, branch, run_id, attempt, *, dry_run):
    run_id, attempt = positive_id(run_id), positive_id(attempt)
    base = f"/repos/{repo}/actions/runs/{run_id}/attempts/{attempt}"
    run = api("GET", base)
    path = run.get("path")
    if (path not in {f".github/workflows/{name}" for name in WORKFLOWS}
            or (run.get("head_repository") or {}).get("full_name") != repo
            or run.get("head_branch") != branch or run.get("event") not in {"schedule", "workflow_dispatch"}
            or (run.get("id"), run.get("run_attempt"), run.get("status")) != (run_id, attempt, "completed")):
        raise ValueError("Expected a completed collection attempt from the default branch of this repository")
    if run["conclusion"] not in FAILURES and run["conclusion"] != "success":
        return []

    jobs = []
    page = 1
    while True:
        batch = api("GET", f"{base}/jobs?per_page=100&page={page}")["jobs"]
        jobs.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    by_id = {job["id"]: job for job in jobs}
    results = []
    errors = []

    def history_retry(url, failure, job, log):
        _, historical_run, _, historical_attempt = url.rsplit("/", 3)
        return (recorded_retry(api, repo, branch, historical_run, historical_attempt, failure, job)
                or logged_retry(failure, job, log))

    for failure in failed_jobs(path, jobs, run["conclusion"]):
        try:
            job = by_id.get(failure.job_id) or {}
            retry = recorded_retry(api, repo, branch, run_id, attempt, failure, job)
            log = "" if retry or not failure.job_id else api.log_for(failure.job_id)
            retry = retry or logged_retry(failure, job, log)
            if retry:
                cause = Cause(f"http-{retry.status}" if retry.status else "retry-source", True)
                notify = retry.reportable
            else:
                if not log and failure.step in FETCH_STEPS and failure.conclusion != "timed_out":
                    errors.append(f"{failure.source} / {failure.stage} (no timing marker or failure log)")
                    continue
                cause = classify_failure(failure, log)
                timing = retry_record_step(failure, job)
                if cause.transient and timing and (timing.get("conclusion") in {"success", "failure"}
                                                   or saved_retry_step(job)):
                    raise RetryHistoryUnavailable("recorded retry timing is unavailable")
                notify = not cause.transient or previous_matches(
                    api, repo, run, job, failure, cause, branch, api.log_for, read_retry=history_retry)
            key = "|".join((failure.source, failure.stage, failure.step,
                            "retryable" if cause.transient else cause.label))
            stage = f"{failure.stage} / {failure.step}"
            if not notify:
                action = ("not counted again during cooldown" if retry and retry.early else
                          f"wait for failure {ISSUE_THRESHOLD}")
            elif dry_run:
                action = "would open or update an issue"
            else:
                issue = upsert_issue(api, repo, key, failure.source, stage, cause.label, run_id, attempt,
                                     failure.job_id, retryable=cause.transient, branch=branch,
                                     stored_match=(cause.label == "validation-failed"
                                                   and stored_original_match(failure, lambda: log)),
                                     failed_at=job.get("completed_at") or run.get("updated_at"),
                                     recovered_since=lambda: later_success(api, repo, run, job, failure, branch))
                action = f"recorded in issue #{issue['number']}" if issue else "already recovered"
            results.append(f"{failure.source} / {stage} / {cause.label}: {action}")
        except RetryHistoryUnavailable as error:
            errors.append(f"{failure.source} / {failure.stage} ({error})")
        except (HTTPError, URLError, TimeoutError, OSError) as error:
            # An ambiguous POST may have succeeded. A rerun reads the occurrence marker before writing.
            status = error.code if isinstance(error, HTTPError) else type(error).__name__
            errors.append(f"{failure.source} / {failure.stage} (GitHub API: {status})")
    # A mixed matrix may have restored one source even if a sibling failed.
    results.extend(recover(api, repo, branch, path, jobs, dry_run))
    if errors:
        for row in results:
            print(row)
        raise RuntimeError("Could not report all collection failures: " + ", ".join(errors))
    return results


def audit_scheduler_failures(api, repo, branch):
    """Replay failed runs and completed batches under the workflow_run writer lock."""
    path = f".github/workflows/{REGULAR}"
    if (os.environ["GITHUB_EVENT_NAME"] != "schedule" or os.environ["GITHUB_RUN_ATTEMPT"] != "1"
            or os.environ["GITHUB_WORKFLOW_REF"] != f"{repo}/{path}@refs/heads/{branch}"):
        raise ValueError("Expected the scheduled default-branch collection audit")
    results = []
    errors = []
    for row in sorted(run_history(datetime.now(timezone.utc)), key=lambda item: item["run_number"]):
        actor = row.get("actor") or {}
        match = TITLE.fullmatch(row.get("display_title") or "")
        if (not match or int(match[2]) not in (0, *TIMERS) or row["path"] != path
                or (actor.get("login"), actor.get("id")) != (BOT_LOGIN, BOT_ID)
                or (row.get("head_repository") or {}).get("full_name") != repo
                or row["head_branch"] != branch or row["event"] != "workflow_dispatch"
                or row["status"] != "completed" or row["run_attempt"] != 1
                or (row["conclusion"] not in FAILURES
                    and not (row["conclusion"] == "success" and int(match[2]) == 0))):
            continue
        try:
            results.extend(report(api, repo, branch, row["id"], 1, dry_run=False))
        except (RuntimeError, ValueError, URLError, OSError):
            errors.append(str(row["id"]))
    if errors:
        raise RuntimeError("Could not reconcile scheduler runs " + ", ".join(errors))
    return results


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    event = os.environ["GITHUB_EVENT_NAME"]
    branch = os.environ["DEFAULT_BRANCH"]
    api = GitHub(os.environ["GH_TOKEN"], repo)
    if event == "schedule":
        results = audit_scheduler_failures(api, repo, branch)
    elif event in {"workflow_dispatch", "workflow_run"}:
        results = report(api, repo, branch, os.environ["RUN_ID"], os.environ["ATTEMPT"],
                         dry_run=event == "workflow_dispatch")
    else:
        raise ValueError("Unexpected event")
    # Reconcile after processing recoveries. Do not rely on another failure to find older incidents.
    if event == "schedule" or (event == "workflow_run" and results):
        try:
            for item in pending_incidents(api, repo, exclude=api.candidates):
                api.queue_analysis(item)
        except (OSError, URLError, ValueError, TypeError, KeyError) as exc:
            print(f"::warning::Open incident analysis check incomplete ({type(exc).__name__}).", file=sys.stderr)
    rows = results or ["No reportable collection failure."]
    print("\n".join(rows))
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as output:
            output.write("\n".join(f"- {row}" for row in rows) + "\n")


if __name__ == "__main__":
    main()
