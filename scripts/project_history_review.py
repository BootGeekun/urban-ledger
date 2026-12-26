"""Collect project history and persist it on a review branch."""

import argparse
from dataclasses import dataclass
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import sleep

import discovery_notice_scope
import discovery_yokohama
import osaka_city_retail
from project_history_index import PUBLISHED, SNAPSHOT, index_bytes, index_path
from project_period_evidence import check_citations
from project_periods import PERIOD_SOURCES, REASON as PERIOD_ERROR, reversed_periods
from source_update_pr import BOT_NAME, SHA, UpdateError, git, report, review_commit, run, sha


SOURCE_TITLES = {
    "osaka-city-retail-inspections": "大阪市の大型店届出の縦覧",
    "osaka-retail-new-fy2026": "大阪府の大型店新設届出（令和8年度）",
    "osaka-naniwasuji": "なにわ筋線",
    "tokyo-yurakucho": "有楽町線延伸",
    "tokyo-yurakucho-progress": "有楽町線延伸の工事進捗",
}
ORIGINALS = "data/raw/development-discovery"
ARCHIVE_SOURCE = "osaka-city-planning-inspections"
PDF_NAME = re.compile(r"[0-9a-f]{64}\.pdf")
MAX_PDF_BYTES = 20 * 1024 * 1024
COLLECTOR_CODE = (
    "scripts/inspection_fields.py",
    "scripts/osaka_city_retail.py",
    "scripts/osaka_retail_notices.py",
    "scripts/collect_project_history.py",
    "scripts/project_observation_report.py",
    "scripts/discovery_validation.py",
    "scripts/project_sources.py",
    "scripts/project_history_index.py",
    "scripts/project_history_review.py",
    "scripts/project_periods.py",
    "scripts/source_update_errors.py",
    "scripts/source_update_pr.py",
)
PROJECT_COLLECTOR = "scripts/collect_project_history.py"
DISCOVERY_COLLECTOR = "scripts/collect_development_discovery.py"
DISCOVERY_CODE = (*COLLECTOR_CODE, DISCOVERY_COLLECTOR, "scripts/project_collection_schedule.py",
                  "scripts/project_period_holds.py", "scripts/project_period_partial.py",
                  "scripts/project_period_evidence.py", "scripts/project_period_evidence.json",
                  ":(glob)scripts/discovery_*.py",
                  "requirements-development-discovery.txt")
SOURCE_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

INSPECTION_VALIDATORS = {
    **{source: partial(discovery_notice_scope.validate_candidate, source)
       for source in discovery_notice_scope.SOURCES},
    osaka_city_retail.SOURCE_ID: osaka_city_retail.validate_candidate,
    discovery_yokohama.SOURCE_ID: discovery_yokohama.validate_candidate,
}


def validate_inspection(source, content, name):
    if source in INSPECTION_VALIDATORS:
        INSPECTION_VALIDATORS[source](content, name)
    if source in PERIOD_SOURCES:
        data = json.loads(content)
        if data["source"] != source:
            raise ValueError("Unexpected inspection source")
        if reversed_periods(data):
            raise ValueError(PERIOD_ERROR)
        for row in data.get("projects", []):
            if "periodEvidence" in row:
                check_citations(source, row, data["observedAt"])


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


def next_index(base, source, changes):
    """Use the accepted index prefix so a sparse checkout needs only the new observations."""
    snapshots = ((Path(path).name, remote_git("cat-file", "blob", blob))
                 for path, blob in sorted(changes.items()) if path.startswith(f"{PUBLISHED}/{source}/"))
    previous = remote_git("cat-file", "blob", f"{base}:{index_path(source)}")
    try:
        return index_bytes(source, snapshots, previous)
    except (KeyError, ValueError, TypeError) as exc:
        raise UpdateError("Could not extend the accepted project history index") from exc


