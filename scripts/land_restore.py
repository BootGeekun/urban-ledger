"""Restore adopted L01/L02 files after checking size and SHA-256. No implicit API credentials."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

import land_archive as archive
import land_sources as replay
from land_sources import check
from release_assets import GitHub, Release


# These are independent reference specimens used by the two L02 DBF tests.
# When the publisher replaces an edition, both the adopted file and the old
# reference must be available. They may coexist because L02 paths include a digest.
AUDITED_L02 = {
    2018: ("78784da86ebdf068f7f63b15c34fd976d15cdf0f7d7124a8cfcd3c49e3c2a3d9", 17519541),
    2026: ("224c3251e287a5b806702659bc3ae649d2e670ac305306d7367302c140390e6b", 17647275),
}


def audited(year, sha, size):
    key = f"L02-{year % 100:02d}"
    return replay.entry("L02", {
        "year": year, "archiveBytes": size, "archiveSha256": sha, "asOf": f"{year}-07-01",
        "file": f"{key}_GML-{sha[:12]}.zip",
        "archiveSource": f"https://nlftp.mlit.go.jp/ksj/gml/data/L02/{key}/{key}_GML.zip",
    }, replay.L02)


def selected(items, checks, *, include_tests=False):
    """Use the existing verifier's choices. A full rebuild selects both entire series."""
    checks = set(checks)
    latest = {series: max(i["date"] for i in items if i["series"] == series) for series in archive.TITLES}

    def needed(item):
        recent = item["date"] == latest[item["series"]]
        if item["series"] == "L01":
            # Existing retained-source tests also open the 2026 specimen by reference year.
            fixture = include_tests and item["date"] == "2026-01-01"
            return "land-prices" in checks or fixture or (recent and (include_tests or "land-station" in checks))
        return (include_tests or "prefecture-land-price-survey-history" in checks
                or (recent and "prefecture-land-price-survey" in checks))

    result = [i for i in items if needed(i)]
    if include_tests:
        paths = {i["path"]: archive.key(i) for i in result}
        for year, (sha, size) in AUDITED_L02.items():
            ref = audited(year, sha, size)
            if ref["path"] not in paths:
                result.append(ref)
            else:
                check(paths[ref["path"]] == archive.key(ref), "ambiguous test specimen path")
    return result


def preparation(items, source, plan):
    """Only a changed collection needs these inputs. An appraisal reads a single year."""
    if source == "appraisal-roads":
        year = plan["candidate"]["year"]
        check(type(year) is int, "invalid appraisal year")
        chosen = [r for r in items if r["series"] == "L01" and r["date"] == f"{year}-01-01"]
    else:
        chosen = [r for r in items if r["series"] == replay.SERIES[source]]
    check(chosen, "missing adopted land input")
    return chosen


def verify_checkout(root, records, base=None):
    """Validate even receipts outside the chosen test or rebuild scope."""
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root)

    tracked = git("ls-files", "-z", "--", str(replay.L01), str(replay.L02)).split(b"\0")
    check(not any(p.lower().endswith(b".zip") for p in tracked), "land ZIPs belong in Releases")
    if base:
        before = git("rev-parse", "--verify", "--end-of-options", base + "^{commit}").strip().decode("ascii")
        for series in archive.TITLES:
            previous = json.loads(git("show", f"{before}:{archive.ARCHIVE}/{series}.json"))["records"]
            current = [r for r in records.values() if r["series"] == series]
            # The initial switch only adds the IDs of the independently verified draft.
            check(len(previous) <= len(current) and all(
                old == row or (old["assetId"] is None and old | {"assetId": row["assetId"]} == row)
                for old, row in zip(previous, current)), "retained source history changed")


def resolve(root, items, records, *, via_release=False, cache=None, from_git=None, offline=False):
    check(not via_release or not (offline or from_git or cache), "conflicting restore modes")
    check(cache is None or (cache.is_dir() and not cache.is_symlink()), "invalid cache directory")
    result = []
    for item in items:
        pin = archive.adopted(records, item)
        data = archive.blob(item)
        local = root / item["path"]
        if from_git:
            location = "git"
        elif not via_release and "revision" not in item and (local.exists() or local.is_symlink()):
            # An explicit storage revision uses its pinned bytes. The working
            # path of an older L01 edition may hold a different, adopted ZIP.
            replay.safe_file(root, Path(item["path"]))
            location = "local"
        elif cache and ((cache / data.name).exists() or (cache / data.name).is_symlink()):
            replay.safe_file(cache, Path(data.name))
            location = "cache"
        else:
            check(not offline, f"offline ZIP unavailable: {item['path']}")
            location = "release"
        result.append(dict(item=item, storage=location, assetId=pin["assetId"]))
    return result


