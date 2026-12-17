#!/usr/bin/env python3
"""Measure tracked files at a Git revision and the clone's local object storage."""

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html import escape
import json
import os
from pathlib import Path
import subprocess
import sys


GITHUB_DIRECTORY_ENTRIES = 3000
GITHUB_FILE_WARNING_BYTES = 50 * 1024**2
GITHUB_FILE_LIMIT_BYTES = 100 * 1024**2
WATCH_BYTES = 1_000_000_000
REVIEW_BYTES = 2_000_000_000
FOCUS = ("data/raw", "data/derived", "data/published", "data/published/regional-insights", "data/insights")


class GitError(Exception):
    pass


def git(repo, *args):
    # Keep measurement offline even with Git versions predating GIT_NO_LAZY_FETCH.
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
               GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    proc = subprocess.run(["git", "-C", str(repo), *args], env=env, capture_output=True, check=False)
    if proc.returncode:
        raise GitError(proc.stderr.decode("utf-8", "replace").strip() or f"Git {args[0]} failed")
    return proc.stdout


def resolve(repo, ref):
    return git(repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode("ascii").strip()


def timestamp(repo, commit):
    raw = git(repo, "show", "-s", "--format=%ct", commit)
    return datetime.fromtimestamp(int(raw), tz=timezone.utc)


@dataclass
class Directory:
    entries: int = 0
    files: int = 0
    known_bytes: int = 0
    unknown_sizes: int = 0

    def record_file(self, size):
        self.files += 1
        if size is None:
            self.unknown_sizes += 1
        else:
            self.known_bytes += size

    def as_dict(self):
        return dict(entries=self.entries, files=self.files, bytes=self.known_bytes if not self.unknown_sizes else None,
                    knownBytes=self.known_bytes, unknownSizes=self.unknown_sizes)


def parent(path):
    return path.rpartition("/")[0]


def ancestors(path):
    while path:
        yield path
        path = parent(path)
    yield ""


def local_blob_sizes(repo):
    # Asking Git for each promised blob by ID (including via ls-tree -l) can
    # fetch it or abort the entire scan. Enumerate only objects already present.
    listing = git(repo, "cat-file", "--batch-all-objects", "--unordered",
                  "--batch-check=%(objectname) %(objecttype) %(objectsize)")
    sizes = {}
    for row in listing.splitlines():
        oid, kind, size = row.split()
        if kind == b"blob":
            sizes[oid] = int(size)
    return sizes


def tree(repo, commit, top, blob_sizes):
    output = git(repo, "ls-tree", "-r", "-t", "-z", "--full-tree", commit)
    directories = {name: Directory() for name in ("", *FOCUS)}
    files = {}
    sizes = {}
    other_entries = Counter()
    for entry in output.split(b"\0"):
        if not entry:
            continue
        meta, raw_path = entry.split(b"\t", 1)
        mode, kind, oid = meta.split()
        path = raw_path.decode("utf-8", "surrogateescape")
        directory = parent(path)
        directories.setdefault(directory, Directory()).entries += 1
        if kind == b"tree":
            directories.setdefault(path, Directory())
        elif mode in (b"100644", b"100755"):
            size = blob_sizes.get(oid)
            files[path] = (mode, oid)
            sizes[path] = size
            for dirname in ancestors(directory):
                directories[dirname].record_file(size)
        else:
            other_entries["symlinks" if mode == b"120000" else "gitlinks" if mode == b"160000" else "other"] += 1

    by_size = sorted(((path, size) for path, size in sizes.items() if size is not None), key=lambda row: (-row[1], row[0]))
    top_files = [dict(path=path, bytes=size) for path, size in by_size[:top]]
    large_files = [dict(path=path, bytes=size, overGitHubLimit=size > GITHUB_FILE_LIMIT_BYTES)
                   for path, size in by_size if size > GITHUB_FILE_WARNING_BYTES]
    wide_directories = [dict(path=name or ".", entries=row.entries) for name, row in directories.items()
                        if row.entries > GITHUB_DIRECTORY_ENTRIES]
    widest = min(directories, key=lambda name: (-directories[name].entries, name))
    totals = directories[""].as_dict()
    status = "incomplete" if totals["bytes"] is None else "measured"
    storage_level = None if totals["bytes"] is None else (
        "review" if totals["bytes"] >= REVIEW_BYTES else "watch" if totals["bytes"] >= WATCH_BYTES else "within_guide"
    )
    return dict(
        status=status, totals=totals,
        directories={name or ".": row.as_dict() for name, row in sorted(directories.items())},
        topFiles=top_files, largeFiles=large_files,
        widestDirectory=dict(path=widest or ".", entries=directories[widest].entries),
        wideDirectories=sorted(wide_directories, key=lambda item: (-item["entries"], item["path"])),
        storageLevel=storage_level, otherEntries=dict(other_entries),
    ), files


def git_storage(repo):
    counts = {}
    for line in git(repo, "count-objects", "-v").splitlines():
        key, _, value = line.partition(b": ")
        if key in (b"size", b"size-pack", b"packs"):
            counts[key] = int(value)
    return dict(looseBytes=counts[b"size"] * 1024, packBytes=counts[b"size-pack"] * 1024, packs=counts[b"packs"])


def baseline(repo, commit, date, shallow, base):
    if base is not None:
        return {"kind": "explicit", "commit": resolve(repo, base)}
    cutoff = date - timedelta(days=30)
    result = {"kind": "30_days", "cutoff": cutoff.isoformat()}
    if shallow:
        return {**result, "status": "unavailable", "reason": "shallow_history"}
    oldest = git(repo, "rev-list", "--first-parent", "--max-count=1", f"--before={cutoff.isoformat()}", commit)
    if not oldest:
        return {**result, "status": "unavailable", "reason": "insufficient_history"}
    return {**result, "commit": oldest.decode("ascii").strip()}


def delta(before, after):
    if before is None or after is None:
        return None
    return after - before


def compare(current, files, previous, old_files):
    root = dict(entries=0, files=0, bytes=0)
    diff = {}
    for path in sorted(current["directories"].keys() | previous["directories"].keys()):
        before = previous["directories"].get(path, root)
        after = current["directories"].get(path, root)
        changes = {key: delta(before[key], after[key]) for key in root}
        if any(value != 0 for value in changes.values()):
            diff[path] = changes
    return dict(
        status="measured" if current["status"] == previous["status"] == "measured" else "incomplete",
        directories=diff,
        totals={key: delta(previous["totals"][key], current["totals"][key]) for key in root},
        fileChanges=dict(added=len(files.keys() - old_files.keys()), removed=len(old_files.keys() - files.keys()),
                         modified=sum(files[path] != old_files[path] for path in files.keys() & old_files.keys())),
    )


def measure(repo, ref="HEAD", base=None, top=10):
    commit = resolve(repo, ref)
    date = timestamp(repo, commit)
    shallow = git(repo, "rev-parse", "--is-shallow-repository").strip() == b"true"
    blob_sizes = local_blob_sizes(repo)
    current, files = tree(repo, commit, top, blob_sizes)
    comparison = baseline(repo, commit, date, shallow, base)
    if "commit" in comparison:
        old = comparison["commit"]
        try:
            previous, old_files = (current, files) if old == commit else tree(repo, old, 0, blob_sizes)
        except GitError:
            comparison.update(status="unavailable", reason="missing_baseline_objects")
        else:
            comparison.update(committedAt=timestamp(repo, old).isoformat(), **compare(current, files, previous, old_files))
    return dict(
        schemaVersion=1, commit=commit, committedAt=date.isoformat(), shallow=shallow,
        **current, comparison=comparison, localGit=git_storage(repo),
        thresholds=dict(directoryEntries=GITHUB_DIRECTORY_ENTRIES, fileWarningBytes=GITHUB_FILE_WARNING_BYTES,
                        fileLimitBytes=GITHUB_FILE_LIMIT_BYTES, watchBytes=WATCH_BYTES, reviewBytes=REVIEW_BYTES),
    )


def number(value, *, signed=False):
    if value is None:
        return "未確認"
    return f"{value:+,}" if signed and value else f"{value:,}"


def path_label(path):
    printable = "".join(c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in path)
    return "<code>" + escape(printable).replace("|", "&#124;") + "</code>"


def markdown(report):
    lines = [
        "## urban-ledger 容量計測", "",
        f"対象 `{report['commit']}`（{report['committedAt']}）", "",
        "Gitに登録された通常ファイルの非圧縮サイズを集計します。シンボリックリンクとサブモジュールは直下エントリに数えます。", "",
        "| ディレクトリ | ファイル数 | 非圧縮バイト | 直下エントリ |",
        "| --- | ---: | ---: | ---: |",
    ]
    focus = [name for name in report["directories"] if name in (".", *FOCUS) or "/" not in name]
    for name in focus:
        row = report["directories"][name]
        lines.append(f"| {path_label(name)} | {number(row['files'])} | {number(row['bytes'])} | {number(row['entries'])} |")
    totals = report["totals"]
    if totals["unknownSizes"]:
        lines += ["", f"{number(totals['unknownSizes'])}ファイルのGitオブジェクトをローカルで確認できません。"
                  f"確認できた部分は {number(totals['knownBytes'])} バイトです。"]
    guide = {"within_guide": "1 GB未満", "watch": "1 GB以上。増加傾向を確認", "review": "2 GB以上。大容量原本の保管先を検討"}
    lines += ["", f"リポジトリの運用目安（非圧縮）　{guide.get(report['storageLevel'], '未確認')}"]
    local = report["localGit"]
    lines += ["", f"ローカルGitの圧縮保管量　パック {number(local['packBytes'])} バイト（{local['packs']}本）、"
              f"ルースオブジェクト {number(local['looseBytes'])} バイト。クローン全体のKiB集計を換算しています。"]
    comparison = report["comparison"]
    if "totals" in comparison:
        lines += ["", f"比較元 `{comparison['commit']}`（{comparison['committedAt']}）",
                  f"ファイル数 {number(comparison['totals']['files'], signed=True)}、"
                  f"非圧縮バイト {number(comparison['totals']['bytes'], signed=True)}。"]
        changed = [name for name in focus if name != "." and name in comparison["directories"]]
        if changed:
            lines += ["", "| ディレクトリ | ファイル数の増減 | 非圧縮バイトの増減 |", "| --- | ---: | ---: |"]
            for name in changed:
                row = comparison["directories"][name]
                lines.append(f"| {path_label(name)} | {number(row['files'], signed=True)} | {number(row['bytes'], signed=True)} |")
    else:
        reason = {"shallow_history": "浅いクローン", "insufficient_history": "30日前までの履歴がない",
                  "missing_baseline_objects": "比較元のGitオブジェクト不足"}[comparison["reason"]]
        lines += ["", f"容量の増減は未確認です（{reason}）。"]
    widest = report["widestDirectory"]
    lines += ["", f"直下エントリの最多　{path_label(widest['path'])} の {number(widest['entries'])}件"
              f"（GitHubの目安 {number(report['thresholds']['directoryEntries'])}件）。"]
    if report["wideDirectories"]:
        lines += ["", "GitHubの目安（直下3,000エントリ）を超えるディレクトリ", ""]
        lines += [f"- {path_label(row['path'])}　{number(row['entries'])}件" for row in report["wideDirectories"]]
    if report["largeFiles"]:
        lines += ["", "大容量ファイル（GitHubの警告目安50 MiB、単一ファイル上限100 MiB）", ""]
        lines += [f"- {path_label(row['path'])}　{number(row['bytes'])} バイト"
                  + ("（100 MiB超）" if row["overGitHubLimit"] else "") for row in report["largeFiles"]]
    if report["topFiles"]:
        lines += ["", "非圧縮サイズ上位（計測できたファイル）", ""]
        lines += [f"- {path_label(row['path'])}　{number(row['bytes'])} バイト" for row in report["topFiles"]]
    lines += ["", "[GitHubのリポジトリの制限](https://docs.github.com/en/repositories/creating-and-managing-repositories/repository-limits)"]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--base", help="Compare with this revision instead of the automatic 30-day baseline")
    parser.add_argument("--top", type=int, default=10, help="Number of largest tracked files to show")
    parser.add_argument("--json", action="store_true", help="Write JSON instead of Markdown to stdout")
    parser.add_argument("--step-summary", action="store_true", help="Append Markdown to GITHUB_STEP_SUMMARY")
    args = parser.parse_args(argv)
    if args.top < 0:
        parser.error("--top must be nonnegative")
    summary = os.environ.get("GITHUB_STEP_SUMMARY") if args.step_summary else None
    if args.step_summary and not summary:
        parser.error("--step-summary requires GITHUB_STEP_SUMMARY")
    try:
        report = measure(args.repo, ref=args.commit, base=args.base, top=args.top)
        report_text = markdown(report) if summary or not args.json else None
        if summary:
            with Path(summary).open("a", encoding="utf-8") as stream:
                stream.write("\n" + report_text)
    except (GitError, OSError, ValueError) as exc:
        print(f"容量計測を確認できません。{exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=True, indent=2))
    else:
        print(report_text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