def append_only_changes(base, tip, directories, source, *, legacy=False):
    raw = git("diff-tree", "--raw", "--no-commit-id", "--no-renames", "-r", "-z", base, tip)
    entries = iter(raw.removesuffix(b"\0").split(b"\0"))
    changes = {}
    index = None
    for info, path_bytes in zip(entries, entries):
        old_mode, new_mode, _, blob, status = info.removeprefix(b":").split()
        path = os.fsdecode(path_bytes)
        if (path == index_path(source) and old_mode == new_mode == b"100644" and status == b"M"):
            index = sha(blob)
            continue
        directory, _, name = path.rpartition("/")
        pattern = directories.get(directory)
        if (old_mode != b"000000" or new_mode != b"100644" or status != b"A"
                or not pattern or not pattern.fullmatch(name)):
            raise UpdateError(f"Unexpected review branch change: {path!r}")
        changes[path] = sha(blob)
    # The single mutable companion is only valid as an exact projection of the new records.
    if changes or index:
        # Only read_review may import observations from before the first index.
        # The admission policy never opts in to accepting a missing companion.
        if legacy and not index and any(path.startswith(f"{PUBLISHED}/{source}/") for path in changes):
            return changes
        if (not index or not any(path.startswith(f"{PUBLISHED}/{source}/") for path in changes)
                or remote_git("cat-file", "blob", index) != next_index(base, source, changes)):
            raise UpdateError("Project history index does not match the new observations")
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
    env = {key: value for key, value in os.environ.items() if key not in {"GH_TOKEN", "GITHUB_TOKEN"}}
    command = [sys.executable, "-B", collector, "--source", source, "--history-dir", str(history_dir)]
    if collector == DISCOVERY_COLLECTOR:
        command.extend(["--originals-dir", str(temp_dir / "originals"), "--record-coverage"])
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
    if source != ARCHIVE_SOURCE:
        raise UpdateError("This source does not permit archiving original documents")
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
    publisher = os.environ.get("DATA_PUBLISHER_APP_SLUG", "")
    allowed_publishers = {BOT_NAME, f"{publisher}[bot]"} if SOURCE_SLUG.fullmatch(publisher) else {BOT_NAME}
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
        if ((pr["user"] or {}).get("login") not in allowed_publishers
                or sha(git("merge-base", sha(reported.encode()), tip)) != reported):
            raise UpdateError("The existing pull request head changed")
    raise UpdateError("GitHub has not updated the existing pull request head. Run the workflow again.")


def last_closed_review(endpoint, owner, branch, base):
    closed = json.loads(run("gh", "api", "--method", "GET", endpoint,
                            "-f", "state=closed", "-f", f"head={owner}:{branch}",
                            "-f", f"base={base}", "-f", "sort=created",
                            "-f", "direction=desc", "-f", "per_page=1", remote=True))
    return closed[0] if closed else None


def check_pending_inspection_review(review):
    # Do not carry a rejected inspection snapshot
    # onto a new branch tip, even if another edition has become available.
    repo = os.environ["GITHUB_REPOSITORY"]
    owner = repo.split("/", 1)[0]
    endpoint = f"repos/{repo}/pulls"
    if open_pull_requests(endpoint, owner, review.branch):
        return
    closed = last_closed_review(endpoint, owner, review.branch, review.base_branch)
    if closed and not closed["merged_at"] and closed["head"]["sha"] == review.tip:
        raise UpdateError("Closed inspection review. Inspect the pending branch before collecting another edition.")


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
        last_review = last_closed_review(endpoint, owner, branch, base)
        if last_review and last_review["head"]["sha"] == tip and not last_review["merged_at"]:
            report(f"Review closed without merging {last_review['html_url']}")
            return
        body = ("事業者が公表した事業情報に基づく観測記録の追加です。\n\n"
                "**Verify public data** を実行し、自動採用が有効な場合は対象かどうかを判定します。"
                "**Approve workflows to run** が表示されたら選んでください。"
                "手動確認が必要な場合は、**Checks** と **Files changed** で検証結果、観測日時、"
                "出典、事業情報の差分を確認し、採用する場合はマージしてください。")
        if branch == f"automation/project-history-{discovery_yokohama.SOURCE_ID}":
            body += ("\n\n横浜市の縦覧は個別URLと開始日で識別します。同じURLで期間が重なる場合は"
                     "開始日の訂正か、新しい縦覧かを原表で確認してください。掲載終了から計画の中止は判断できません。")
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


