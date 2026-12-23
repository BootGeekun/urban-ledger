"""Extract stable collection outcomes from Actions job metadata and failure logs."""

from dataclasses import dataclass
from pathlib import PurePosixPath
import re

from project_sources import COLLECTOR_DOMAINS
from source_registry import RETRY_ONLY_IDS, SCHEDULED_SOURCE_IDS, SOURCES
from source_update_errors import StoredOriginalMatch, transient_http


REGULAR = "check-data-updates.yml"
CENSUS = "check-census-small-areas.yml"
RETAIL = "update-retail-rent.yml"
DISCOVERY = "collect-development-discovery.yml"
HISTORY = "collect-project-history.yml"
WORKFLOWS = (REGULAR, CENSUS, RETAIL, DISCOVERY, HISTORY)
REGULAR_SOURCES = frozenset((*SCHEDULED_SOURCE_IDS, "invalid-source-selection"))
UPDATE_STAGES = {"check", "prepare", "review"}
FAILURES = {"failure", "timed_out", "startup_failure"}
# The publisher rechecks some files at their official URLs. Public request
# retries apply there, but its approval checks are outside collector repair.
COLLECTOR_STEPS = frozenset({"compare-source", "prepare-update", "confirm-revision", "collect-notices"})
FETCH_STEPS = COLLECTOR_STEPS | {"verify-tables"}
STATISTICS_FETCH_STEPS = FETCH_STEPS - {"collect-notices"}

VERIFIED_ACCESS = "Record verified official source access"
COMPARE = "Compare the official source with the accepted and proposed revisions"
PUBLISH_PROJECT = "Publish the collected project history"
OBSERVER = "Collect changed notices and submit them for review"
HISTORY_OBSERVER = "Collect changed observations and submit them for review"
REVIEW = "Submit the verified data for manual review"
CONFIRM = "Confirm the source revision before rerunning an older review"
TABLE_CHECK = "Check table files against the official source plan before authorizing uploads"
TABLE_ACCESS = "Record verified table access"
PREPARE = "Run set -euo pipefail"
PLANNER = "Select the sources for this run"
ACCESS = "Check the Aichi listings and Nagoya control"
SCHEDULER_STEPS = {
    "control": {"Validate the reservation or recover a stopped chain": "admit"},
    "clock": {"Record the timer completion": "finish-timer"},
    "tick": {"Freeze the batch and wait at most thirteen minutes": "plan-batch",
             "Confirm the current reservation before starting collectors": "confirm-owner",
             "Select statistics due for checking": "select-statistics"},
    "advance": {"Recheck ownership and dispatch one successor": "dispatch"},
    "audit": {"Reconcile missing scheduler incident reports": "audit-incidents"},
}
ATTEMPT_STEPS = {
    **{stage: set(steps) for stage, steps in SCHEDULER_STEPS.items()},
    "check": {COMPARE},
    "prepare": {PREPARE, "Prepare the source update"},
    # A metadata-only plan can pass TABLE_CHECK without reading a public file.
    "review": {REVIEW, CONFIRM, TABLE_ACCESS},
    "collect": {OBSERVER, HISTORY_OBSERVER},
    "publish": {PUBLISH_PROJECT},
    "plan": {PLANNER},
    "access": {ACCESS},
}
KNOWN_STEPS = {
    COMPARE: "compare-source",
    PREPARE: "prepare-update",
    "Prepare the source update": "prepare-update",
    "Restore only the adopted land archives required for preparation": "restore-land-inputs",
    "Identify the shared archive for this source": "identify-archive",
    "Restore statistical tables for this collection": "restore-table-inputs",
    TABLE_CHECK: "verify-tables",
    TABLE_ACCESS: "verify-tables",
    REVIEW: "submit-review",
    OBSERVER: "collect-notices",
    HISTORY_OBSERVER: "collect-notices",
    PUBLISH_PROJECT: "submit-review",
    "Create the repository publishing token": "publisher-token",
    PLANNER: "select-sources",
    **{step: label for steps in SCHEDULER_STEPS.values() for step, label in steps.items()},
    ACCESS: "check-access",
    "Reject an invalid dispatch selection": "validate-dispatch",
    "Check whether 13 hours have elapsed": "check-interval",
    "Recheck the interval after acquiring the source lock": "check-interval",
    "Save the source plan": "save-plan",
    "Locate a previously verified patch": "find-patch",
    "Check for an existing source update PR": "check-proposal",
    "Set up the discovery parser": "install-parser",
    "Install the pinned discovery parser": "install-parser",
    "Install the pinned XLS reader": "install-parser",
    "Install the PDF reader for the Osaka City source check": "install-parser",
    "Install the PDF reader for tabular data": "install-parser",
    "Read the last successful check for this source": "restore-timing-state",
    "Read this source's last timing state": "restore-timing-state",
    "Restore the latest source state before rerunning this stage": "restore-timing-state",
    "Record the source stage result": "set-check-interval",
    "Record the completed project collection": "save-timing-state",
    "Save the retry separately from successful checks": "save-timing-state",
    "Restore the previous attempt before recording a rerun": "restore-timing-state",
    "Defer the next check after NTA refused access": "set-check-interval",
    "Save the refusal separately from successful checks": "save-timing-state",
    "Restore the residential Excel observation": "restore-observation",
    "Retain the residential Excel observation": "save-observation",
    "Check for a validation failure in this source revision": "check-hold",
    "Show the run that requires source review": "show-held-revision",
    "Set the next check interval": "set-check-interval",
    "Record the source check retry state": "set-check-interval",
    "Record the project collection retry state": "prepare-result",
    "Prepare the check result": "prepare-result",
    "Record success or keep the source eligible to retry": "save-timing-state",
    "Save this source's timing state": "save-timing-state",
    CONFIRM: "confirm-revision",
    "Hold this invalid revision for manual review": "hold-revision",
    "Mark the completed update": "mark-update",
    "Resume the normal check interval": "save-timing-state",
    "Set up job": "setup-job",
    "Complete job": "complete-job",
}
ACTION_STEPS = {
    "checkout": "checkout",
    "setup-python": "setup-python",
    "download-artifact": "download-artifact",
    "upload-artifact": "upload-artifact",
    "cache/restore": "restore-cache",
    "cache/save": "save-cache",
}
ACTION_STEP = re.compile(r"(?:Post )?Run actions/([a-z/-]+)@[a-zA-Z0-9._-]+")
MATRIX_JOB = re.compile(r"(check|collect) \(([a-z0-9-]+)\)")


