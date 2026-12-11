"""Record collection incidents in GitHub issues using a serialized writer."""

import hashlib
import re


BOT_ID = 41898282
BOT_LOGIN = "github-actions[bot]"
PAGE_SIZE = 100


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


def _numeric_id(value):
    value = str(value)
    if not re.fullmatch(r"[1-9][0-9]*", value):
        raise ValueError("Expected a positive GitHub ID or run attempt")
    return value


def upsert_issue(api, repo, key, source, stage, cause, run_id, attempt, job_id):
    """Return the issue recording this occurrence, posting only on a new occurrence.

    The caller supplies an approved source, stage, and cause summary. The API
    callable accepts a method and REST path, with payload= for writes. Callers
    replay the entire operation after an ambiguous write failure.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]+/(?!\.{1,2}$)[A-Za-z0-9_.-]+", repo):
        raise ValueError("Expected a GitHub repository in owner/name form")
    run_id, attempt = map(_numeric_id, (run_id, attempt))
    job_id = _numeric_id(job_id) if job_id is not None else None
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    incident = f"<!-- collection-incident:v1:{digest} -->"
    occurrence = f"<!-- collection-occurrence:v1:{run_id}:{attempt}:{job_id or 'run'} -->"
    run_url = f"https://github.com/{repo}/actions/runs/{run_id}/attempts/{attempt}"
    details = f"[Run {run_id}, attempt {attempt}]({run_url})"
    if job_id is not None:
        job_url = f"https://github.com/{repo}/actions/runs/{run_id}/job/{job_id}"
        details += f" · [Job {job_id}]({job_url})"
    report = f"{details}\n\n{occurrence}"

    issues_url = f"/repos/{repo}/issues"
    open_issue = None
    for issue in _pages(api, issues_url, "?state=all&sort=created&direction=desc"):
        if "pull_request" in issue or not _bot_authored(issue):
            continue
        # A later replay can have better logs. The same job attempt still belongs to its original issue.
        if not any(re.fullmatch(r"<!-- collection-incident:v1:[0-9a-f]{64} -->", line)
                   for line in (issue.get("body") or "").splitlines()):
            continue
        if _has_marker(issue, occurrence):
            return issue
        comments_url = f"{issues_url}/{issue['number']}/comments"
        if issue.get("comments") != 0 and any(
            _bot_authored(comment) and _has_marker(comment, occurrence) for comment in _pages(api, comments_url)
        ):
            return issue
        if issue["state"] == "open" and open_issue is None and _has_marker(issue, incident):
            open_issue = issue

    if open_issue is not None:
        api("POST", f"{issues_url}/{open_issue['number']}/comments", payload={"body": report})
        return open_issue
    return api("POST", issues_url, payload={
        "title": f"収集障害 · {source} / {stage} ({cause})",
        "body": f"{incident}\n\n**出典** {source}\n\n**工程** {stage}\n\n**検出理由** {cause}\n\n{report}",
    })
