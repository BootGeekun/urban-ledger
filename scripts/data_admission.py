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
from project_history_review import remote_git
from project_sources import COLLECTOR_DOMAINS
from project_update_policy import check_project, ProjectReviewRequired
from refresh_tree import UnsafeRefresh, verify_step
from source_update_pr import SHA, UpdateError, git, sha
from statistics_update_policy import check_statistics, ManualReview


VERIFY = "Verify public data"
BRANCHES = {**STATISTICS_BRANCHES, **{PROJECT_BRANCH + key: key for key in COLLECTOR_DOMAINS}}
SOURCE_BRANCH = {source: branch for branch, source in BRANCHES.items()}
MAX_REFRESHES = 3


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
    previous: tuple[tuple[str, str], ...] = ()

    def binding(self):
        return f"{self.number}:{self.source}:{self.base}:{self.head}"


class Behind(Hold):
    """A successful verification is stale. It can never authorize a merge."""

    def __init__(self, candidate):
        super().__init__("最新のmainで再検証が必要です")
        self.candidate = candidate


def publication(number, source, head, count):
    """Accept one attested submission followed only by bounded main-only refreshes.

    This is a metadata filter. The read-only assessment also compares every tree.
    """
    require(1 <= count <= MAX_REFRESHES + 1, "自動再検証の上限または複数の提出")
    chain = []
    tip = head
    for remaining in reversed(range(count)):
        commit = api(f"git/commits/{tip}")
        parents = [p["sha"] for p in commit["parents"]]
        require(len(parents) == (2 if remaining else 1) and all(SHA.fullmatch(p) for p in parents),
                "PR requires a single publication")
        base = parents[-1]
        lines = commit["message"].rstrip().splitlines()
        require(lines, "Missing publication record")
        if remaining:
            require(len(lines) >= 2 and lines[-2] == f"Routine-Refresh: {parents[0]} {base}",
                    "初回提出後に自動再検証以外の更新があります。最新の差分とCIを人が確認してください")
        if source in COLLECTOR_DOMAINS:
            require(lines[-1] == f"Project-Collection: {source} complete", "Observation incomplete or not attested")
        else:
            trailer = rf"Source-Update: {source} [0-9a-f]{{64}} {base}"
            require(re.fullmatch(trailer + (f" {parents[0]}" if remaining else ""), lines[-1]),
                    "Missing source revision")
        chain.append((base, tip))
        tip = parents[0]
    return Candidate(number, source, chain[0][0], head, tuple(chain[1:]))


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
            and os.environ.get("GITHUB_RUN_ATTEMPT", "1") == "1"
            and event["repository"]["full_name"] == repo and event["repository"]["default_branch"] == "main"
            and event["action"] == "completed" and SHA.fullmatch(base), "Expected a main workflow_run")
    trigger = event["workflow_run"]
    run_id = int(trigger["id"])
    run = api(f"actions/runs/{run_id}")
    require(run["run_attempt"] == trigger["run_attempt"] and run["head_sha"] == trigger["head_sha"],
            "Verification changed after the workflow event")
    return verified_publication(run, repo, base)


def publisher_context(run, repo):
    """Authenticate the source of a PR, independently of its CI outcome. Never authorizes merging."""
    require(run["event"] == "pull_request" and run["status"] == "completed"
            and run["path"] == ".github/workflows/verify-public-data.yml"
            and run["workflow_id"] == api("actions/workflows/verify-public-data.yml")["id"]
            and run["head_repository"]["full_name"] == repo and run["run_attempt"] == 1
            and SHA.fullmatch(run["head_sha"]),
            "No matching first verification")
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
            and str(pr["user"]["id"]) == bot and not pr.get("auto_merge"),
            "PR no longer matches a single publication")
    require(not any(pr[key] for key in ("labels", "assignees", "requested_reviewers", "requested_teams",
                                        "comments", "review_comments"))
            and not api(f"pulls/{number}/reviews?per_page=1"), "PR has human review activity or a hold")
    candidate = publication(number, BRANCHES[branch], head, pr["commits"])
    return pr, target, candidate


