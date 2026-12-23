"""Record collection incidents in GitHub issues using a serialized writer."""

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import subprocess
from urllib.error import HTTPError, URLError

from collection_failure_signals import REGULAR, _failure_lines, failed_jobs
from collection_retry import ISSUE_THRESHOLD


BOT_ID = 41898282
BOT_LOGIN = "github-actions[bot]"
PAGE_SIZE = 100
STORED_MATCH_NOTE = (
    "更新候補のハッシュが同じ対象の保管済み原本と一致しました。今回の更新を保留し、現在の採用版を維持しています。"
    "取り下げの有無は未確認です。公表元の告知と配布ファイル、保管順と採用履歴を照合してください。"
)
INCIDENT = re.compile(r"<!-- collection-incident:v1:[0-9a-f]{64} -->")
OCCURRENCE = re.compile(r"<!-- collection-occurrence:v1:([1-9][0-9]*:[1-9][0-9]*:(?:[1-9][0-9]*|run)) -->")
TARGET = r"([a-z0-9-]+):([a-z0-9-]+):([a-z0-9-]+)"
STAMP = r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z)"
RETRYABLE = re.compile(rf"<!-- collection-retryable:v1:{TARGET}:(retry|denied):{STAMP} -->")
RECOVERED = re.compile(rf"<!-- collection-recovered:v1:{STAMP} -->")

LEGACY_TARGET = "nta-road-maps", "check", "compare-source"
NTA_403 = re.compile(
    r"update_annual_property\.py: (?:"
    r"Unexpected NTA transport response: https://www\.rosenka\.nta\.go\.jp/\S+: HTTP Error 403(?::.*)?"
    r"|HTTP Error 403: NTA refused access to https://www\.rosenka\.nta\.go\.jp/\S+\. No map was verified\.)"
)


@dataclass(frozen=True)
class RetryIssue:
    number: int
    source: str
    stage: str
    step: str
    failed_at: datetime
    body: str
    denied: bool


def _pages(api, endpoint, query=""):
    separator = "&" if query else "?"
    page = 1
    while True:
        items = api("GET", f"{endpoint}{query}{separator}per_page={PAGE_SIZE}&page={page}")
        if not isinstance(items, list):
            raise ValueError("Expected a GitHub API list")
        yield from items
        if len(items) < PAGE_SIZE:
            return
        page += 1


def _bot_authored(item):
    user = item.get("user") or {}
    return user.get("id") == BOT_ID and user.get("login") == BOT_LOGIN and user.get("type") == "Bot"


def _has_marker(item, marker):
    return marker in (item.get("body") or "").splitlines()


def _matches(item, pattern):
    return [match for line in (item.get("body") or "").splitlines() if (match := pattern.fullmatch(line))]


def _incident(key):
    return f"<!-- collection-incident:v1:{hashlib.sha256(key.encode('utf-8')).hexdigest()} -->"


def _numeric_id(value):
    value = str(value)
    if not re.fullmatch(r"[1-9][0-9]*", value):
        raise ValueError("Expected a positive GitHub ID or run attempt")
    return value