@dataclass(frozen=True)
class Review:
    collector: str
    title: str
    code_paths: tuple[str, ...]
    base_branch: str
    branch: str
    base: str
    tip: str | None
    common: str | None
    directories: dict[str, re.Pattern]
    accepted: dict[str, str]
    pending: dict[str, str]
    legacy: bool = False


def read_review(source, prepared=None):
    collector, project, code_paths = source_settings(source)
    code_paths = (*code_paths, index_path(source))
    base_branch = os.environ["BASE_BRANCH"]
    branch = f"automation/project-history-{source}"
    base_ref, ref = f"refs/heads/{base_branch}", f"refs/heads/{branch}"
    refs = branch_tips(base_ref, ref)
    base, tip = refs[base_ref], refs.get(ref)
    remote_git("fetch", "--filter=blob:none", "--no-tags", "--no-write-fetch-head", "origin", *refs.values())
    directory = f"{PUBLISHED}/{source}"
    directories = {directory: SNAPSHOT}
    if collector == DISCOVERY_COLLECTOR and source == ARCHIVE_SOURCE:
        directories[f"{ORIGINALS}/{source}"] = PDF_NAME
    if prepared is not None:
        base, tip = prepared
        confirm_publication_refs(base_ref, base, ref, tip, directories, code_paths)
    if git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD", base, "--", *code_paths):
        raise UpdateError("The collector code on the default branch has changed. Run the workflow again.")
    accepted = accepted_files(base, directories)
    common = None
    pending = {}
    legacy = False
    if tip:
        common = sha(git("merge-base", base, tip))
        legacy = not git("ls-tree", "-z", common, "--", index_path(source))
        for path, blob in append_only_changes(common, tip, directories, source, legacy=legacy).items():
            if path in accepted:
                if accepted[path] != blob:
                    raise UpdateError(f"Conflicting versions of {path}")
            else:
                # Older pending PRs can predate the gate. Never attest or append over one.
                if source in PERIOD_SOURCES and path.startswith(directory + "/"):
                    validate_inspection(source, remote_git("cat-file", "blob", blob), Path(path).name)
                pending[path] = blob
    return Review(collector, f"{project}の事業履歴を更新", code_paths, base_branch, branch,
                  base, tip, common, directories, accepted, pending, legacy)


def prepare(source, output):
    review = read_review(source)
    directory = f"{PUBLISHED}/{source}"
    existing = review.accepted | review.pending
    snapshots = {path.rpartition("/")[2]: blob for path, blob in existing.items()
                 if path.startswith(f"{directory}/")}
    previous = snapshots
    if review.collector == DISCOVERY_COLLECTOR and snapshots:
        # Each discovery observation includes its current tracking state.
        newest = max(snapshots)
        previous = {newest: snapshots[newest]}
    history = {name: remote_git("cat-file", "blob", blob) for name, blob in previous.items()}
    with TemporaryDirectory() as temp:
        temp_dir = Path(temp)
        try:
            additions = collect(source, history, temp_dir, review.collector)
        except subprocess.CalledProcessError:
            if review.pending:
                save_candidate(output, source, review)
            raise
        new_originals = {}
        if review.collector == DISCOVERY_COLLECTOR:
            new_originals = collected_originals(source, temp_dir, f"{ORIGINALS}/{source}", existing)
            if new_originals and not additions:
                raise UpdateError("The collector produced new originals without an observation")
        if not additions and not review.pending:
            report(f"{source} has no new observations.")
            return
        if additions.keys() & snapshots.keys():
            raise UpdateError("The collector produced the name of an existing observation")
        for name, content in additions.items():
            validate_inspection(source, content, name)
            target = output / "observations" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        for path, blob in new_originals.items():
            target = output / "originals" / source / Path(path).name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(git("cat-file", "blob", blob))
        marker = temp_dir / "history" / ".complete"
        complete = not review.pending and (
            review.collector == PROJECT_COLLECTOR or
            (marker.is_file() and not marker.is_symlink() and marker.read_bytes() == f"{source}\n".encode())
        )
        save_candidate(output, source, review, complete=complete)


