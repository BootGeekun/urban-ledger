"""Continue only the repair PR produced by this run. No webhook can supply a merge target."""

from dataclasses import dataclass
import json
import os
import re
import subprocess
import sys
from time import sleep

from data_admission import Hold, api, require, strict_protection
from repair_collector import branch, changes_for
import repair_proposal as proposal
from report_data_defect import REPO, Evidence, live_evidence, note, number, open_issue, output
from source_update_pr import SHA, git, sha


def writer(user):
    return (user["type"] == "Bot" and user["id"] == 371019319
            and user["login"] == "urban-ledger-repair-publisher[bot]")


@dataclass(frozen=True)
class Candidate:
    pr: int
    tip: str
    tree: str
    digest: str

    @classmethod
    def read(cls):
        pr, tip, tree, digest = os.environ["CANDIDATE"].split(":")
        require(SHA.fullmatch(tip) and SHA.fullmatch(tree) and re.fullmatch("[0-9a-f]{64}", digest),
                "提出記録が不正です")
        return cls(number(pr), tip, tree, digest)


def check_context():
    require(os.environ.get("GITHUB_EVENT_NAME") == "workflow_run"
            and os.environ.get("GITHUB_WORKFLOW_REF") == f"{REPO}/.github/workflows/report-data-defect.yml@refs/heads/main"
            and os.environ.get("GITHUB_RUN_ATTEMPT") == "1" and os.environ.get("AUTO_REPAIR") == "true",
            "自動採用の実行条件を満たしません")
    return Candidate.read(), number(os.environ["ISSUE_NUMBER"])


def wait_for_ci(candidate):
    # Poll only a read-only API. The merge job re-reads the successful run and live PR.
    path = ("actions/workflows/verify-public-data.yml/runs?event=pull_request"
            f"&head_sha={candidate.tip}&per_page=2")
    for attempt in range(41):
        if attempt:
            sleep(30)
        batch = api(path)
        rows = batch["workflow_runs"]
        require(batch["total_count"] == len(rows) <= 1, "検証が一意に決まりません")
        if not rows:
            continue
        run = rows[0]
        require(run["head_sha"] == candidate.tip and run["run_attempt"] == 1, "再実行は自動採用しません")
        if run["status"] == "completed":
            require(run["conclusion"] == "success", "必須CIが成功していません")
            return number(run["id"])
    raise Hold("必須CIの待機時間を超えました")


def clean_issue(issue):
    evidence = live_evidence()
    row = api(f"issues/{issue}")
    require(row["number"] == issue and open_issue(row, evidence) and not row["assignees"]
            and not row["labels"] and row["comments"] == int(bool(getattr(evidence, "incident", 0))), "障害Issueに変更があります")
    return evidence


def eligible(candidate, issue, run_id):
    base = os.environ["GITHUB_SHA"]
    run = api(f"actions/runs/{run_id}")
    require(run["id"] == run_id and run["workflow_id"] == api("actions/workflows/verify-public-data.yml")["id"]
            and run["path"] == ".github/workflows/verify-public-data.yml" and run["event"] == "pull_request"
            and run["status"] == "completed" and run["conclusion"] == "success" and run["run_attempt"] == 1
            and run["head_sha"] == candidate.tip and run["head_branch"] == branch(issue)
            and run["head_repository"]["full_name"] == REPO and writer(run["actor"]) and writer(run["triggering_actor"])
            and len(run["pull_requests"]) == 1, "修復Appによる初回CIを確認できません")
    target = run["pull_requests"][0]
    require(target["number"] == candidate.pr and target["head"]["sha"] == candidate.tip
            and target["base"]["sha"] == base, "CIの対象が変わりました")
    require(strict_protection(api("rules/branches/main")), "最新mainでの必須チェックが必要です")
    verify_commit(candidate.tip, candidate.tree)
    evidence = clean_issue(issue)
    pr = api(f"pulls/{candidate.pr}")
    require(pr["number"] == candidate.pr and pr["state"] == "open" and not pr["merged"]
            and pr["draft"] is False and writer(pr["user"]) and pr["commits"] == 1 and pr["changed_files"] == 2
            and pr["head"]["ref"] == branch(issue) and pr["head"]["sha"] == candidate.tip
            and pr["base"]["ref"] == "main" and pr["base"]["sha"] == base
            and pr["head"]["repo"]["full_name"] == pr["base"]["repo"]["full_name"] == REPO
            and pr["mergeable"] is True and pr["mergeable_state"] == "clean" and not pr.get("auto_merge"),
            "自動採用できる修復PRではありません")
    require(not any(pr[k] for k in ("labels", "assignees", "comments", "review_comments",
                                    "requested_reviewers", "requested_teams"))
            and not api(f"pulls/{candidate.pr}/reviews?per_page=1"), "レビューまたは保留操作があります")
    require(api("git/ref/heads/main")["object"]["sha"] == base, "mainが変更されました")
    return evidence


def verify_commit(commit, tree):
    row = api(f"git/commits/{commit}")
    require(row["sha"] == commit and row["tree"]["sha"] == tree
            and [p["sha"] for p in row["parents"]] == [os.environ["GITHUB_SHA"]],
            "検証したツリー・親コミットと異なります")


