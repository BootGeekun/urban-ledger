"""Record failures from trusted default-branch collection runs. Dispatch is read-only."""

from datetime import datetime, timezone
from functools import lru_cache
import json
import os
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from collection_failure_history import previous_matches
from collection_failure_signals import FAILURES, REGULAR, WORKFLOWS, classify_failure, failed_jobs
from collection_incident_issues import BOT_ID, BOT_LOGIN, upsert_issue
from collection_reservation import TIMERS, TITLE, run_history


API_ROOT = "https://api.github.com"
LOG_LIMIT = 512 * 1024


class GitHub:
    def __init__(self, token, repo):
        self.token = token
        self.prefix = f"/repos/{repo}/"
        self.repo = repo
        self.created = []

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
                self.record_creation(result)
            return result

    def record_creation(self, issue):
        """Only a confirmed creation, never a comment, update or replay, can request analysis."""
        number = issue.get("number")
        actor = issue.get("user") or {}
        if (type(number) is not int or not 0 < number < 10**20 or number in self.created
                or "pull_request" in issue or issue.get("state") != "open"
                or (actor.get("id"), actor.get("login"), actor.get("type")) != (BOT_ID, BOT_LOGIN, "Bot")):
            return
        self.created.append(number)
        # Publish as we go so a later sibling failure cannot discard the successful creations.
        if output := os.getenv("GITHUB_OUTPUT"):
            try:
                with open(output, "a", encoding="utf-8") as stream:
                    stream.write(f"created={json.dumps(self.created)}\n")
            except OSError:
                print("::warning::Could not request analysis for a newly created issue.", file=sys.stderr)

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
    if run["conclusion"] not in FAILURES:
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
    for failure in failed_jobs(path, jobs, run["conclusion"]):
        try:
            cause = classify_failure(failure, api.log_for(failure.job_id) if failure.job_id else "")
            key = "|".join((failure.source, failure.stage, failure.step, cause.label))
            stage = f"{failure.stage} / {failure.step}"
            if cause.transient and not previous_matches(
                api, repo, run, by_id.get(failure.job_id), failure, cause, branch, api.log_for
            ):
                action = "wait for a repeated transient failure"
            elif dry_run:
                action = "would open or update an issue"
            else:
                issue = upsert_issue(api, repo, key, failure.source, stage, cause.label, run_id, attempt,
                                     failure.job_id)
                action = f"recorded in issue #{issue['number']}"
            results.append(f"{failure.source} / {stage} / {cause.label}: {action}")
        except (HTTPError, URLError, TimeoutError, OSError) as error:
            # An ambiguous POST may have succeeded. A rerun reads the occurrence marker before writing.
            status = error.code if isinstance(error, HTTPError) else type(error).__name__
            errors.append(f"{failure.source} / {failure.stage} (GitHub API: {status})")
    if errors:
        for row in results:
            print(row)
        raise RuntimeError("Could not report all collection failures: " + ", ".join(errors))
    return results


def audit_scheduler_failures(api, repo, branch):
    """Replay bot failures under the same writer lock and occurrence keys as workflow_run."""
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
                or row["status"] != "completed" or row["conclusion"] not in FAILURES or row["run_attempt"] != 1):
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
    rows = results or ["No reportable collection failure."]
    print("\n".join(rows))
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as output:
            output.write("\n".join(f"- {row}" for row in rows) + "\n")


if __name__ == "__main__":
    main()
