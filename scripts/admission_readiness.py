"""Read-only snapshot of open collector PRs. Never authorize a merge."""

import os
from pathlib import Path

from collection_status import read_pulls
from data_admission import (BRANCHES, Candidate, Hold, api, check_data, merge_blockers,
                            require, verified_publication)
from source_update_pr import SHA, UpdateError, git, sha


REASONS = {
    "Statistics period did not advance by exactly one month": "1か月ずつの追加に該当しません",
    "Project facts or archive changed": "案件情報または原本に変更があります",
    "Project observations only refresh HTTP validators": "通信時の更新情報だけが変わりました",
    "PR has human review activity or a hold": "レビュー・コメント・担当者・ラベルなどがあります",
    "PR no longer matches a single publication": "専用Appの単独提出に該当しません",
}


def report_row(repo, base, pr):
    branch, head = pr["head"]["ref"], pr["head"]["sha"]
    source, number = BRANCHES[branch], pr["number"]
    require(type(number) is int and number > 0 and SHA.fullmatch(head), "Invalid PR metadata")
    link = f"[#{number}](https://github.com/{repo}/pull/{number})"
    try:
        tip = sha(git("rev-parse", "--verify", "refs/remotes/origin/" + branch))
        require(tip == head, "集計中にPRが更新されました")
        common = sha(git("merge-base", base, head))
        check_data(source, common, head)
        data = "通常更新の候補"
    except Hold as error:
        data = "要確認 · " + REASONS.get(str(error), str(error))
    except UpdateError:
        data = "比較対象を取得できません"

    # The current head must have exactly one CI run for this PR. Do not choose
    # a different workflow, an earlier success or a different PR on the same SHA.
    runs = api("actions/workflows/verify-public-data.yml/runs"
               f"?event=pull_request&head_sha={head}&per_page=2")
    try:
        require(runs["total_count"] == len(runs["workflow_runs"]) == 1, "検証を一意に特定できません")
        run = runs["workflow_runs"][0]
        require(run["head_sha"] == head and run["head_branch"] == branch
                and [p["number"] for p in run["pull_requests"]] == [number], "検証対象が異なります")
        require(run["conclusion"] == "success", "検証未完了または失敗")
        require(str(run["actor"]["id"]) == os.environ.get("DATA_PUBLISHER_BOT_ID"),
                "専用App以外による検証起動")
        candidate = verified_publication(run, repo, base)
        require(candidate.binding() == Candidate(number, source, base, head).binding(), "検証中にPRが更新されました")
        publication = "提出条件に一致"
    except Hold as error:
        publication = REASONS.get(str(error), str(error))
    return f"| {link} | {source} | `{head[:8]}` | {data} | {publication} |"


def report(repo, base, pulls):
    require(SHA.fullmatch(base) and sha(git("rev-parse", "HEAD")) == base, "Unexpected checkout")
    blockers = merge_blockers()
    lines = [
        "## 収集PRの自動採用チェック",
        f"main `{base[:8]}` の読み取り専用確認です。この実行からマージはできません。",
        "",
        "、".join(blockers) if blockers else "自動マージが有効で、最新のmainでの検証が必須です。",
        "",
        "差分は分岐時点と比較します。提出条件では、専用App・検証・現在のmain・レビュー状態を確認し、最初に該当する保留理由を表示します。",
        "",
        "| PR | 収集対象 | 先端 | データ差分 | 提出条件 |",
        "|---|---|---|---|---|",
    ]
    for pr in pulls:
        if (pr["state"] == "open" and pr["base"]["ref"] == "main" and pr["head"]["ref"] in BRANCHES
                and all((pr[side]["repo"] or {}).get("full_name") == repo for side in ("base", "head"))):
            lines.append(report_row(repo, base, pr))
    if api("git/ref/heads/main")["object"]["sha"] != base:
        lines.insert(1, "**確認中にmainが更新されました。再実行してください。**")
    return "\n".join(lines)


def main():
    host, repo = os.environ["GITHUB_SERVER_URL"], os.environ["GITHUB_REPOSITORY"]
    require(host == "https://github.com" and os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch"
            and os.environ["GITHUB_REF"] == "refs/heads/main", "Run manually on main")
    result = report(repo, os.environ["GITHUB_SHA"], read_pulls("github.com", repo))
    print(result)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        print(result, file=summary)


if __name__ == "__main__":
    main()
