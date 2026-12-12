"""Collect project history and persist it on a manually reviewed branch."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import sleep

from source_update_pr import BOT_EMAIL, BOT_NAME, UpdateError, git, report, run, sha


SOURCE_TITLES = {
    "osaka-retail-new-fy2026": "大阪府の大型店新設届出（令和8年度）",
    "osaka-naniwasuji": "なにわ筋線",
    "tokyo-yurakucho": "有楽町線延伸",
    "tokyo-yurakucho-progress": "有楽町線延伸の工事進捗",
}
PUBLISHED = "data/published/project-history"
ORIGINALS = "data/raw/development-discovery"
PDF_NAME = re.compile(r"[0-9a-f]{64}\.pdf")
MAX_PDF_BYTES = 20 * 1024 * 1024
COLLECTOR_CODE = (
    "scripts/osaka_retail_notices.py",
    "scripts/collect_project_history.py",
    "scripts/project_observation_report.py",
    "scripts/project_sources.py",
    "scripts/project_history_review.py",
    "scripts/source_update_pr.py",
)
PROJECT_COLLECTOR = "scripts/collect_project_history.py"
DISCOVERY_COLLECTOR = "scripts/collect_development_discovery.py"
DISCOVERY_CODE = (*COLLECTOR_CODE, DISCOVERY_COLLECTOR, "scripts/project_collection_schedule.py", ":(glob)scripts/discovery_*.py",
                  "requirements-development-discovery.txt")
SOURCE_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
SNAPSHOT = re.compile(r"[0-9]{4}(?:-[0-9]{2}){2}T[0-9]{2}(?:-[0-9]{2}){2}Z\.json")


def source_settings(source):
    if source in SOURCE_TITLES:
        return PROJECT_COLLECTOR, SOURCE_TITLES[source], COLLECTOR_CODE
    if not SOURCE_SLUG.fullmatch(source):
        raise UpdateError(f"Unknown source: {source!r}")
    from collect_development_discovery import SOURCES

    if source not in SOURCES:
        raise UpdateError(f"Unknown source: {source!r}")
    return DISCOVERY_COLLECTOR, SOURCES[source]["project"], DISCOVERY_CODE


def remote_git(*args):
    return git("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
               "-c", "credential.interactive=false", *args, remote=True)


def branch_tips(*refs):
    lines = remote_git("ls-remote", "--refs", "origin", *refs).decode().splitlines()
    return {ref: sha(commit.encode()) for commit, ref in (line.split("\t") for line in lines)}


def append_only_changes(base, tip, directories):
    raw = git("diff-tree", "--raw", "--no-commit-id", "--no-renames", "-r", "-z", base, tip)
    entries = iter(raw.removesuffix(b"\0").split(b"\0"))
    changes = {}
    for info, path_bytes in zip(entries, entries):
        old_mode, new_mode, _, blob, status = info.removeprefix(b":").split()
        path = os.fsdecode(path_bytes)
        directory, _, name = path.rpartition("/")
        pattern = directories.get(directory)
        if (old_mode != b"000000" or new_mode != b"100644" or status != b"A"
                or not pattern or not pattern.fullmatch(name)):
            raise UpdateError(f"Unexpected review branch change: {path!r}")
        changes[path] = sha(blob)
    return changes


def accepted_files(base, directories):
    raw = git("ls-tree", "-r", "-z", base, "--", *(f"{directory}/" for directory in directories))
    files = {}
    for entry in raw.split(b"\0")[:-1]:
        info, path_bytes = entry.split(b"\t", 1)
        mode, kind, blob = info.split()
        path = os.fsdecode(path_bytes)
        directory, _, name = path.rpartition("/")
        pattern = directories.get(directory)
        if mode != b"100644" or kind != b"blob" or not pattern or not pattern.fullmatch(name):
            raise UpdateError(f"Unexpected accepted path: {path!r}")
        files[path] = sha(blob)
    return files


def collect(source, history, temp_dir, collector):
    history_dir = temp_dir / "history"
    source_dir = history_dir / source
    source_dir.mkdir(parents=True)
    for name, content in history.items():
        (source_dir / name).write_bytes(content)
    # The official source requests do not require GitHub credentials.
    env = {key: value for key, value in os.environ.items() if key != "GH_TOKEN"}
    command = [sys.executable, "-B", collector, "--source", source, "--history-dir", str(history_dir)]
    if collector == DISCOVERY_COLLECTOR:
        command.extend(["--originals-dir", str(temp_dir / "originals")])
    subprocess.run(command, env=env, check=True)
    collected = {}
    for file in source_dir.iterdir():
        if not SNAPSHOT.fullmatch(file.name) or file.is_symlink() or not file.is_file():
            raise UpdateError(f"Unexpected collector output: {file.name!r}")
        collected[file.name] = file.read_bytes()
    if any(collected.get(name) != content for name, content in history.items()):
        raise UpdateError("The collector changed an existing observation")
    return {name: content for name, content in collected.items() if name not in history}


def collected_originals(source, temp_dir, directory, existing):
    originals_dir = temp_dir / "originals"
    source_dir = originals_dir / source
    if originals_dir.is_symlink() or source_dir.is_symlink():
        raise UpdateError("Unexpected symlink in the originals output")
    if not source_dir.exists():
        return {}
    additions = {}
    for file in source_dir.iterdir():
        if (not PDF_NAME.fullmatch(file.name) or file.is_symlink() or not file.is_file()
                or file.stat().st_size > MAX_PDF_BYTES):
            raise UpdateError(f"Unexpected original PDF: {file.name!r}")
        content = file.read_bytes()
        if not content.startswith(b"%PDF-") or hashlib.sha256(content).hexdigest() != file.stem:
            raise UpdateError(f"The original PDF does not match its content digest: {file.name!r}")
        path = f"{directory}/{file.name}"
        blob = sha(git("hash-object", "-w", "--stdin", input=content))
        if path not in existing:
            additions[path] = blob
        elif existing[path] != blob:
            raise UpdateError(f"Conflicting versions of original PDF {file.name}")
    return additions


def review_tree(base, additions, temp_dir):
    env = {**os.environ, "GIT_INDEX_FILE": str(temp_dir / "index")}
    git("read-tree", base, env=env)
    for path, blob in additions.items():
        git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
    # Unchanged blobs are already on origin and can remain outside this partial clone.
    return sha(git("write-tree", "--missing-ok", env=env))


def pull_request_target_matches(pr, repo, branch, base):
    return all(
        side["ref"] == ref and (side["repo"] or {}).get("full_name", "").casefold() == repo.casefold()
        for side, ref in ((pr["head"], branch), (pr["base"], base))
    )


def open_pull_requests(endpoint, owner, branch):
    return json.loads(run("gh", "api", "--method", "GET", endpoint,
                          "-f", "state=open", "-f", f"head={owner}:{branch}", remote=True))


def await_pull_request_head(pr, endpoint, repo, branch, base, tip):
    owner = repo.split("/", 1)[0]
    ref = f"refs/heads/{branch}"
    number = pr["number"]
    for delay in (0, 1, 2, 4, 8):
        if delay:
            sleep(delay)
            prs = open_pull_requests(endpoint, owner, branch)
            if len(prs) != 1 or prs[0]["number"] != number:
                raise UpdateError("The open pull request changed while waiting for GitHub to update its head")
            pr = prs[0]
        if not pull_request_target_matches(pr, repo, branch, base):
            raise UpdateError("The existing pull request target changed")
        if branch_tips(ref).get(ref) != tip:
            raise UpdateError("The review branch changed while waiting for GitHub to update its pull request")
        reported = pr["head"]["sha"]
        if reported == tip:
            return pr
        if ((pr["user"] or {}).get("login") != BOT_NAME
                or sha(git("merge-base", sha(reported.encode()), tip)) != reported):
            raise UpdateError("The existing pull request head changed")
    raise UpdateError("GitHub has not updated the existing pull request head. Run the workflow again.")


def ensure_pull_request(branch, base, tip, title):
    repo = os.environ["GITHUB_REPOSITORY"]
    owner = repo.split("/", 1)[0]
    endpoint = f"repos/{repo}/pulls"
    prs = open_pull_requests(endpoint, owner, branch)
    if prs:
        if len(prs) != 1:
            raise UpdateError("Multiple open pull requests use the review branch")
        pr = await_pull_request_head(prs[0], endpoint, repo, branch, base, tip)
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


def confirm_publication_refs(base_ref, base, ref, tip, directories, code_paths):
    current = branch_tips(base_ref, ref)
    if current.get(ref) != tip:
        raise UpdateError("The review branch changed during collection. Run the workflow again.")
    latest = current[base_ref]
    if latest != base:
        remote_git("fetch", "--filter=blob:none", "--no-tags", "--no-write-fetch-head", "origin", latest)
        if sha(git("merge-base", base, latest)) != base:
            raise UpdateError("The default branch diverged during collection. Run the workflow again.")
        if git("diff-tree", "--no-commit-id", "--name-only", "-r", base, latest,
               "--", *code_paths, *directories):
            raise UpdateError("The collector or accepted history changed during collection. Run the workflow again.")


def publish(source):
    collector, project, code_paths = source_settings(source)
    base_branch = os.environ["BASE_BRANCH"]
    branch = f"automation/project-history-{source}"
    base_ref, ref = f"refs/heads/{base_branch}", f"refs/heads/{branch}"
    refs = branch_tips(base_ref, ref)
    base, tip = refs[base_ref], refs.get(ref)
    remote_git("fetch", "--filter=blob:none", "--no-tags", "--no-write-fetch-head", "origin", *refs.values())
    if git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD", base,
           "--", *code_paths):
        raise UpdateError("The collector code on the default branch has changed. Run the workflow again.")
    directory = f"{PUBLISHED}/{source}"
    originals = f"{ORIGINALS}/{source}"
    directories = {directory: SNAPSHOT}
    if collector == DISCOVERY_COLLECTOR:
        directories[originals] = PDF_NAME
    accepted = accepted_files(base, directories)
    pending = {}
    if tip:
        common = sha(git("merge-base", base, tip))
        for path, blob in append_only_changes(common, tip, directories).items():
            if path in accepted:
                if accepted[path] != blob:
                    raise UpdateError(f"Conflicting versions of {path}")
            else:
                pending[path] = blob
    existing = accepted | pending
    snapshots = {path.rpartition("/")[2]: blob for path, blob in existing.items()
                 if path.startswith(f"{directory}/")}
    previous = snapshots
    if collector == DISCOVERY_COLLECTOR and snapshots:
        # Each discovery observation includes its current tracking state.
        newest = max(snapshots)
        previous = {newest: snapshots[newest]}
    history = {name: remote_git("cat-file", "blob", blob) for name, blob in previous.items()}
    title = f"{project}の事業履歴を更新"
    with TemporaryDirectory() as temp:
        temp_dir = Path(temp)
        try:
            additions = collect(source, history, temp_dir, collector)
        except subprocess.CalledProcessError:
            if pending and branch_tips(base_ref, ref) == refs:
                ensure_pull_request(branch, base_branch, tip, title)
            raise
        new_originals = {}
        if collector == DISCOVERY_COLLECTOR:
            new_originals = collected_originals(source, temp_dir, originals, existing)
            if new_originals and not additions:
                raise UpdateError("The collector produced new originals without an observation")
        if not additions and not pending:
            report(f"{source} has no new observations.")
            return
        if additions:
            if additions.keys() & snapshots.keys():
                raise UpdateError("The collector produced the name of an existing observation")
            pending.update({f"{directory}/{name}": sha(git("hash-object", "-w", "--stdin", input=content))
                            for name, content in additions.items()})
            pending.update(new_originals)
            tree = review_tree(base, pending, temp_dir)
            parents = ["-p", base]
            if tip and common != tip:
                parents.extend(["-p", tip])
            env = {**os.environ, "GIT_AUTHOR_NAME": BOT_NAME, "GIT_AUTHOR_EMAIL": BOT_EMAIL,
                   "GIT_COMMITTER_NAME": BOT_NAME, "GIT_COMMITTER_EMAIL": BOT_EMAIL}
            tip = sha(git("commit-tree", tree, *parents, "-m", title, env=env))
            confirm_publication_refs(base_ref, base, ref, refs.get(ref), directories, code_paths)
            remote_git("push", "origin", f"{tip}:{ref}")
            report(f"Saved {len(additions)} new observations for {source}.")
    confirm_publication_refs(base_ref, base, ref, tip, directories, code_paths)
    ensure_pull_request(branch, base_branch, tip, title)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    args = parser.parse_args()
    try:
        publish(args.source)
    except (KeyError, OSError, subprocess.CalledProcessError, UpdateError, ValueError) as error:
        parser.exit(1, f"Project history review failed: {error}\n")


if __name__ == "__main__":
    main()