def verified_publication(run, repo, base):
    """Shared read-only checks. Manual reports cannot produce a merge binding."""
    require(run["conclusion"] == "success", "No matching successful first verification")
    pr, target, candidate = publisher_context(run, repo)
    live = api("git/ref/heads/main")["object"]["sha"]
    # GitHub can keep the old PR base SHA even after reporting "behind".
    # Use the live ref to request another check, never to waive a merge check.
    if candidate.base != live:
        require(pr["mergeable"] is True and pr["mergeable_state"] in ("behind", "clean"),
                "PR is not ready to refresh")
        raise Behind(candidate)
    require(target["base"]["sha"] == pr["base"]["sha"] == live == base,
            "検証時とmainが異なります。最新のmainで再検証が必要です")
    require(pr["mergeable"] is True and pr["mergeable_state"] == "clean", "PR is not ready to merge")
    return candidate


def fetch_publication(candidate, refresh_to=None):
    """Read candidate blobs, never check out or execute the proposed branch."""
    depth = 64 if candidate.previous or refresh_to else 2
    git("fetch", "--no-tags", "--no-write-fetch-head", "--filter=blob:none", f"--depth={depth}", "origin",
        f"refs/pull/{candidate.number}/head:refs/admission/candidate",
        *(["refs/heads/main:refs/admission/main"] if refresh_to else []))
    require(sha(git("rev-parse", "refs/admission/candidate")) == candidate.head
            and sha(git("rev-parse", "HEAD")) == os.environ["GITHUB_SHA"], "Checkout or PR changed")
    if refresh_to:
        require(sha(git("rev-parse", "refs/admission/main")) == refresh_to, "main changed during refresh")
    base, head = candidate.base, candidate.head
    for previous_base, previous_head in candidate.previous:
        try:
            verify_step(candidate.source, previous_base, previous_head, base, head)
        except UnsafeRefresh as error:
            raise Hold("自動再検証の履歴または差分が一致しません") from error
        base, head = previous_base, previous_head


def assess(candidate, refresh_to=None):
    if not refresh_to:
        require(candidate.base == os.environ["GITHUB_SHA"], "Unexpected base")
    fetch_publication(candidate, refresh_to)
    check_data(candidate.source, candidate.base, candidate.head)


def check_data(source, base, head):
    check = check_project if source in COLLECTOR_DOMAINS else check_statistics
    try:
        check(source, base, head)
    except (ManualReview, ProjectReviewRequired) as error:
        raise Hold(str(error)) from error
    except ValueError as error:
        raise Hold("Unexpected data format or scope") from error


def remove_merged_branch(candidate):
    """An Actions-token squash may leave the original automation branch behind."""
    branch = SOURCE_BRANCH[candidate.source]
    ref = "refs/heads/" + branch
    refs = api("git/matching-refs/heads/" + branch)
    if not any(item["ref"] == ref and item["object"]["sha"] == candidate.head for item in refs):
        return
    owner = os.environ["GITHUB_REPOSITORY"].split("/")[0]
    if (api(f"pulls?state=open&base={branch}&per_page=1")
            or api(f"pulls?state=open&head={owner}:{branch}&per_page=1")):
        return
    # A newer publication must survive even if it races the two GETs above.
    remote_git("push", f"--force-with-lease={ref}:{candidate.head}", "origin", ":" + ref)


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
    try:
        result = api(f"pulls/{candidate.number}/merge", sha=candidate.head, merge_method="squash")
    except subprocess.CalledProcessError:
        # Strict branch protection may win the race after the last read.
        if api("git/ref/heads/main")["object"]["sha"] != candidate.base:
            verified_candidate(event)
        raise
    if result.get("merged") is not True:
        raise RuntimeError("GitHub did not merge the verified candidate")
    try:
        remove_merged_branch(candidate)
    except (UpdateError, subprocess.SubprocessError):
        return f"#{candidate.number} · 検証済みの版を採用。更新ブランチの削除を要確認"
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


def request_refresh(candidate, merge):
    """This output can start a fresh assessment only. It cannot authorize a merge."""
    require(len(candidate.previous) < MAX_REFRESHES, "自動再検証の上限に達しました")
    if merge:
        require(os.environ.get("ASSESSED_CANDIDATE") == candidate.binding(), "Assessment changed")
    blockers = merge_blockers()
    require(not blockers, "、".join(blockers))
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print(f"refresh={candidate.binding()}", file=output)
    return f"#{candidate.number} · main更新のため元の検証結果を破棄し、再検証の可否を確認します"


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
        try:
            result = process(event, args.merge)
        except Behind as stale:
            result = request_refresh(stale.candidate, args.merge)
    except Hold as error:
        result = f"自動採用を保留 · {error}"
    print(result)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        print(result, file=summary)


if __name__ == "__main__":
    main()
