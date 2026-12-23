"""Build bounded analysis evidence from verified collection incidents."""

from dataclasses import dataclass
from datetime import datetime
import hashlib
import re
from urllib.error import HTTPError, URLError

from collection_failure_signals import (
    ANSI, EXIT, FAILURES, KNOWN_EXCEPTIONS, PUBLISH_PROJECT, REGULAR, REVIEW, STAMP as LOG_STAMP,
    TRANSPORT_TEXT, WORKFLOWS, FailedJob, failed_jobs, stored_original_match,
)
from collection_incident_issues import BOT_ID, BOT_LOGIN


ID = r"[1-9][0-9]{0,19}"
STAMP = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z"
INCIDENT = re.compile(r"<!-- collection-incident:v1:([0-9a-f]{64}) -->")
OCCURRENCE = re.compile(rf"<!-- collection-occurrence:v1:({ID}):({ID}):({ID}|run) -->")
RETRYABLE = re.compile(rf"<!-- collection-retryable:v1:([a-z0-9-]{{1,64}}):([a-z0-9-]{{1,64}}):"
                       rf"([a-z0-9-]{{1,64}}):(retry|denied):({STAMP}) -->")
HTTP_STATUS = re.compile(r"http-([45][0-9]{2})")
RETRY_CAUSES = TRANSPORT_TEXT.keys() | {"job-timeout", "retry-source"}
CAUSES = KNOWN_EXCEPTIONS | RETRY_CAUSES | {"job-failed", "validation-failed", "workflow-failed"}
ANALYSIS_REPO = "BootGeekun/urban-ledger"


@dataclass(frozen=True)
class VerifiedIncident:
    facts: dict
    # Bind publication to the issue checked here, without sending its body or hash to OpenAI.
    body_sha256: str


@dataclass(frozen=True)
class HistoricalAttempt:
    run_id: int
    job_id: int
    failed_at: str

    @property
    def occurrence(self):
        return self.run_id, 1, self.job_id


@dataclass(frozen=True)
class HistoricalCase:
    attempt: HistoricalAttempt
    target: tuple[str, str, str]
    cause: str
    observations: dict


@dataclass(frozen=True)
class AttemptEvidence:
    target: tuple[str, str, str]
    workflow: str
    event: str
    conclusion: str
    failed_at: str
    completed_at: str | None
    used_snapshot: bool
    failure: FailedJob | None
    submission_skipped: bool


# Captured from the public issue, Actions metadata and contemporaneous failure observations.
HISTORY = {
    105: HistoricalCase(HistoricalAttempt(49128241410, 151125023945, "2026-12-13T15:32:01Z"),
                        ("nta-road-maps", "check", "compare-source"), "validation-failed",
                        {"http_status": 403, "exit_code": 65}),
    88: HistoricalCase(HistoricalAttempt(48995861013, 150700793243, "2026-12-12T16:10:38Z"),
                       ("collection-scheduler", "control", "admit"), "RuntimeError",
                       {"exit_code": 1, "collection_jobs": "skipped"}),
    76: HistoricalCase(HistoricalAttempt(48967168483, 150609776131, "2026-12-12T11:12:07Z"),
                       ("tokyo-planning-council", "publish", "publisher-token"), "job-failed",
                       {"publisher_error": "publisher-private-key-input-empty",
                        "collection_job": "success", "submission_step": "skipped"}),
}
NTA_REPEAT = HistoricalAttempt(49130485735, 151132221009, "2026-12-13T15:53:26Z")


def _read(api, endpoint, *, snapshot=False):
    try:
        data = api("GET", endpoint)
    except HTTPError as error:
        if snapshot and error.code in {403, 404, 410}:
            return None
        raise ValueError("GitHub evidence is unavailable") from None
    except (URLError, OSError):
        if snapshot:
            return None
        raise ValueError("GitHub evidence is unavailable") from None
    except ValueError:
        raise ValueError("Invalid GitHub evidence") from None
    if not isinstance(data, dict):
        raise ValueError("Invalid GitHub evidence")
    return data


def _one(lines, pattern):
    matches = [match for line in lines if (match := pattern.fullmatch(line))]
    if len(matches) != 1:
        raise ValueError("Expected a single incident field")
    return matches[0]


def checked_body(issue, number, *, historical=False):
    user = issue.get("user")
    body = issue.get("body")
    if (issue.get("number") != number or "pull_request" in issue or not isinstance(user, dict)
            or (user.get("id"), user.get("login"), user.get("type")) != (BOT_ID, BOT_LOGIN, "Bot")
            or issue.get("state") not in (("open", "closed") if historical else ("open",))
            or not isinstance(body, str) or len(body) > 65536):
        raise ValueError("Expected an eligible GitHub Actions collection issue")
    if not historical and (issue.get("locked") or "<!-- collection-recovered:" in body):
        raise ValueError("Expected an unresolved collection issue")
    return body


