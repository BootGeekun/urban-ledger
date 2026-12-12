"""Classify a verified bot PR on trusted main. Only the final job can merge."""

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
from time import sleep

from collection_status import PROJECT_BRANCH, STATISTICS_BRANCHES
from project_sources import COLLECTOR_DOMAINS
from project_update_policy import check_project, ProjectReviewRequired
from source_update_pr import SHA, git, sha
from statistics_update_policy import check_statistics, ManualReview


VERIFY = "Verify public data"
BRANCHES = {**STATISTICS_BRANCHES, **{PROJECT_BRANCH + key: key for key in COLLECTOR_DOMAINS}}


class Hold(Exception):
    """Human judgment needed. Use fixed messages only, never PR or source text."""


def require(condition, reason):
    if not condition:
        raise Hold(reason)


@dataclass(frozen=True)
class Candidate:
    number: int
    source: str
    base: str
    head: str

    def binding(self):
        return f"{self.number}:{self.source}:{self.base}:{self.head}"


def api(path, **fields):
    repo = os.environ["GITHUB_REPOSITORY"]
    args = ["gh", "api", f"repos/{repo}/{path}"]
    if fields:
        args += ["--method", "PUT"]
        for key, value in fields.items():
            args.extend(["-f", f"{key}={value}"])
    return json.loads(subprocess.check_output(args, timeout=30))


def strict_protection(rules):
    return any(
        rule["type"] == "required_status_checks"
        and rule["parameters"]["strict_required_status_checks_policy"] is True
        and any(check["context"] == VERIFY and check.get("integration_id") == 15368
                for check in rule["parameters"]["required_status_checks"])
        for rule in rules
    )


def merge_blockers():
    blockers = []
    bot = os.environ.get("DATA_PUBLISHER_BOT_ID", "")
    if not (bot.isdecimal() and bot != "41898282" and os.environ.get("DATA_PUBLISHER_APP_ID", "").isdecimal()):
        blockers.append("専用Appの識別情報が未設定")
    if os.environ.get("ROUTINE_DATA_MERGE") != "enabled":
        blockers.append("自動マージが無効")
    if not strict_protection(api("rules/branches/main")):
        blockers.append("最新のmainでの検証を必須にするブランチ保護が未設定")
    return blockers


def verified_candidate(event):
    """Re-read GitHub in both jobs. A Git author or a branch name cannot prove provenance."""
    repo, base = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"]
    require(os.environ["GITHUB_EVENT_NAME"] == "workflow_run" and os.environ["GITHUB_REF"] == "refs/heads/main"
            and event["repository"]["full_name"] == repo and event["repository"]["default_branch"] == "main"
            and event["action"] == "completed" and SHA.fullmatch(base), "Expected a main workflow_run")
    trigger = event["workflow_run"]
    run_id = int(trigger["id"])
    run = api(f"actions/runs/{run_id}")
    require(run["run_attempt"] == trigger["run_attempt"] and run["head_sha"] == trigger["head_sha"],
            "Verification changed after the workflow event")
    return verified_publication(run, repo, base)