@dataclass(frozen=True)
class FailedJob:
    job_id: int | None
    source: str
    stage: str
    step: str
    conclusion: str
    started_at: str | None = None
    completed_at: str | None = None


@dataclass(frozen=True)
class Cause:
    label: str
    transient: bool = False


def _job_target(workflow, name):
    parts = name.split(" / ")
    if workflow == REGULAR:
        if name in SCHEDULER_STEPS:
            return "collection-scheduler", name
        if len(parts) == 2 and (matrix := MATRIX_JOB.fullmatch(parts[0])):
            kind, source = matrix.groups()
            if kind == "check" and source in (*REGULAR_SOURCES, *RETRY_ONLY_IDS) and parts[1] in UPDATE_STAGES:
                return source, parts[1]
        if parts[0] != "development-projects":
            return None
        parts = parts[1:]
    elif workflow in {CENSUS, RETAIL}:
        caller, source = ("check", "census-small-areas") if workflow == CENSUS else ("update", "retail-rent")
        if len(parts) == 2 and parts[0] == caller and parts[1] in UPDATE_STAGES:
            return source, parts[1]
        return None
    elif workflow == HISTORY:
        # Until this workflow became a wrapper, its own matrix ran the collector.
        if parts[0] == "collect":
            parts = parts[1:]

    # Older runs combined collection and publication in the matrix job itself.
    if len(parts) in (1, 2) and (matrix := MATRIX_JOB.fullmatch(parts[0])):
        stage = parts[1] if len(parts) == 2 else "collect"
        if matrix[1] == "collect" and matrix[2] in COLLECTOR_DOMAINS and stage in {"collect", "publish"}:
            return matrix[2], stage
    if len(parts) == 1:
        if parts[0] == "aichi-access":
            return "aichi-eia", "access"
        if parts[0] == "plan":
            return "development-projects", "plan"
    return None


def _workflow_target(workflow):
    return {
        REGULAR: "public-data-sources",
        CENSUS: "census-small-areas",
        RETAIL: "retail-rent",
        DISCOVERY: "development-projects",
        HISTORY: "development-projects",
    }[workflow], "workflow"


def _steps(job):
    return sorted(job.get("steps") or (), key=lambda step: step.get("number", 0))


def _step_label(name, stage):
    if name == PREPARE and stage != "prepare":
        return "job"
    if name in KNOWN_STEPS:
        return KNOWN_STEPS[name]
    action = ACTION_STEP.fullmatch(name)
    return ACTION_STEPS.get(action[1], "job") if action else "job"