def check_files(candidate, issue, evidence, commit):
    # Read bytes only. The untrusted tree is never checked out.
    changes = changes_for(evidence, issue, os.environ["PROPOSAL"])
    require(proposal.digest(changes) == candidate.digest, "検証した候補と異なります")
    git("fetch", "--no-tags", "--no-write-fetch-head", "--depth=2", "--filter=blob:none", "origin", commit)
    require(sha(git("rev-parse", commit + "^{tree}")) == candidate.tree, "ツリーが一致しません")
    diff = git("diff", "--no-renames", "--name-only", "-z", os.environ["GITHUB_SHA"], commit)
    require(sorted(diff.decode().split("\0")[:-1]) == sorted(changes), "許可範囲外の変更があります")
    for path, text in changes.items():
        require(git("ls-tree", commit, "--", path).startswith(b"100644 blob ")
                and git("show", f"{commit}:{path}") == text.encode(), "ファイルが検証済みの内容と異なります")
    if not isinstance(evidence, Evidence):
        from repair_replay import replay
        from repair_plan import Plan
        plan = Plan.read(evidence.source, os.environ["PROPOSAL"])
        require(replay(evidence, plan=plan, issue=issue) == plan,
                "同じ入力での再収集と修復結果を確認できません")
        return
    import repair_source
    repair_source.confirm(evidence, changes)


def merged(candidate):
    commit = os.environ["MERGED_SHA"]
    require(SHA.fullmatch(commit), "マージ結果を確認できません")
    verify_commit(commit, candidate.tree)
    pr = api(f"pulls/{candidate.pr}")
    require(pr["merged"] is True and pr["merge_commit_sha"] == commit and pr["head"]["sha"] == candidate.tip
            and api("git/ref/heads/main")["object"]["sha"] == commit, "採用された版が変わりました")
    return commit


def finish(candidate, issue):
    commit = merged(candidate)
    require(os.environ["RECOVERED"] == commit, "採用後の確認が完了していません")
    evidence = clean_issue(issue)
    if isinstance(evidence, Evidence):
        text = (f"修復PR #{candidate.pr} の採用後に愛知県の該当事業を再取得し、"
            f"終了日 {evidence.accepted_end} と手続・資料が採用済みの記録に一致しました。"
            f"抽出処理の復旧を確認しました。データPR #{evidence.pr} は未採用のまま別途確認が必要です。\n\n"
            f"[照合記録](https://github.com/{REPO}/actions/runs/{number(os.environ['GITHUB_RUN_ID'])})")
    else:
        text = (f"修復PR #{candidate.pr} の採用後に {evidence.source} の公式資料を再取得し、"
                f"問題の入力と処理結果を照合しました。公開データの採用は別途確認してください。\n\n"
                f"[照合記録](https://github.com/{REPO}/actions/runs/{number(os.environ['GITHUB_RUN_ID'])})")
    url = f"repos/{REPO}/issues/{issue}"
    response = subprocess.check_output(["gh", "api", url + "/comments", "--method", "POST", "--input", "-"],
                                       input=json.dumps({"body": text}).encode(), timeout=30)
    row = json.loads(response)
    from report_data_defect import BOT_ID, BOT_LOGIN
    require(row["body"] == text and row["user"]["id"] == BOT_ID and row["user"]["login"] == BOT_LOGIN,
            "復旧コメントを確認できません")
    latest = api(f"issues/{issue}")
    require(open_issue(latest, evidence) and latest["comments"] == 1 + int(bool(getattr(evidence, "incident", 0))) and not latest["labels"]
            and not latest["assignees"] and merged(candidate) == commit, "復旧確認後に状態が変わりました")
    response = subprocess.check_output(["gh", "api", url, "--method", "PATCH", "-f", "state=closed",
                                        "-f", "state_reason=completed"], timeout=30)
    require(json.loads(response)["state"] == "closed", "Issueの終了を確認できません")
    note(f"抽出処理の復旧を確認し、障害Issue #{issue} を閉じました。")


def main(mode):
    candidate, issue = check_context()
    if mode == "assess":
        run_id = wait_for_ci(candidate)
        evidence = eligible(candidate, issue, run_id)
        check_files(candidate, issue, evidence, candidate.tip)
        note("初回CI成功。公式資料で修復結果を照合しました。")
        output("checked", str(run_id))
    elif mode == "merge":
        eligible(candidate, issue, number(os.environ["CHECKED_RUN"]))
        result = api(f"pulls/{candidate.pr}/merge", sha=candidate.tip, merge_method="squash")
        require(result.get("merged") is True and SHA.fullmatch(result["sha"]), "マージ結果を確認できません")
        output("merged", result["sha"])
        note(f"検証済みの修復PR #{candidate.pr} を採用しました。")
    elif mode == "recheck":
        commit = merged(candidate)
        check_files(candidate, issue, clean_issue(issue), commit)
        note("採用後の版で公式ページを再取得し、対象の処理結果を照合しました。")
        output("recovered", commit)
    elif mode == "close":
        finish(candidate, issue)
    else:
        raise ValueError("Unexpected command")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Hold as exc:
        note(f"自動処理を保留しました。{exc}。障害Issueと修復PRを確認してください。")
        raise SystemExit(1) from None
    except Exception:
        raise SystemExit("照合またはAPI操作に失敗しました。採用・復旧状況を手動で確認してください。") from None