def verified_publication(run, repo, base):
    """Shared read-only checks. Manual reports cannot produce a merge binding."""
    require(run["event"] == "pull_request" and run["status"] == "completed" and run["conclusion"] == "success"
            and run["path"] == ".github/workflows/verify-public-data.yml"
            and run["workflow_id"] == api("actions/workflows/verify-public-data.yml")["id"]
            and run["head_repository"]["full_name"] == repo and run["run_attempt"] == 1
            and SHA.fullmatch(run["head_sha"]),
            "No matching successful first verification")
    bot = os.environ.get("DATA_PUBLISHER_BOT_ID", "")
    require(bot.isdecimal() and bot != "41898282" and os.environ.get("DATA_PUBLISHER_APP_ID", "").isdecimal(),
            "Publisher identity not configured")
    require(run["actor"]["type"] == "Bot" and str(run["actor"]["id"]) == bot
            and str(run["triggering_actor"]["id"]) == bot, "Not the dedicated publishing App")
    branch, head = run["head_branch"], run["head_sha"]
    require(branch in BRANCHES and len(run["pull_requests"]) == 1, "Unrecognized collector or ambiguous PR")
    target = run["pull_requests"][0]
    number = int(target["number"])
    require(target["head"]["sha"] == head, "PRの先端が検証後に変更されました")
    for pause in (0, 1, 2, 4):
        if pause:
            sleep(pause)
        pr = api(f"pulls/{number}")
        if pr["mergeable"] is not None:
            break
    require(pr["state"] == "open" and pr["draft"] is False and not pr["merged"]
            and pr["base"]["ref"] == "main" and pr["head"]["ref"] == branch
            and pr["head"]["repo"]["full_name"] == pr["base"]["repo"]["full_name"] == repo
            and pr["head"]["sha"] == head
            and str(pr["user"]["id"]) == bot and pr["commits"] == 1,
            "PR no longer matches a single publication")
    require(not any(pr[key] for key in ("labels", "assignees", "requested_reviewers", "requested_teams",
                                        "comments", "review_comments"))
            and not api(f"pulls/{number}/reviews?per_page=1"), "PR has human review activity or a hold")
    require(target["base"]["sha"] == pr["base"]["sha"] == base,
            "検証時とmainが異なります。最新のmainで再検証が必要です")
    require(pr["mergeable"] is True and pr["mergeable_state"] == "clean", "PR is not ready to merge")
    commit = api(f"git/commits/{head}")
    source = BRANCHES[branch]
    require([p["sha"] for p in commit["parents"]] == [base], "PR requires a fresh single-parent update")
    trailer = commit["message"].strip().rpartition("\n")[2]
    if source in COLLECTOR_DOMAINS:
        require(trailer == f"Project-Collection: {source} complete", "Observation incomplete or not attested")
    else:
        require(re.fullmatch(rf"Source-Update: {source} [0-9a-f]{{64}} {base}", trailer),
                "Missing source revision")
    require(api("git/ref/heads/main")["object"]["sha"] == base, "main更新後の再検証が必要です")
    return Candidate(number, source, base, head)


def assess(candidate):
    """Read candidate blobs, never check out or execute the proposed branch."""
    git("fetch", "--no-tags", "--no-write-fetch-head", "--filter=blob:none", "--depth=2", "origin",
        f"refs/pull/{candidate.number}/head:refs/admission/candidate")
    require(sha(git("rev-parse", "refs/admission/candidate")) == candidate.head
            and sha(git("rev-parse", "HEAD")) == candidate.base, "Checkout or PR changed")
    check_data(candidate.source, candidate.base, candidate.head)


def check_data(source, base, head):
    check = check_project if source in COLLECTOR_DOMAINS else check_statistics
    try:
        check(source, base, head)
    except (ManualReview, ProjectReviewRequired) as error:
        raise Hold(str(error)) from error
    except ValueError as error:
        raise Hold("Unexpected data format or scope") from error


def process(event, merge):
    candidate = verified_candidate(event)
    if not merge:
        assess(candidate)
        decision = f"#{candidate.number} {candidate.source} · 通常更新の条件に一致"
        blockers = merge_blockers()
        if blockers:
            return decision + "（判定のみ） · " + "、".join(blockers)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
            print(f"candidate={candidate.binding()}", file=output)
        return decision + " · マージ直前に再確認"

    # The privileged job never fetches PR code or artifacts. Only the earlier
    # read-only job can produce this exact binding in this workflow run.
    require(os.environ.get("ROUTINE_DATA_MERGE") == "enabled"
            and os.environ.get("ASSESSED_CANDIDATE") == candidate.binding(), "No matching read-only decision")
    require(strict_protection(api("rules/branches/main")),
            "Require up-to-date branches and the GitHub Actions verification check before enabling merges")
    result = api(f"pulls/{candidate.number}/merge", sha=candidate.head, merge_method="squash")
    if result.get("merged") is not True:
        raise RuntimeError("GitHub did not merge the verified candidate")
    return f"#{candidate.number} {candidate.source} · 検証済みの版を採用"


def preview(branch):
    """Offline comparison against the branch point, separate from merge authorization."""
    head = sha(git("rev-parse", "--verify", "refs/remotes/origin/" + branch))
    base = sha(git("merge-base", "refs/remotes/origin/main", head))
    try:
        check_data(BRANCHES[branch], base, head)
        decision = "通常更新の候補"
    except Hold as error:
        decision = f"要確認 · {error}"
    return f"{BRANCHES[branch]} ({base[:8]}…{head[:8]}) · {decision}（差分のみ）"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--merge", action="store_true")
    mode.add_argument("--preview", choices=sorted(BRANCHES), metavar="BRANCH",
                      help="Compare a locally fetched origin automation branch against its fork point only")
    args = parser.parse_args()
    if args.preview:
        print(preview(args.preview))
        return
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    try:
        result = process(event, args.merge)
    except Hold as error:
        result = f"自動採用を保留 · {error}"
    print(result)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        print(result, file=summary)


if __name__ == "__main__":
    main()