def successful_steps(workflow, job):
    """A PR submission cannot prove recovery of a skipped revision check."""
    workflow = PurePosixPath(workflow).name
    if workflow not in WORKFLOWS or job.get("conclusion") not in {"success", *FAILURES}:
        return set()
    target = _job_target(workflow, job.get("name", ""))
    if not target:
        return set()
    # A later GitHub failure does not undo a completed download. A successful
    # exit after the application period ended does not prove a download either.
    steps = _steps(job)
    access = next((step for step in steps if step.get("name") == VERIFIED_ACCESS), None)
    if access is not None and access.get("conclusion") != "success":
        return set()
    return {(*target, _step_label(step["name"], target[1])) for step in steps
            if step.get("conclusion") == "success" and step.get("name") in ATTEMPT_STEPS[target[1]]
            and (job["conclusion"] == "success" or _step_label(step["name"], target[1]) in FETCH_STEPS)}


def succeeded_attempts(workflow, jobs):
    """Compatibility view of successful jobs, grouped by collection stage."""
    return {target[:2] for job in jobs if job.get("conclusion") == "success"
            for target in successful_steps(workflow, job)}


def failed_jobs(workflow, jobs, run_conclusion):
    """Return real failures and use a run-level failure if GitHub supplied no failed job."""
    workflow = PurePosixPath(workflow).name
    if workflow not in WORKFLOWS or run_conclusion not in FAILURES:
        return []
    failures = []
    seen_failure = False
    for job in jobs:
        conclusion = job.get("conclusion")
        if conclusion not in FAILURES:
            continue
        seen_failure = True
        name = job.get("name", "")
        if workflow == RETAIL and name == "verify":
            # The offline verifier is unrelated to collection.
            continue
        source, stage = _job_target(workflow, name) or _workflow_target(workflow)
        steps = _steps(job)
        step = next((entry for entry in steps if entry.get("conclusion") in FAILURES), None)
        if step is None and conclusion == "timed_out":
            step = next((entry for entry in steps if entry.get("conclusion") == "cancelled"
                         and entry.get("started_at")), None)
        step = step or {}
        failures.append(FailedJob(job.get("id"), source, stage, _step_label(step.get("name", ""), stage),
                                  conclusion, step.get("started_at"), step.get("completed_at")))
    if not seen_failure and run_conclusion in FAILURES:
        source, stage = _workflow_target(workflow)
        failures.append(FailedJob(None, source, stage, "job", run_conclusion))
    return failures


