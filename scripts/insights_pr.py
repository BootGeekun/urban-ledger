"""Prepare and submit a reproducible regional insights diff for review."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from insights import basis
from insights.inputs import check_manifest, digest
from source_update_pr import Review, SHA, UpdateError, git, report, review_commit, sha


PUBLICATION = "data/published/regional-insights"
CATALOG = f"{PUBLICATION}/current.json".encode()
AREA = re.compile(rb"data/published/regional-insights/areas/[0-9]{5}\.json")
SUPPLEMENTS = ("family-services", "insight-comparisons")
SUPPLEMENT = re.compile(rb"data/published/(family-services|insight-comparisons)/(current\.json|areas/([0-9]{5})\.json)")
VERSION = re.compile(r"[0-9a-f]{64}")
SUMMARY_COUNTS = ("total", "changed", "removed", "withdrawn", "withheld",
                  "payloadBytes", "catalogBytes", "planRevisionDistricts")
PURPOSE_LABELS = {"common": "地域共通", "sell": "売却", "buy": "購入", "move": "引っ越し", "land": "土地活用"}
TITLE = "地域分析の更新"


def validate_base(base):
    if not SHA.fullmatch(base) or sha(git("rev-parse", "HEAD")) != base:
        raise UpdateError("The insights base must match the checked-out commit")


def split_paths(raw):
    return raw.removesuffix(b"\0").split(b"\0") if raw else []


def read_summary(path):
    value = json.loads(path.read_bytes())
    if (not isinstance(value, dict) or not isinstance(value.get("version"), str)
            or not VERSION.fullmatch(value["version"])):
        raise UpdateError("Invalid regional insights update summary")
    coverage, evidence = value.get("coverage"), value.get("evidenceCounts")
    if not isinstance(coverage, dict) or not isinstance(evidence, dict) or coverage.keys() - PURPOSE_LABELS.keys():
        raise UpdateError("Invalid regional insights update summary")
    plan_areas = evidence.get("plan_revisions", 0)
    counts = [*(value.get(key) for key in SUMMARY_COUNTS), *coverage.values(), plan_areas]
    if (any(type(count) is not int or count < 0 for count in counts)
            or plan_areas > value["planRevisionDistricts"] or bool(plan_areas) != bool(value["planRevisionDistricts"])):
        raise UpdateError("Invalid regional insights update summary")
    if "citationCoverage" in value:
        try:
            basis.markdown(value["citationCoverage"])
        except (KeyError, TypeError, ValueError) as error:
            raise UpdateError("Invalid citation coverage in the regional insights summary") from error
    return value


def prepare_tree(base):
    tracked = git("diff", "--name-only", "--no-renames", "--no-ext-diff", "-z", base, "--")
    untracked = git("ls-files", "--others", "--exclude-standard", "-z")
    paths = sorted(set(split_paths(tracked) + split_paths(untracked)))
    for path in paths:
        if path != CATALOG and not AREA.fullmatch(path) and not SUPPLEMENT.fullmatch(path):
            raise UpdateError(f"Unexpected file in the generated insights diff: {path!r}")
    if not paths:
        return sha(git("rev-parse", f"{base}^{{tree}}"))

    # Keep the trusted checkout's index untouched, even when validating a failed generation.
    with TemporaryDirectory() as directory:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(directory) / "index")}
        git("read-tree", base, env=env)
        git("--literal-pathspecs", "add", "--all", "--pathspec-from-file=-", "--pathspec-file-nul",
            input=b"\0".join(paths) + b"\0", env=env)
        return sha(git("write-tree", env=env))


def supplement_versions():
    versions = {}
    for name in SUPPLEMENTS:
        doc = json.loads(Path(f"data/published/{name}/current.json").read_bytes())
        check_manifest(name, doc)
        versions[name] = doc["version"]
    return versions


def publication_version(summary):
    if not summary.get("supplements"):
        return summary["version"]
    return digest({"regional-insights": summary["version"], **summary["supplements"]})


def verify_supplements(base, tree, updates, expected):
    if set(expected) != set(SUPPLEMENTS):
        raise UpdateError("Missing edition of a monthly supplement")
    for name, changes in updates.items():
        prefix = f"data/published/{name}/"
        current = json.loads(git("show", f"{tree}:{prefix}current.json"))
        check_manifest(name, current)
        if current["version"] != expected[name] or current.get("schemaVersion") != 1:
            raise UpdateError("Unexpected monthly supplement edition")
        if not changes:
            continue
        if "current.json" not in changes or changes["current.json"] is None:
            raise UpdateError("A supplement must include its current catalog")
        old = json.loads(git("show", f"{base}:{prefix}current.json"))["sha256"]
        hashes = current["sha256"]
        changed_codes = {k for k in old.keys() | hashes.keys() if old.get(k) != hashes.get(k)}
        if set(changes) != {"current.json", *changed_codes}:
            raise UpdateError("Changed area list does not match the supplement inventory")
        # Read the changed blobs from the verified tree, not the caller's working files.
        codes = sorted(k for k in changed_codes if k in hashes)
        if any((changes[k] is None) != (k not in hashes) for k in changed_codes):
            raise UpdateError("The supplement removed a referenced area")
        if codes:
            objects = b"".join(changes[k] + b"\n" for k in codes)
            results = git("cat-file", "--batch", input=objects)
            offset = 0
            for code in codes:
                end = results.index(b"\n", offset)
                oid, kind, size = results[offset:end].split()
                offset = end + 1
                payload = results[offset:offset + int(size)]
                offset += int(size) + 1
                if (oid != changes[code] or kind != b"blob" or sha256(payload).hexdigest() != hashes[code]
                        or json.loads(payload)["areaCode"] != code):
                    raise UpdateError("A supplemental area does not match its catalog")


def verify_tree(base, tree, summary):
    if not SHA.fullmatch(tree) or git("cat-file", "-t", tree) != b"tree\n":
        raise UpdateError("Expected a verified insights tree SHA")
    raw = git("diff-tree", "--raw", "--no-commit-id", "--no-renames", "-r", "-z", base, tree)
    entries = iter(split_paths(raw))
    changed = removed = 0
    catalog_changed = False
    updates = {name: {} for name in SUPPLEMENTS}
    for info, path in zip(entries, entries, strict=True):
        old_mode, new_mode, _, oid, _ = info.removeprefix(b":").split()
        if {old_mode, new_mode} - {b"000000", b"100644"}:
            raise UpdateError(f"Unexpected file mode in the insights diff: {path!r}")
        if extra := SUPPLEMENT.fullmatch(path):
            if "supplements" not in summary:
                raise UpdateError("Unverified supplement in the insights tree")
            name, _, code = extra.groups()
            updates[name.decode()][code.decode() if code else "current.json"] = (
                None if new_mode == b"000000" else oid)
        elif path == CATALOG and new_mode == b"100644":
            catalog_changed = True
        elif AREA.fullmatch(path):
            if new_mode == b"000000":
                removed += 1
            else:
                changed += 1
        else:
            raise UpdateError(f"Unexpected file in the insights tree: {path!r}")
    if (changed, removed) != (summary["changed"], summary["removed"]):
        raise UpdateError("The summary does not match the changed and removed area files")
    if "supplements" in summary:
        verify_supplements(base, tree, updates, summary["supplements"])
    if (changed or removed) and not catalog_changed:
        raise UpdateError("An insights update must include its current catalog")
    catalog = json.loads(git("show", f"{tree}:{CATALOG.decode()}"))
    if not isinstance(catalog, dict) or catalog.get("version") != summary["version"]:
        raise UpdateError("The update summary does not match the current catalog version")
    return bool(raw)


def details(summary, base):
    coverage = "、".join(f"{label} {summary['coverage'].get(key, 0):,} 地域" for key, label in PURPOSE_LABELS.items())
    payload_bytes = summary["payloadBytes"]
    catalog_bytes = summary["catalogBytes"]
    plan_areas = summary["evidenceCounts"].get("plan_revisions", 0)
    plan_districts = summary["planRevisionDistricts"]
    citations = basis.markdown(summary["citationCoverage"]) + "\n\n" if "citationCoverage" in summary else ""
    supplements = ("同じ採用版から子育て・学校の地域別データと複数資料を用いた解説も再生成しました。"
                   "件数と容量は既存の地域解説分です。\n\n" if summary.get("supplements") else "")
    return (supplements + f"点検 {summary['total']} 地域、更新 {summary['changed']} 地域、"
            f"削除 {summary['removed']} 地域、撤回 {summary['withdrawn']} 地域、"
            f"保留 {summary['withheld']} 地域。\n\n"
            f"解説を掲載した地域は、{coverage}。\n\n"
            f"{citations}"
            f"配信用JSONは合計 {payload_bytes + catalog_bytes:,} バイト"
            f"（地域 {payload_bytes:,} バイト、目録 {catalog_bytes:,} バイト）。\n\n"
            f"国の市街地再開発事業の調査表で、{plan_areas:,} 地域の {plan_districts:,} 地区に記載変更がありました。\n\n"
            "月次処理のAI利用料は0円です。\n\n"
            f"採用済みデータのコミット `{base}`、成果物の版 `{summary['version']}`。")


class InsightsReview(Review):
    def __init__(self, version):
        if not VERSION.fullmatch(version):
            raise UpdateError("Invalid regional insights version")
        super().__init__("regional-insights", version)
        # An unrelated main update does not create a second review for the same edition.
        self.branch = f"insights/regional-{version}"
        self.ref = f"refs/heads/{self.branch}"

    def trailer(self, base, tree):
        return f"Regional-Insights: {self.revision} {base} {tree}"

    def matches_unsubmitted(self, tip, base, tree, summary):
        commit = self.api(f"git/commits/{tip}")
        parents = [parent["sha"] for parent in commit["parents"]]
        old_tree = commit["tree"]["sha"]
        if len(parents) != 1 or not SHA.fullmatch(parents[0]) or not SHA.fullmatch(old_tree):
            return False
        old_base = parents[0]
        if commit["message"].rstrip().splitlines()[-1:] != [self.trailer(old_base, old_tree)]:
            return False
        if old_base == base:
            return old_tree == tree

        # The checkout may be shallow. Prove ancestry at the two fixed GitHub
        # SHAs, then inspect only Git objects from the existing review branch.
        comparison = self.api(f"compare/{old_base}...{base}", "per_page=1")
        if comparison.get("status") != "ahead" or comparison["merge_base_commit"]["sha"] != old_base:
            return False
        self.remote_git("fetch", "--no-tags", "--no-write-fetch-head", "--depth=2", "--filter=blob:none",
                        self.repository, tip)

        def publication_id(revision):
            return git("ls-tree", "-d", "--object-only", revision, "--", PUBLICATION,
                       *(f"data/published/{name}" for name in SUPPLEMENTS))

        # Require the same original publication and the same generated bytes.
        # The full old diff must independently pass the current path policy.
        return (publication_id(old_base) == publication_id(base)
                and publication_id(old_tree) == publication_id(tree)
                and verify_tree(old_base, old_tree, summary))

    def submit(self, base, tree, summary):
        self.verify_base(base)
        pr = self.open_pr()
        tip = self.branch_tip()
        if pr:
            if pr["head"]["sha"] != tip:
                raise UpdateError("The insights review branch changed during discovery")
            report(f"既存のレビューを確認してください。{pr['html_url']}")
            return
        if closed := self.latest_closed_review():
            report(f"同じ版のレビューは終了済みです。{closed['html_url']}")
            return

        if tip:
            if not self.matches_unsubmitted(tip, base, tree, summary):
                raise UpdateError(f"The insights review branch contains other changes or cannot be verified: {self.branch}. "
                                  "Check its commits and review history before recovering it manually.")
        else:
            tip = review_commit(base, tree, f"{TITLE}\n\n{self.trailer(base, tree)}\n")
            self.verify_base(base)
            # The empty lease permits branch creation only. Existing commits are never replaced.
            self.remote_git("push", f"--force-with-lease={self.ref}:", self.repository, f"{tip}:{self.ref}")

        if self.branch_tip() != tip:
            raise UpdateError("The insights review branch changed before PR creation")
        self.verify_base(base)
        body = (f"{details(summary, base)}\n\n"
                "**Verify public data** と **Files changed** で更新内容と根拠を確認してからマージしてください。")
        try:
            pr = self.api("pulls", f"head={self.branch}", f"base={self.base}",
                          f"title={TITLE}", f"body={body}", method="POST")
        except UpdateError:
            # The server may have created the PR even if the response was lost.
            pr = self.open_pr()
            if not pr or pr["head"]["sha"] != tip:
                raise
        if pr["head"]["sha"] != tip:
            raise UpdateError("The insights review branch changed during PR creation")
        report(f"地域分析の更新をレビューに提出しました。{pr['html_url']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "publish"))
    parser.add_argument("--base", required=True)
    parser.add_argument("--summary", required=True, type=Path)
    parser.add_argument("--expected-tree")
    args = parser.parse_args()
    try:
        validate_base(args.base)
        summary = read_summary(args.summary)
        summary["supplements"] = supplement_versions()
        if args.command == "prepare":
            tree = prepare_tree(args.base)
            changed = verify_tree(args.base, tree, summary)
            if args.expected_tree is not None and (not changed or tree != args.expected_tree):
                raise UpdateError("The publisher did not reproduce the verified insights tree")
            report(details(summary, args.base))
            if changed:
                with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
                    print(f"tree={tree}", file=output)
            else:
                report("配信用データに変更はありません。")
        else:
            if not args.expected_tree or not verify_tree(args.base, args.expected_tree, summary):
                raise UpdateError("There is no verified insights diff to publish")
            InsightsReview(publication_version(summary)).submit(args.base, args.expected_tree, summary)
    except (KeyError, OSError, UpdateError, ValueError) as error:
        parser.exit(1, f"Regional insights review failed: {error}\n")


if __name__ == "__main__":
    main()