def save_candidate(output, source, review, *, complete=False):
    output.mkdir(parents=True, exist_ok=True)
    (output / "candidate.json").write_text(json.dumps({
        "source": source, "base": review.base, "tip": review.tip, "complete": complete,
    }), encoding="utf-8")


def publish_candidate(source, candidate):
    plan = json.loads((candidate / "candidate.json").read_text(encoding="utf-8"))
    base, tip = plan["base"], plan["tip"]
    if plan["source"] != source or not SHA.fullmatch(base) or (tip is not None and not SHA.fullmatch(tip)):
        raise UpdateError("The prepared observations do not match the requested source or Git refs")
    review = read_review(source, (base, tip))
    directory = f"{PUBLISHED}/{source}"
    existing = review.accepted | review.pending
    paths = candidate / "observations"
    new = {}
    if paths.is_symlink():
        raise UpdateError("Unexpected symlink in the prepared observations")
    for path in paths.iterdir() if paths.exists() else ():
        name = f"{directory}/{path.name}"
        if not SNAPSHOT.fullmatch(path.name) or path.is_symlink() or not path.is_file() or name in existing:
            raise UpdateError(f"Unexpected prepared observation: {path.name!r}")
        content = path.read_bytes()
        validate_inspection(source, content, path.name)
        new[name] = sha(git("hash-object", "-w", "--stdin", input=content))
    originals = f"{ORIGINALS}/{source}"
    additions = collected_originals(source, candidate, originals, existing)
    if additions and not new:
        raise UpdateError("The collector produced new originals without an observation")
    if not new and not review.pending:
        raise UpdateError("The prepared update contains no pending or new observations")
    base_ref, ref = f"refs/heads/{review.base_branch}", f"refs/heads/{review.branch}"
    if new or (review.pending and review.legacy):
        if source in INSPECTION_VALIDATORS and review.pending:
            check_pending_inspection_review(review)
        changes = review.pending | new | additions
        index = next_index(base, source, changes)
        changes[index_path(source)] = sha(git("hash-object", "-w", "--stdin", input=index))
        with TemporaryDirectory() as temp:
            tree = review_tree(base, changes, Path(temp))
        message = review.title
        if plan.get("complete") is True and not review.pending:
            message += f"\n\nProject-Collection: {source} complete"
        commit = review_commit(base, tree, message + "\n", tip if review.common != tip else None)
        confirm_publication_refs(base_ref, base, ref, tip, review.directories, review.code_paths)
        remote_git("push", f"--force-with-lease={ref}:{tip or ''}", "origin", f"{commit}:{ref}")
        tip = commit
        report(f"Saved {len(new)} new observations for {source}.")
    confirm_publication_refs(base_ref, base, ref, tip, review.directories, review.code_paths)
    ensure_pull_request(review.branch, review.base_branch, tip, review.title)


def publish(source):
    with TemporaryDirectory() as temp:
        output = Path(temp)
        try:
            prepare(source, output)
        except subprocess.CalledProcessError:
            if (output / "candidate.json").exists():
                publish_candidate(source, output)
            raise
        if (output / "candidate.json").exists():
            publish_candidate(source, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare", type=Path)
    mode.add_argument("--publish", type=Path)
    args = parser.parse_args()
    try:
        if args.prepare is not None:
            prepare(args.source, args.prepare)
        elif args.publish is not None:
            publish_candidate(args.source, args.publish)
        else:
            publish(args.source)
    except (KeyError, OSError, subprocess.CalledProcessError, TypeError, UpdateError, ValueError) as error:
        parser.exit(1, f"Project history review failed: {error}\n")


if __name__ == "__main__":
    main()