def _parse_issue(body):
    lines = body.splitlines()
    digest = _one(lines, INCIDENT)[1]
    run_id, attempt, job_id = _one(lines, OCCURRENCE).groups()
    cause = _one(lines, re.compile(r"\*\*検出理由\*\* ([A-Za-z0-9-]{1,64})"))[1]
    if cause not in CAUSES and not HTTP_STATUS.fullmatch(cause):
        raise ValueError("Expected a recognized collection failure cause")
    return lines, digest, (int(run_id), int(attempt), None if job_id == "run" else int(job_id)), cause


def _repository_name(run, key):
    repository = run.get(key)
    name = repository.get("full_name") if isinstance(repository, dict) else None
    return name.casefold() if isinstance(name, str) else None


def _run_level_jobs(api, base):
    jobs = []
    for page in range(1, 11):
        batch = _read(api, f"{base}/jobs?per_page=100&page={page}").get("jobs")
        if not isinstance(batch, list) or not all(isinstance(job, dict) for job in batch):
            raise ValueError("Invalid Actions job metadata")
        jobs.extend(batch)
        if len(batch) < 100:
            return jobs
    raise ValueError("Too many jobs to verify a run-level failure")


def _timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(STAMP, value):
        raise ValueError("Missing or invalid Actions failure time")
    return datetime.fromisoformat(value.removesuffix("Z") + "+00:00")


def _attempt(api, repo, prefix, occurrence, expected=None, snapshot=None):
    run_id, attempt, job_id = occurrence
    base = f"{prefix}/actions/runs/{run_id}/attempts/{attempt}"
    run = _read(api, base, snapshot=snapshot is not None)
    if run is None:
        workflow, event, run_result = REGULAR, "workflow_dispatch", "failure"
    else:
        path = run.get("path")
        event, run_result = run.get("event"), run.get("conclusion")
        if (not isinstance(path, str) or path not in {f".github/workflows/{name}" for name in WORKFLOWS}
                or (run.get("id"), run.get("run_attempt"), run.get("status"), run.get("head_branch"))
                != (run_id, attempt, "completed", "main")
                or any(_repository_name(run, key) != repo.casefold() for key in ("head_repository", "repository"))
                or event not in ("schedule", "workflow_dispatch")
                or not isinstance(run_result, str) or run_result not in FAILURES | {"success"}):
            raise ValueError("Expected a completed collection attempt on this repository's main branch")
        workflow = path.rsplit("/", 1)[1]
        if snapshot and (workflow, event, run_result) != (REGULAR, "workflow_dispatch", "failure"):
            raise ValueError("The Actions attempt differs from its historical record")

    job = _read(api, f"{prefix}/actions/jobs/{job_id}", snapshot=snapshot is not None) if job_id else {}
    failure = None
    if job is None:
        target, conclusion, failed_at, completed_at = expected, "failure", snapshot.failed_at, None
    else:
        if job_id:
            job_result = job.get("conclusion")
            if ((job.get("id"), job.get("run_id"), job.get("run_attempt"), job.get("status"))
                    != (job_id, run_id, attempt, "completed")
                    or not isinstance(job_result, str) or job_result not in FAILURES):
                raise ValueError("Expected the failed job from the recorded Actions attempt")
            jobs = [job]
        else:
            jobs = _run_level_jobs(api, base)
        try:
            failures = failed_jobs(workflow, jobs, run_result)
        except (AttributeError, TypeError):
            raise ValueError("Invalid Actions job metadata") from None
        if len(failures) != 1 or failures[0].job_id != job_id:
            raise ValueError("The occurrence does not match the collection failure")
        failure = failures[0]
        target = failure.source, failure.stage, failure.step
        conclusion = failure.conclusion
        completed_at = job.get("completed_at") or (run or {}).get("updated_at")
        failed_at = failure.completed_at or completed_at
        if snapshot and (target, conclusion, failed_at) != (expected, "failure", snapshot.failed_at):
            raise ValueError("The failed job differs from its historical record")
    _timestamp(failed_at)
    skipped = target[2] == "publisher-token" and any(
        step.get("name") in {PUBLISH_PROJECT, REVIEW} and step.get("conclusion") == "skipped"
        for step in (job or {}).get("steps") or ()
    )
    return AttemptEvidence(target, workflow, event, conclusion, failed_at, completed_at,
                           run is None or job is None, failure, skipped)


