"""Re-submit the exact routine data delta after an unrelated main update."""

import argparse
import json
import os
from pathlib import Path

from data_admission import (BRANCHES, MAX_REFRESHES, Behind, Hold, api, assess,
                            merge_blockers, require, verified_candidate)
from refresh_tree import UnsafeRefresh, prepare_commit
from source_update_pr import SHA, git, report, sha


def stale_publication(event):
    blockers = merge_blockers()
    require(not blockers, "、".join(blockers))
    try:
        verified_candidate(event)
    except Behind as stale:
        candidate = stale.candidate
    else:
        raise Hold("再検証が不要になりました")
    require(candidate.binding() == os.environ["REFRESH_CANDIDATE"]
            and len(candidate.previous) < MAX_REFRESHES, "再検証の対象が変わったか上限に達しました")
    return candidate


def prepare(event):
    """The publisher token does not exist while these git objects are inspected."""
    candidate = stale_publication(event)
    base = api("git/ref/heads/main")["object"]["sha"]
    require(SHA.fullmatch(base), "Invalid main revision")
    assess(candidate, refresh_to=base)
    try:
        commit = prepare_commit(candidate.source, candidate.base, candidate.head, base)
    except UnsafeRefresh as error:
        raise Hold("同じ出典や処理の変更、または差分の不一致があるため人の確認が必要です") from error
    require(SHA.fullmatch(commit), "Invalid refresh revision")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print(f"revision={base}:{commit}", file=output)
    return f"#{candidate.number} · データの差分を変えずに再検証できます"


def publish(event):
    """Only push a fast-forward from the exact assessed tip. Do not merge here."""
    base, _, commit = os.environ["REFRESH_REVISION"].partition(":")
    require(SHA.fullmatch(base) and SHA.fullmatch(commit), "Invalid refresh binding")
    token = os.environ.get("PUBLISHER_TOKEN")
    require(token, "No publisher token")
    candidate = stale_publication(event)
    require(sha(git("rev-parse", commit + "^1")) == candidate.head
            and sha(git("rev-parse", commit + "^2")) == base, "Refresh parents changed")
    branch, = (ref for ref, source in BRANCHES.items() if source == candidate.source)
    ref = f"refs/heads/{branch}"
    require(api("git/ref/heads/main")["object"]["sha"] == base, "再検証の準備中にmainが進みました")
    git("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
        "-c", "credential.interactive=false", "push", f"--force-with-lease={ref}:{candidate.head}",
        "origin", f"{commit}:{ref}", env={**os.environ, "GH_TOKEN": token}, remote=True)
    return f"#{candidate.number} · 最新のmainを取り込みました。新しいCIを待ちます（{len(candidate.previous)+1}/{MAX_REFRESHES}回）"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    try:
        report(publish(event) if args.publish else prepare(event))
    except Hold as error:
        report(f"自動再検証を保留 · {error}")


if __name__ == "__main__":
    main()