# Parse only terminal Python exceptions and the collectors' own fatal stderr lines.
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
STAMP = re.compile(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?Z ")
EXIT = re.compile(r"##\[error\]Process completed with exit code ([1-9]\d*)\.?")
EXCEPTION = re.compile(r"(?:[A-Za-z_][A-Za-z0-9_]*\.)*([A-Za-z_][A-Za-z0-9_]*)(?::\s?(.*))?")
FATAL_PREFIX = re.compile(
    r"(?:Project history review failed|Source update review (?:failed|can be retried)|"
    r"project_collection_schedule\.py: error|(?:land|table)_updates\.py|(?:check|prepare|update)_[a-z_]+\.py): (.*)"
)
COLLECTOR_WRAPPER = re.compile(
    r"Project history review failed: Command \[.+, 'scripts/collect_(?:project_history|development_discovery)\.py',"
    r" .+\] returned non-zero exit status [1-9]\d*\."
)
HTTP_ERROR = re.compile(r"HTTP Error ([45][0-9]{2})(?::|$)")
TRANSPORT_TEXT = {
    "connection-reset": r"(?:\[Errno 104\] )?Connection reset by peer",
    "connection-refused": r"(?:\[Errno 111\] )?Connection refused",
    "connection-aborted": r"(?:\[Errno 103\] )?Software caused connection abort",
    "dns-temporary": r"(?:\[Errno -3\] )?Temporary failure in name resolution",
    "transport-timeout": r"(?:\[Errno 110\] )?(?:timed out|The read operation timed out|Connection timed out)",
    "incomplete-response": r"IncompleteRead\([0-9]+ bytes read(?:, [0-9]+ more expected)?\)|"
                           r"Remote end closed connection without response",
}
TRANSPORT_TYPES = {
    "TimeoutError": "transport-timeout",
    "ConnectionResetError": "connection-reset",
    "ConnectionRefusedError": "connection-refused",
    "ConnectionAbortedError": "connection-aborted",
    "IncompleteRead": "incomplete-response",
    "RemoteDisconnected": "incomplete-response",
}
KNOWN_EXCEPTIONS = {
    "AssertionError", "CalledProcessError", "FileNotFoundError", "HTTPError", "ImportError", "IndexError",
    "JSONDecodeError", "KeyError", "LocalUpdateError", "ManualReview", "ModuleNotFoundError", "OSError",
    "PermissionError", "RuntimeError", "SSLCertVerificationError", "SSLError", "TypeError", "UnicodeDecodeError",
    "UpdateError", "URLError", "ValueError", "XLRDError", "BadZipFile", "ParseError",
}


def _failure_lines(job, log, *, require_stamp=False):
    """Select the failed step's output, excluding earlier shell groups and cleanup."""
    lines = []
    for raw in log.splitlines():
        line = ANSI.sub("", raw)
        stamp = STAMP.match(line)
        if stamp:
            when = stamp[1]
            if ((job.started_at and when < job.started_at[:19])
                    or (job.completed_at and when > job.completed_at[:19])):
                if require_stamp:
                    lines.clear()
                continue
            line = line[stamp.end():]
        elif require_stamp:
            lines.clear()
            continue
        if line.startswith("##[group]"):
            lines.clear()
        elif exit_marker := EXIT.fullmatch(line):
            return lines, exit_marker[1]
        elif require_stamp or not line.startswith("##["):
            lines.append(line)
    return lines, None


def stored_original_match(job, read_log):
    """Require a clocked, terminal signal from a known archive comparison in the failed step."""
    from land_sources import SERIES
    from table_registry import TABLES

    if not (job and job.job_id and job.conclusion == "failure" and job.started_at and job.completed_at):
        return False
    if job.source in SERIES:
        expected = {
            ("prepare", "prepare-update"): SOURCES[job.source].prepare_script,
            ("review", "confirm-revision"): "land_updates.py",
        }
    elif job.source in TABLES:
        expected = {("review", "verify-tables"): "table_updates.py"}
    else:
        return False
    expected[("review", "submit-review")] = "Source update review failed"
    prefix = expected.get((job.stage, job.step))
    if not prefix:
        return False
    lines, code = _failure_lines(job, read_log(), require_stamp=True)
    return (code == "65" and len(lines) >= 2 and lines[-2].startswith(prefix + ": ")
            and lines[-1] == StoredOriginalMatch.signal)


def _transport_cause(message):
    if http := HTTP_ERROR.match(message):
        code = int(http[1])
        return Cause(f"http-{code}", transient_http(code))
    if message.startswith("<urlopen error ") and message.endswith(">"):
        message = message[len("<urlopen error "):-1]
    for label, pattern in TRANSPORT_TEXT.items():
        if re.fullmatch(pattern, message):
            return Cause(label, True)
    return None


def _exception_cause(name, message):
    if name in TRANSPORT_TYPES:
        return Cause(TRANSPORT_TYPES[name], True)
    if name in {"HTTPError", "OSError", "RetrySource", "URLError"}:
        if cause := _transport_cause(message):
            return cause
    if name in KNOWN_EXCEPTIONS:
        return Cause(name)
    return Cause("job-failed")


def _terminal_cause(job, lines):
    terminal = next((line for line in reversed(lines) if line.strip()), "")
    if job.stage == "collect" and COLLECTOR_WRAPPER.fullmatch(terminal):
        # The collector writes its fatal stderr before the wrapper reports its exit code.
        tail = [line for line in lines if line.strip()]
        if len(tail) > 1:
            if tail[-2].startswith(f"{job.source}: "):
                return _transport_cause(tail[-2][len(job.source) + 2:])
            terminal = tail[-2]
    if fatal := FATAL_PREFIX.fullmatch(terminal):
        return _transport_cause(fatal[1])
    if (exception := EXCEPTION.fullmatch(terminal)) and "Traceback (most recent call last):" in lines:
        return _exception_cause(exception[1], exception[2] or "")
    return None


def classify_failure(job, log=""):
    """Return an allowlisted cause without publishing exception messages or log excerpts."""
    if job.conclusion == "timed_out":
        return Cause("job-timeout", True)
    if job.job_id is None:
        return Cause("workflow-failed")

    lines, exit_code = _failure_lines(job, log)
    public_request = job.step in FETCH_STEPS
    if public_request and exit_code == "124":
        return Cause("transport-timeout", True)
    # Authenticated GitHub operations and the subscription-only appraisal API
    # require intervention on 403. Only public fetches use the refusal policy.
    public_request &= not (job.source == "appraisal-roads" and job.stage == "prepare")
    terminal = _terminal_cause(job, lines)
    if public_request and (exit_code == "77" or (terminal and terminal.label == "http-403")
                           or (job.source == "nta-road-maps" and exit_code == "65" and any(
                               line.startswith("update_annual_property.py: Unexpected NTA transport response:")
                               and "HTTP Error 403:" in line for line in lines))):
        return Cause("http-403", True)
    if terminal and terminal.transient:
        return terminal
    if exit_code == "65" and (job.step in STATISTICS_FETCH_STEPS or job.step == "submit-review"):
        return Cause("validation-failed")
    if terminal:
        return terminal
    if exit_code == "75" and job.step in STATISTICS_FETCH_STEPS:
        return Cause("retry-source", True)
    return Cause("job-failed")