def _live_observations(api, failure):
    """Read only the verified failed step's time window. Return fixed codes, never log text."""
    if (not failure or not failure.job_id or not failure.started_at or not failure.completed_at
            or failure.step not in {"publisher-token", "admit", "compare-source"}):
        return {}
    start, end = _timestamp(failure.started_at), _timestamp(failure.completed_at)
    if end < start:
        return {}
    findings = {}
    for raw in api.log_for(failure.job_id).splitlines():
        line = ANSI.sub("", raw)
        stamp = LOG_STAMP.match(line)
        if not stamp or not failure.started_at[:19] <= stamp[1] <= failure.completed_at[:19]:
            continue
        message = line[stamp.end():]
        if exit_match := EXIT.fullmatch(message):
            if exit_match[1] in {"1", "65", "75", "77"}:
                findings["exit_code"] = int(exit_match[1])
            break
        if failure.step == "publisher-token" and message.startswith(
            ("Error: The 'private-key' input must be set to a non-empty string.",
             "##[error]The 'private-key' input must be set to a non-empty string.")
        ):
            findings["publisher_error"] = "publisher-private-key-input-empty"
        elif (failure.step == "admit"
              and message == "RuntimeError: Cannot confirm reservation. No immediate resend."):
            findings["scheduler_error"] = "reservation-unconfirmed-no-resend"
        elif (failure.source == "nta-road-maps" and failure.step == "compare-source"
              and message.startswith("update_annual_property.py: ")
              and (" HTTP Error 403: Forbidden" in message or "HTTP Error 403: NTA refused access" in message)):
            findings["http_status"] = 403
    return findings


def _check_digest(lines, digest, target, cause, completed_at):
    retryable = any(line.startswith("<!-- collection-retryable:") for line in lines)
    if retryable:
        tag = _one(lines, RETRYABLE)
        disposition = "denied" if cause == "http-403" else "retry"
        if ((cause not in RETRY_CAUSES and not HTTP_STATUS.fullmatch(cause))
                or tag.groups()[:4] != (*target, disposition) or _timestamp(tag[5]) != _timestamp(completed_at)):
            raise ValueError("The retry marker does not match the collection failure")
    key = "|".join((*target, "retryable" if retryable else cause))
    if hashlib.sha256(key.encode()).hexdigest() != digest:
        raise ValueError("The incident marker does not match the collection failure")


def evidence(api, repo: str, number: int, *, historical: bool = False) -> VerifiedIncident:
    """Read and verify an issue, returning only fixed labels, timestamps and bounded observations."""
    if (not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_-]+/(?!\.{1,2}$)[A-Za-z0-9_.-]+", repo)
            or type(number) is not int or not 0 < number < 10**20):
        raise ValueError("Expected a repository and a positive issue number")
    case = HISTORY.get(number) if historical and repo.casefold() == ANALYSIS_REPO.casefold() else None
    if historical and case is None:
        raise ValueError("This issue is outside the historical analysis cases")
    prefix = f"/repos/{repo}"
    body = checked_body(_read(api, f"{prefix}/issues/{number}"), number, historical=historical)
    lines, digest, occurrence, cause = _parse_issue(body)
    if case and (occurrence, cause) != (case.attempt.occurrence, case.cause):
        raise ValueError("The issue differs from its historical record")

    result = _attempt(
        api, repo, prefix, occurrence, case.target if case else None, case.attempt if case else None,
    )
    _check_digest(lines, digest, result.target, cause, result.completed_at)
    if ((cause == "job-timeout") != (result.conclusion == "timed_out")
            or (cause == "workflow-failed") != (occurrence[2] is None and result.conclusion != "timed_out")):
        raise ValueError("The detected cause does not match the run outcome")

    basis = ["historical-actions-snapshot" if result.used_snapshot else "github-actions-metadata"]
    observations = {"http_status": int(status[1])} if (status := HTTP_STATUS.fullmatch(cause)) else {}
    if not case:
        if result.submission_skipped:
            observations["submission_step"] = "skipped"
        signals = _live_observations(api, result.failure)
        # Recheck the job, independently of any text in the issue or later comments.
        if cause == "validation-failed" and stored_original_match(
                result.failure, lambda: api.log_for(result.failure.job_id)):
            signals["archive_match"] = "same-slot-digest"
        if any(k in observations and observations[k] != value for k, value in signals.items()):
            raise ValueError("Conflicting failure observations")
        if signals:
            basis.append("verified-step-codes")
            observations.update(signals)
    if case:
        basis.append("historical-failure-observation")
        observations.update(case.observations)
        if number == 105:
            repeat = _attempt(api, repo, prefix, NTA_REPEAT.occurrence, case.target, NTA_REPEAT)
            observations["repeat_check"] = {
                "failed_at": repeat.failed_at,
                "seconds_since_original": int(
                    (_timestamp(repeat.failed_at) - _timestamp(result.failed_at)).total_seconds()),
                "http_status": 403,
                "exit_code": 77,
                "evidence": "historical-actions-snapshot" if repeat.used_snapshot else "github-actions-metadata",
            }

    source, stage, step = result.target
    facts = {"source": source, "stage": stage, "step": step, "cause": cause, "workflow": result.workflow,
             "run_event": result.event, "conclusion": result.conclusion, "failed_at": result.failed_at,
             "evidence": basis, "observations": observations}
    return VerifiedIncident(facts, hashlib.sha256(body.encode()).hexdigest())
