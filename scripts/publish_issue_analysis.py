"""Publish at most one validated comment while holding the collection writer lock."""

from datetime import datetime, timezone
import hashlib
import json
import os
import re
import sys

from collection_incident_issues import _bot_authored, _has_marker, _pages
from issue_analysis_admission import MAX_AGE
from issue_analysis_evidence import ANALYSIS_REPO, checked_body
from issue_analysis_report import render_report
from report_collection_incidents import API_ROOT, GitHub


MARKER = "<!-- collection-analysis:v1 -->"
REPO_PATH = f"/repos/{ANALYSIS_REPO}"


def publish(api, issue, packet, *, now):
    # Routing comes from the verified dispatch, never from generated content.
    if (not re.fullmatch(r"[1-9][0-9]{0,15}", issue)
            or not isinstance(packet, dict) or packet.keys() != {"issue", "body_sha256", "report", "usage"}
            or type(packet["issue"]) is not int or packet["issue"] != int(issue)
            or not re.fullmatch(r"[a-f0-9]{64}", packet["body_sha256"])):
        raise ValueError("Invalid publication request")
    body = render_report(packet["report"], packet["usage"]) + "\n\n" + MARKER
    target = f"{REPO_PATH}/issues/{issue}"
    comments = f"{target}/comments"
    if any(_bot_authored(row) and _has_marker(row, MARKER) for row in _pages(api, comments)):
        return "already posted"

    # Check after pagination. A newer collection can have resolved this incident during inference.
    item = api("GET", target)
    if item.get("repository_url") != API_ROOT + REPO_PATH:
        raise ValueError("Unexpected repository")
    if item.get("state") == "closed" or item.get("locked") or "<!-- collection-recovered:" in (item.get("body") or ""):
        return "closed, locked or recovered"
    current = checked_body(item, int(issue))
    if hashlib.sha256(current.encode()).hexdigest() != packet["body_sha256"]:
        return "issue body changed"
    opened = datetime.fromisoformat(item["created_at"])
    if opened > now or now - opened >= MAX_AGE:
        return "outside the new-issue window"

    # A lost response is ambiguous. Do not retry a POST.
    with api.request("POST", comments, {"body": body}) as response:
        created = json.load(response)
        if (response.status != 201 or created.get("issue_url") != API_ROOT + target
                or not _bot_authored(created) or not _has_marker(created, MARKER)):
            raise ValueError("Comment not confirmed")
    return "posted"


def main():
    try:
        api = GitHub(os.environ["GH_TOKEN"], ANALYSIS_REPO)
        result = publish(api, os.environ["ISSUE_NUMBER"], json.loads(os.environ["ANALYSIS_PACKET"]),
                         now=datetime.now(timezone.utc))
        print(f"Incident diagnosis comment: {result}.")
    except Exception as exc:
        print(f"::error::Comment not confirmed ({type(exc).__name__}). Check the issue. No automatic retry.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
