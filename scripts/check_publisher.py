"""Exercise App-backed PR creation and synchronization without touching a collector."""

import json
import os
from pathlib import Path
import re
import subprocess
from time import sleep

from source_update_pr import BOT_EMAIL, BOT_NAME, run, git, sha


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def read_api(token, path):
    response = subprocess.check_output(
        ["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"],
        env={**os.environ, "GH_TOKEN": token}, timeout=25)
    return json.loads(response)


def started(checks, number, branch, head, bot, event):
    """An approved rerun, a queued check or another PR is not evidence of automatic startup."""
    require(len(checks) <= 1, "Unexpected duplicate verification")
    if not checks:
        return False
    check = checks[0]
    require(check["head_sha"] == head and check["head_branch"] == branch
            and check["event"] == "pull_request" and check["run_attempt"] == 1
            and check["display_title"] == f"Publisher verification · {event} · #{number}"
            and check["actor"]["id"] == check["triggering_actor"]["id"] == bot
            and check["actor"]["type"] == "Bot"
            and check["path"] == ".github/workflows/verify-public-data.yml"
            and [pr["number"] for pr in check["pull_requests"]] == [number],
            "Verification does not match the first App-triggered run of this draft")
    require(check["conclusion"] != "action_required", "Verification needs approval")
    require(check["conclusion"] in (None, "success"), "Verification ended without success")
    return check["status"] == "in_progress" or check["conclusion"] == "success"


def wait_for_start(token, number, branch, head, bot, event):
    path = f"actions/workflows/verify-public-data.yml/runs?event=pull_request&head_sha={head}"
    for _ in range(36):
        checks = read_api(token, path)["workflow_runs"]
        if started(checks, number, branch, head, bot, event):
            url = checks[0]["html_url"]
            with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
                print(f"- [{event}]({url}) · `{head}` · 専用Appによる初回実行の開始を確認", file=summary)
            return
        sleep(5)
    raise RuntimeError("No automatic verification start observed within the polling window")


def publish(branch, previous, event):
    # The only difference from main in each revision is this single Markdown file.
    filename = "publisher-check.md"
    Path(filename).write_text(f"GitHub App verification · {branch} · {event}\n")
    git("add", "--", filename)
    require(git("diff", "--cached", "--name-only", "HEAD") == (filename + "\n").encode(),
            "Unexpected files in publisher check")
    tree = sha(git("write-tree"))
    author = {**os.environ, "GIT_AUTHOR_NAME": BOT_NAME, "GIT_AUTHOR_EMAIL": BOT_EMAIL,
              "GIT_COMMITTER_NAME": BOT_NAME, "GIT_COMMITTER_EMAIL": BOT_EMAIL}
    head = sha(git("commit-tree", tree, "-p", previous or "HEAD", "-m", f"Check publisher {event}", env=author))
    ref = f"refs/heads/{branch}"
    git("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
        "push", f"--force-with-lease={ref}:{previous}", "origin", f"{head}:{ref}", remote=True)
    return head


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    require(repo == "BootGeekun/urban-ledger" and os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch"
            and os.environ["GITHUB_REF"] == "refs/heads/main" and os.environ["GH_TOKEN"],
            "Run manually on main with the publisher App")
    run_id = f"{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    require(re.fullmatch(r"[0-9]+-[0-9]+", run_id), "Invalid run identity")
    branch = f"check/publisher-{run_id}"
    reader = os.environ.pop("ACTIONS_READ_TOKEN")
    bot = int(os.environ["BOT_ID"])
    slug = os.environ["PUBLISHER"]
    main_ref = read_api(reader, "git/ref/heads/main")
    require(main_ref["object"]["sha"] == sha(git("rev-parse", "HEAD")) == os.environ["GITHUB_SHA"],
            "Run the check against the current main")
    require(re.fullmatch(r"[a-z0-9-]+", slug) and bot > 0 and bot != 41898282,
            "Expected a dedicated publisher")
    identity = json.loads(run("gh", "api", f"users/{slug}%5Bbot%5D", remote=True))
    require(identity["type"] == "Bot" and identity["id"] == bot and identity["login"] == f"{slug}[bot]",
            "Check DATA_PUBLISHER_BOT_ID before creating the test branch")
    require(not git("ls-tree", "HEAD", "--", "publisher-check.md"), "Test path already exists")
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        print(f"検証ブランチ `{branch}`。両方のCIの終了後、実行者が下書きを閉じて検証ブランチを削除してください。\n", file=summary)
    head = publish(branch, "", "opened")
    pr = json.loads(run("gh", "api", f"repos/{repo}/pulls", "-f", "base=main", "-f", f"head={branch}",
                        "-F", "draft=true", "-f", "title=専用AppによるPR検証の起動確認（マージ不要）",
                        "-f", "body=作成と更新の両方で検証が始まるか確認します。公開データは変更しません。",
                        remote=True))
    number = int(pr["number"])
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        print(f"[下書きPR #{number}]({pr['html_url']})\n", file=summary)
    require(pr["draft"] and pr["head"]["sha"] == head and pr["user"]["id"] == bot
            and pr["user"]["login"] == f"{slug}[bot]", "Unexpected PR or App identity")
    wait_for_start(reader, number, branch, head, bot, "opened")
    current = read_api(os.environ["GH_TOKEN"], f"pulls/{number}")
    require(current["draft"] and current["state"] == "open" and current["base"]["ref"] == "main"
            and current["head"]["sha"] == head and current["head"]["ref"] == branch,
            "The draft changed, do not update it")
    refreshed = publish(branch, head, "synchronize")
    wait_for_start(reader, number, branch, refreshed, bot, "synchronize")


if __name__ == "__main__":
    main()