def _utc(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return value.astimezone(timezone.utc) if isinstance(value, datetime) and value.utcoffset() is not None else None


def _stamp(value):
    return value.isoformat().removesuffix("+00:00") + "Z"


def _issues_url(repo):
    if not re.fullmatch(r"[A-Za-z0-9_-]+/(?!\.{1,2}$)[A-Za-z0-9_.-]+", repo):
        raise ValueError("Expected a GitHub repository in owner/name form")
    return f"/repos/{repo}/issues"


def _bot_incident(issue):
    return "pull_request" not in issue and _bot_authored(issue) and len(_matches(issue, INCIDENT)) == 1


def _bot_comments(api, issues_url, issue):
    if issue.get("comments") == 0:
        return []
    number = _numeric_id(issue["number"])
    return [comment for comment in _pages(api, f"{issues_url}/{number}/comments") if _bot_authored(comment)]


def _legacy_candidate(issue):
    return _has_marker(issue, _incident("|".join((*LEGACY_TARGET, "validation-failed"))))


def _legacy_failure(api, repo, branch, occurrence):
    """Verify a historical NTA validation marker against its actual public request."""
    run_id, attempt, job_id = occurrence.split(":")
    if job_id == "run":
        return None
    run_id, attempt, job_id = map(int, (run_id, attempt, job_id))
    base = f"/repos/{repo}/actions"
    try:
        run = api("GET", f"{base}/runs/{run_id}/attempts/{attempt}")
        if ((run.get("id"), run.get("run_attempt"), run.get("status")) != (run_id, attempt, "completed")
                or run.get("path") != f".github/workflows/{REGULAR}"
                or run.get("event") not in {"schedule", "workflow_dispatch"}
                or run.get("head_branch") != branch
                or ((run.get("head_repository") or {}).get("full_name") or "").casefold() != repo.casefold()):
            return None
        job = api("GET", f"{base}/jobs/{job_id}")
        if ((job.get("id"), job.get("run_id"), job.get("run_attempt"), job.get("status"), job.get("conclusion"))
                != (job_id, run_id, attempt, "completed", "failure")):
            return None
        matches = failed_jobs(REGULAR, [job], "failure")
        if len(matches) != 1:
            return None
        failure = matches[0]
        if (failure.source, failure.stage, failure.step) != LEGACY_TARGET:
            return None
        lines, exit_code = _failure_lines(failure, api.log_for(job_id))
    except (HTTPError, URLError, OSError):
        # Unavailable records cannot establish historical recovery eligibility.
        return None
    terminal = next((line.strip() for line in reversed(lines) if line.strip()), "")
    if exit_code in {"65", "77"} and NTA_403.fullmatch(terminal):
        return _utc(job.get("completed_at"))
    return None


def _retry_target(issue, legacy):
    if legacy:
        return LEGACY_TARGET
    tags = _matches(issue, RETRYABLE)
    if len(tags) == 1:
        target = tags[0].groups()[:3]
        if _has_marker(issue, _incident("|".join((*target, "retryable")))):
            return target
    return None


def _latest_failure(api, repo, issue, comments, target, *, branch=None, tagged_only=False):
    latest = None
    for item in (issue, *comments):
        occurrences = _matches(item, OCCURRENCE)
        if not occurrences and item is not issue:
            continue
        if len(occurrences) != 1:
            return None
        tags = _matches(item, RETRYABLE)
        if tagged_only and not tags:
            # Pre-migration records never represent four counted failures.
            continue
        if len(tags) == 1 and tags[0].groups()[:3] == target and (when := _utc(tags[0][5])) is not None:
            failure = when, tags[0][4] == "denied"
        elif (not tags and branch is not None
              and (when := _legacy_failure(api, repo, branch, occurrences[0][1])) is not None):
            failure = when, False
        else:
            return None
        latest = failure if latest is None else max(latest, failure)
    return latest


def _recovered_at(issue):
    return max((when for marker in _matches(issue, RECOVERED) if (when := _utc(marker[1])) is not None),
               default=None)


def upsert_issue(api, repo, key, source, stage, cause, run_id, attempt, job_id, *,
                 retryable=False, failed_at=None, branch=None, recovered_since=None, stored_match=False):
    """Record a new occurrence or return its existing or already recovered issue.

    The caller supplies an approved source, stage, and cause summary. The API
    callable accepts a method and REST path, with payload= for writes. Callers
    replay the entire operation after an ambiguous write failure. Retryable
    occurrences require the failed job's actual completion time.
    """
    issues_url = _issues_url(repo)
    run_id, attempt = map(_numeric_id, (run_id, attempt))
    job_id = _numeric_id(job_id) if job_id is not None else None
    target = None
    if retryable:
        target = (source, *stage.split(" / "))
        failed_at = _utc(failed_at)
        if (len(target) != 3 or not re.fullmatch(TARGET, ":".join(target))
                or key != "|".join((*target, "retryable")) or failed_at is None):
            raise ValueError("Expected a retryable source, stage, step and failure completion time")
    incident = _incident(key)
    occurrence = f"<!-- collection-occurrence:v1:{run_id}:{attempt}:{job_id or 'run'} -->"
    run_url = f"https://github.com/{repo}/actions/runs/{run_id}/attempts/{attempt}"
    details = f"[Run {run_id}, attempt {attempt}]({run_url})"
    if job_id is not None:
        job_url = f"https://github.com/{repo}/actions/runs/{run_id}/job/{job_id}"
        details += f" · [Job {job_id}]({job_url})"
    report = f"{details}\n\n{occurrence}"
    if stored_match and cause == "validation-failed" and not retryable:
        report = f"{STORED_MATCH_NOTE}\n\n{report}"
    if retryable:
        disposition = "denied" if cause == "http-403" else "retry"
        guidance = ("公開サイトからアクセスを拒否されたため、この対象の自動照会を保留しました。"
                    "公表元の案内と利用条件を確認し、この対象だけを手動で再確認してください。"
                    if disposition == "denied" else "次の再試行期限以降に確認を続けます。")
        report = f"同じ処理で{ISSUE_THRESHOLD}回以上連続して失敗しました。{guidance}\n\n{report}"
        report += f"\n<!-- collection-retryable:v1:{':'.join(target)}:{disposition}:{_stamp(failed_at)} -->"

    open_issue = None
    for issue in _pages(api, issues_url, "?state=all&sort=created&direction=desc"):
        if not _bot_incident(issue):
            continue
        # A later replay can have better logs. Keep the original occurrence.
        if _has_marker(issue, occurrence):
            return issue
        comments = _bot_comments(api, issues_url, issue)
        if any(_has_marker(comment, occurrence) for comment in comments):
            return issue
        legacy = branch is not None and _legacy_candidate(issue)
        if retryable:
            issue_target = _retry_target(issue, legacy)
            if issue_target is None:
                continue
            if legacy and (issue_target != target
                           or _latest_failure(api, repo, issue, comments, target, branch=branch) is None):
                continue
            recovered = _recovered_at(issue)
            if issue_target == target and recovered is not None and failed_at <= recovered:
                return issue
            if issue_target != target:
                continue
        elif not _has_marker(issue, incident):
            continue
        elif legacy and _latest_failure(api, repo, issue, comments, LEGACY_TARGET, branch=branch) is not None:
            continue
        if issue["state"] == "open" and open_issue is None:
            open_issue = issue

    if retryable and recovered_since is not None and recovered_since():
        # A delayed workflow_run may arrive after the recovery observer.
        return None
    if open_issue is not None:
        body = f"**検出理由** {cause}\n\n{report}" if retryable else report
        api("POST", f"{issues_url}/{open_issue['number']}/comments", payload={"body": body})
        return open_issue
    return api("POST", issues_url, payload={
        "title": f"収集障害 · {source} / {stage} ({cause})",
        "body": f"{incident}\n\n**出典** {source}\n\n**工程** {stage}\n\n**検出理由** {cause}\n\n{report}",
    })


def open_retry_issues(api, repo, *, branch=None, holds_only=False, targets=None):
    """Read open incidents whose bot occurrence history supports automatic recovery."""
    issues_url = _issues_url(repo)
    issues = []
    for issue in _pages(api, issues_url, "?state=open"):
        if issue.get("state") != "open" or not _bot_incident(issue):
            continue
        legacy = (branch is not None or holds_only) and _legacy_candidate(issue)
        target = _retry_target(issue, legacy)
        if target is None or (targets is not None and target not in targets):
            continue
        comments = _bot_comments(api, issues_url, issue)
        failure = _latest_failure(api, repo, issue, comments, target, branch=branch if legacy else None,
                                  tagged_only=legacy and holds_only)
        if failure is None:
            continue
        failed_at, denied = failure
        recovered = _recovered_at(issue)
        if (denied or not holds_only) and (recovered is None or failed_at > recovered):
            issues.append(RetryIssue(issue["number"], *target, failed_at, issue["body"], denied))
    return issues


def access_holds():
    """Scheduled batches must still honor a refusal after Actions evicts the cache."""
    if os.environ.get("CHECK_ACCESS_HOLDS") != "true":
        return set()

    def read(method, endpoint):
        if method != "GET":
            raise ValueError("The scheduler can only read issues")
        return json.loads(subprocess.check_output(["gh", "api", "--method", "GET", endpoint], timeout=20))

    repo = os.environ["GITHUB_REPOSITORY"]
    return {entry.source for entry in open_retry_issues(read, repo, holds_only=True)}


def close_recovered(api, repo, issues, successes, *, dry_run):
    """Close incidents after a later verified successful fetch under the writer lock."""
    issues_url = _issues_url(repo)
    results = []
    for issue in issues:
        recovered = _utc(successes.get((issue.source, issue.stage, issue.step)))
        if recovered is None or recovered <= issue.failed_at:
            continue
        if not dry_run:
            endpoint = f"{issues_url}/{_numeric_id(issue.number)}"
            current = api("GET", endpoint)
            if current.get("state") != "open" or current.get("body") != issue.body or not _bot_incident(current):
                continue
            when = _stamp(recovered)
            body = (f"{issue.body.rstrip()}\n\n同じ出典・工程での取得成功（{when}）を確認したため、自動でクローズしました。"
                    f"\n\n<!-- collection-recovered:v1:{when} -->")
            api("PATCH", endpoint, payload={"state": "closed", "state_reason": "completed", "body": body})
        action = "would close" if dry_run else "closed"
        results.append(f"{issue.source} / {issue.stage}: {action} issue #{issue.number} after a successful fetch")
    return results