def restore(root, dest, requests, *, transport=None, cache=None, from_git=None):
    """Verify a complete selection in a private directory before exposing the result."""
    check(not dest.exists() and not dest.is_symlink(), "restore requires a fresh destination")
    parent = dest.parent.resolve(strict=True)
    remote = None
    if from_git:
        check(re.fullmatch("[0-9a-f]{40}", from_git), "supply the full Git commit ID")
    with TemporaryDirectory(dir=parent) as tmp:
        batch = Path(tmp)
        for req in requests:
            item = req["item"]
            target = batch / item["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            data = archive.blob(item)
            with target.open("xb") as output:
                if req["storage"] == "release":
                    if remote is None:
                        remote = Release(archive.LAND, transport or GitHub())
                    try:
                        remote.download(data, req["assetId"], output)
                    except (ValueError, OSError) as error:
                        raise ValueError(f"Release asset {req['assetId']} ({item['path']}): {error}") from error
                elif req["storage"] == "git":
                    subprocess.run(["git", "cat-file", "blob", f"{from_git}:{item['path']}"],
                                   cwd=root, stdout=output, check=True, env={
                                       **os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "",
                                       "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0"})
                else:
                    base, path = (cache, data.name) if req["storage"] == "cache" else (root, item["path"])
                    with replay.safe_file(base, Path(path)).open("rb") as source:
                        try:
                            data.copy(source, output)
                        except ValueError as error:
                            raise ValueError(f"{req['storage']} {path}: {error}") from error
            check(target.stat().st_size == data.size and replay.digest(target) == data.sha256,
                  f"restored file mismatch: {item['path']}")
        if remote:
            remote.confirm((archive.blob(r["item"]), r["assetId"]) for r in requests if r["storage"] == "release")
        check(not dest.exists() and not dest.is_symlink(), "destination appeared during restore")
        batch.rename(dest)


def install(root, requests, **kwargs):
    """Existing files are verified and never overwritten. New files use exclusive links."""
    pending = []
    for request in requests:
        item = request["item"]
        relative = Path(item["path"])
        target = root / relative
        check(target.resolve() == root.resolve() / relative and not target.is_symlink(), "unsafe destination")
        if target.exists():
            local = replay.safe_file(root, relative)
            check(local.stat().st_size == item["bytes"] and replay.digest(local) == item["sha256"],
                  f"a different ZIP is already present: {relative}. 作業ツリーの外に退避して "
                  f"--series {item['series']} --year {item['date'][:4]} --install を再実行してください")
        else:
            pending.append(relative)
    # Matching local files have already passed the same checks. A forced remote
    # verification or Git rollback must still read the designated backing store.
    missing = [req for req in requests if req["storage"] != "local"]
    if not missing:
        return
    with TemporaryDirectory(dir=root) as tmp:
        batch = Path(tmp) / "verified"
        restore(root, batch, missing, **kwargs)
        for path in pending:
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.hardlink_to(batch / path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--all", action="store_true")
    mode.add_argument("--series", choices=sorted(archive.TITLES))
    mode.add_argument("--prepare", choices=(*replay.SERIES, "appraisal-roads"))
    parser.add_argument("--plan", type=Path, help="verified collection plan for --prepare")
    mode.add_argument("--base", help="PR base for the existing verifier and immutable receipt check")
    mode.add_argument("--tests", action="store_true", help="only the unit suite fixtures")
    parser.add_argument("--year", type=int, help="one reference year in --series")
    parser.add_argument("--revision", type=int, help="one storage revision of --year, for --output")
    parser.add_argument("--include-tests", action="store_true", help="include the unit suite fixtures")
    parser.add_argument("--check-index", action="store_true", help="reject tracked ZIPs")
    parser.add_argument("--offline", action="store_true", help="refuse to contact GitHub on cache miss")
    parser.add_argument("--github-token", action="store_true", help="use GH_TOKEN for GitHub API reads")
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--via-release", action="store_true", help="require a live Release even if local ZIPs exist")
    sources.add_argument("--cache", type=Path, help="optional directory of SHA-256.zip files")
    sources.add_argument("--from-git", help="offline rollback using a full pre-migration commit ID")
    dest = parser.add_mutually_exclusive_group()
    dest.add_argument("--output", type=Path, help="new directory; omit to print an offline plan")
    dest.add_argument("--install", action="store_true", help="restore ignored files in place")
    args = parser.parse_args()
    if bool(args.prepare) != bool(args.plan):
        parser.error("--prepare and --plan must be supplied together")
    if args.year is not None and not args.series or args.revision is not None and (not args.year or args.install):
        parser.error("--year requires --series; --revision requires --year and cannot be installed")
    if args.include_tests and not (args.all or args.base):
        parser.error("--include-tests requires --base or --all")
    try:
        root = replay.ROOT
        records = archive.index(root)
        items = replay.manifests(root)
        for item in items:
            archive.adopted(records, item)
        if args.check_index:
            verify_checkout(root, records, args.base)
        if args.base or args.all:
            import verify_public_data as verifier
            plan = verifier.verification_plan(root, args.base, "HEAD")
            checks = verifier.include_reading_guard(plan.checks)
            items = selected(items, checks, include_tests=args.include_tests)
        elif args.prepare:
            items = preparation(items, args.prepare, json.loads(args.plan.read_bytes(), object_pairs_hook=replay.unique))
        elif args.tests:
            items = selected(items, (), include_tests=True)
        else:
            if args.revision is not None:
                items = [r for r in records.values() if r["revision"] == args.revision]
            items = [i for i in items if i["series"] == args.series
                     and (args.year is None or int(i["date"][:4]) == args.year)]
            check(items, "requested edition not in manifest")
        options = dict(cache=args.cache, from_git=args.from_git)
        files = resolve(root, items, records, via_release=args.via_release, offline=args.offline, **options)
        client = GitHub(token=os.environ["GH_TOKEN"]) if args.github_token else None
        if args.output:
            restore(root, args.output, files, transport=client, **options)
        elif args.install:
            install(root, files, transport=client, **options)
        else:
            print(json.dumps(files, ensure_ascii=False, indent=2))
        total = sum(f["item"]["bytes"] for f in files if f["storage"] == "release")
        print(f"{'Verified' if args.output or args.install else 'Plan'} · {len(files)} ZIP(s) · {total} Release bytes",
              file=sys.stderr)
    except (KeyError, TypeError, ValueError, OSError, IndexError, AttributeError, subprocess.CalledProcessError) as error:
        parser.exit(2, f"原本の復元・照合に失敗しました ({type(error).__name__}) {error}\n")


if __name__ == "__main__":
    main()
