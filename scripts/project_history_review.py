"""Collect project history and persist it on a manually reviewed branch."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from source_update_pr import BOT_EMAIL, BOT_NAME, UpdateError, git, report, run, sha


SOURCE_TITLES = {
    "osaka-retail-new-fy2026": "大阪府の大型店新設届出（令和8年度）",
    "osaka-naniwasuji": "なにわ筋線",
    "tokyo-yurakucho": "有楽町線延伸",
    "tokyo-yurakucho-progress": "有楽町線延伸の工事進捗",
}
PUBLISHED = "data/published/project-history"
COLLECTOR_CODE = (
    "scripts/osaka_retail_notices.py",
    "scripts/collect_project_history.py",
    "scripts/project_history_review.py",
    "scripts/source_update_pr.py",
)
SNAPSHOT = re.compile(r"[0-9]{4}(?:-[0-9]{2}){2}T[0-9]{2}(?:-[0-9]{2}){2}Z\.json")


def remote_git(*args):
    return git("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
               "-c", "credential.interactive=false", *args, remote=True)


def branch_tips(*refs):
    lines = remote_git("ls-remote", "--refs", "origin", *refs).decode().splitlines()
    return {ref: sha(commit.encode()) for commit, ref in (line.split("\t") for line in lines)}


def append_only_changes(base, tip, directory):
    raw = git("diff-tree", "--raw", "--no-commit-id", "--no-renames", "-r", "-z", base, tip)
    entries = iter(raw.removesuffix(b"\0").split(b"\0"))
    changes = {}
    for info, path_bytes in zip(entries, entries):
        old_mode, new_mode, _, blob, status = info.removeprefix(b":").split()
        path = os.fsdecode(path_bytes)
        name = path.removeprefix(f"{directory}/")
        if (old_mode != b"000000" or new_mode != b"100644" or status != b"A"
                or not SNAPSHOT.fullmatch(name) or path != f"{directory}/{name}"):
            raise UpdateError(f"Unexpected review branch change: {path!r}")
        changes[name] = sha(blob)
    return changes


def accepted_history(base, directory):
    raw = git("ls-tree", "-r", "-z", base, "--", f"{directory}/")
    snapshots = {}
    for entry in raw.split(b"\0")[:-1]:
        info, path = entry.split(b"\t", 1)
        mode, kind, blob = info.split()
        name = os.fsdecode(path).removeprefix(f"{directory}/")
        if mode != b"100644" or kind != b"blob" or not SNAPSHOT.fullmatch(name):
            raise UpdateError(f"Unexpected accepted history path: {os.fsdecode(path)!r}")
        snapshots[name] = sha(blob)
    return snapshots


def collect(source, history, temp_dir):
    history_dir = temp_dir / "history"
    source_dir = history_dir / source
    source_dir.mkdir(parents=True)
    for name, content in history.items():
        (source_dir / name).write_bytes(content)
    # The official source requests do not require GitHub credentials.
    env = {key: value for key, value in os.environ.items() if key != "GH_TOKEN"}
    subprocess.run([sys.executable, "-B", "scripts/collect_project_history.py", "--source", source,
                    "--history-dir", str(history_dir)], env=env, check=True)
    collected = {}
    for file in source_dir.iterdir():
        if not SNAPSHOT.fullmatch(file.name) or file.is_symlink() or not file.is_file():
            raise UpdateError(f"Unexpected collector output: {file.name!r}")
        collected[file.name] = file.read_bytes()
    if any(collected.get(name) != content for name, content in history.items()):
        raise UpdateError("The collector changed an existing observation")
    return {name: content for name, content in collected.items() if name not in history}


def review_tree(base, directory, additions, temp_dir):
    env = {**os.environ, "GIT_INDEX_FILE": str(temp_dir / "index")}
    git("read-tree", base, env=env)
    for name, blob in additions.items():
        git("update-index", "--add", "--cacheinfo", f"100644,{blob},{directory}/{name}", env=env)
    # Unchanged blobs are already on origin and can remain outside this partial clone.
    return sha(git("write-tree", "--missing-ok", env=env))


def ensure_pull_request(branch, base, tip, title):
    repo = os.environ["GITHUB_REPOSITORY"]
    owner = repo.split("/", 1)[0]
    endpoint = f"repos/{repo}/pulls"
    prs = json.loads(run("gh", "api", "--method", "GET", endpoint,
                         "-f", "state=open", "-f", f"head={owner}:{branch}", remote=True))
    if prs:
        pr, = prs
        if pr["base"]["ref"] != base or pr["head"]["sha"] != tip:
            raise UpdateError("The existing pull request target or review head changed")
    else:
        closed = json.loads(run("gh", "api", "--method", "GET", endpoint,
                                "-f", "state=closed", "-f", f"head={owner}:{branch}",
                                "-f", f"base={base}", "-f", "sort=created",
                                "-f", "direction=desc", "-f", "per_page=1", remote=True))
        if closed:
            last_review = closed[0]
            if last_review["head"]["sha"] == tip and not last_review["merged_at"]:
                report(f"Review closed without merging {last_review['html_url']}")
                return
        body = ("事業者が公表した事業情報に基づく観測記録の追加です。\n\n"
                "**Files changed** で観測日時、出典、事業情報の差分を確認し、"
                "マージする場合は **Verify public data** の成功を確認してください。"
                "**Approve workflows to run** が表示されたら選んでください。")
        pr = json.loads(run("gh", "api", "--method", "POST", endpoint,
                             "-f", f"head={branch}", "-f", f"base={base}",
                             "-f", f"title={title}", "-f", f"body={body}", remote=True))
        if pr["head"]["sha"] != tip:
            raise UpdateError("The review head changed while opening the pull request")
    report(f"Review {pr['html_url']}")


def confirm_publication_refs(base_ref, base, ref, tip, directory):
    current = branch_tips(base_ref, ref)
    if current.get(ref) != tip:
        raise UpdateError("The review branch changed during collection. Run the workflow again.")
    latest = current[base_ref]
    if latest != base:
        remote_git("fetch", "--filter=blob:none", "--no-tags", "--no-write-fetch-head", "origin", latest)
        if sha(git("merge-base", base, latest)) != base:
            raise UpdateError("The default branch diverged during collection. Run the workflow again.")
        if git("diff-tree", "--no-commit-id", "--name-only", "-r", base, latest,
               "--", *COLLECTOR_CODE, directory):
            raise UpdateError("The collector or accepted history changed during collection. Run the workflow again.")


def publish(source):
    base_branch = os.environ["BASE_BRANCH"]
    branch = f"automation/project-history-{source}"
    base_ref, ref = f"refs/heads/{base_branch}", f"refs/heads/{branch}"
    refs = branch_tips(base_ref, ref)
    base, tip = refs[base_ref], refs.get(ref)
    remote_git("fetch", "--filter=blob:none", "--no-tags", "--no-write-fetch-head", "origin", *refs.values())
    if git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD", base,
           "--", *COLLECTOR_CODE):
        raise UpdateError("The collector code on the default branch has changed. Run the workflow again.")
    directory = f"{PUBLISHED}/{source}"
    accepted = accepted_history(base, directory)
    pending = {}
    if tip:
        common = sha(git("merge-base", base, tip))
        for name, blob in append_only_changes(common, tip, directory).items():
            if name in accepted:
                if accepted[name] != blob:
                    raise UpdateError(f"Conflicting versions of observation {name}")
            else:
                pending[name] = blob
    history = {name: remote_git("cat-file", "blob", blob) for name, blob in (accepted | pending).items()}
    title = f"{SOURCE_TITLES[source]}の事業履歴を更新"
    with TemporaryDirectory() as temp:
        temp_dir = Path(temp)
        try:
            additions = collect(source, history, temp_dir)
        except subprocess.CalledProcessError:
            if pending and branch_tips(base_ref, ref) == refs:
                ensure_pull_request(branch, base_branch, tip, title)
            raise
        if not additions and not pending:
            report(f"{source} has no new observations.")
            return
        if additions:
            pending.update({name: sha(git("hash-object", "-w", "--stdin", input=content))
                            for name, content in additions.items()})
            tree = review_tree(base, directory, pending, temp_dir)
            parents = ["-p", base]
            if tip and common != tip:
                parents.extend(["-p", tip])
            env = {**os.environ, "GIT_AUTHOR_NAME": BOT_NAME, "GIT_AUTHOR_EMAIL": BOT_EMAIL,
                   "GIT_COMMITTER_NAME": BOT_NAME, "GIT_COMMITTER_EMAIL": BOT_EMAIL}
            tip = sha(git("commit-tree", tree, *parents, "-m", title, env=env))
            confirm_publication_refs(base_ref, base, ref, refs.get(ref), directory)
            remote_git("push", "origin", f"{tip}:{ref}")
            report(f"Saved {len(additions)} new observations for {source}.")
    confirm_publication_refs(base_ref, base, ref, tip, directory)
    ensure_pull_request(branch, base_branch, tip, title)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=SOURCE_TITLES, required=True)
    args = parser.parse_args()
    try:
        publish(args.source)
    except (KeyError, OSError, subprocess.CalledProcessError, UpdateError, ValueError) as error:
        parser.exit(1, f"Project history review failed: {error}\n")


if __name__ == "__main__":
    main()
