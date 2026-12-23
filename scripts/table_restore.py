"""Plan or restore the reviewed statistical inputs. Never overwrites an existing file."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

import table_archive as archive
from land_sources import ROOT, check, safe_file, unique
from release_assets import GitHub
from release_download import fetch
from table_sources import PRICE, ROADS, STATIONS, TABLES, adapter, adopted, table_path


REGISTRY = {"resident-registry", "resident-ages"}
# The retained historical regression specimen has no current manifest entry.
PRICE_FIXTURE = "c9e579bcb91ad4ff328f3212923defc0741ee4b820281e11e23b5e99e3e8d7c1"


def sources_for(checks):
    checks = set(checks)
    sources = checks.intersection(TABLES)
    if "land-station" in checks:
        sources.add(STATIONS)
    if "construction-period-rent" in checks:
        sources.add("rent")
    if "urban-district-plans-comparison" in checks:
        sources.add("urban-district-plans")
    if checks.intersection({"urban-district-plans", "urban-district-plans-comparison",
                            "urban-redevelopment", "prefecture-land-price-survey"}):
        sources.add("resident-registry")
    return sources


def preparation(source, plan):
    """A new L01 map needs the active passenger input. Older corrections and observations do not."""
    if source == "land-prices":
        if plan is None or any(row["year"] == plan["latest_year"] for row in plan["candidates"]):
            return {STATIONS}
        return set()
    if source == STATIONS and plan is not None and not any(row["action"] == "download"
                                                           for row in plan["candidates"]):
        return set()
    return sources_for([source])


def required_periods(root, docs, requested, *, prepare=False, verify=False):
    """Geographic lookups need the registry from each survey year, including pinned corrections."""
    requested = set(requested)
    periods = {}
    urban = requested & {"urban-district-plans", "urban-redevelopment"}
    if "urban-district-plans-comparison" in requested:
        urban.add("urban-district-plans")
    elif verify and "urban-district-plans" in urban:
        # The current-only check reads one edition. --source also supports the historical comparison.
        from publish_urban_district_plans import AS_OF
        periods["urban-district-plans"] = {AS_OF[:4]}
    if "resident-registry" in requested:
        return periods
    years = set()
    for source in urban:
        years.update(periods.get(source) or {r["period"] for r in docs[source]["records"]})
    if "prefecture-land-price-survey" in requested:
        current = archive.read(root, Path("data/raw/prefecture-land-price-survey/manifest.json"))["year"]
        years.add(str(current))
        if prepare:
            # The collector can advance by at most one year per adoption.
            years.add(str(current + 1))
    if years:
        periods["resident-registry"] = years
    return periods


def fixture(source, row):
    # Some tests hardlink the whole resident-ages series before reading just the latest file.
    if source == STATIONS:
        return "/revisions/" not in row["path"] and not archive_only(row)
    if source == "census-rental-tenure":
        return row["part"] == "27"
    return source not in {"census-small-areas", "family-schools", "economic-census"}


def previous_path(source, row):
    return (Path("data/raw") / source / "revisions" / row["period"] /
            row["sourceSha256"] / Path(row["path"]).name).as_posix()


def archive_only(row):
    return row["path"].startswith("archive-only/")


def placements(source, doc, items, *, root=ROOT):
    """A saved file outside the adoption history must never become a build input."""
    if module := adapter(source):
        yield from module.placements(root, doc, items)
        return
    paths = set()
    for index, receipt in enumerate(doc["records"], 1):
        row = receipt
        current = items.get(row["path"])
        if not current or current["sourceSha256"] != row["sourceSha256"]:
            # Verify unadopted receipts in the staging directory. Only --output retains them.
            dest = Path("archive-only") / source / str(index) / Path(row["path"]).name
            if source in REGISTRY:
                previous = Path(previous_path(source, row))
                record = previous.with_name("manifest.json")
                if (root / record).is_file():
                    prior = archive.read(root, record)
                    check(prior["sha256"] == row["sourceSha256"] and prior["file"] == previous.name
                          and prior["reference_date"][:4] == row["period"]
                          and prior["size_bytes"] == row["sourceBytes"], "wrong registry revision")
                    dest = previous
            elif source == PRICE and row["sourceSha256"] == PRICE_FIXTURE:
                check(row["path"] == f"data/raw/{PRICE}/residential-2026-04-{PRICE_FIXTURE[:12]}.xlsx",
                      "unexpected price index fixture")
                dest = Path(row["path"])
            elif source == "census-small-areas" and row["revision"] == 1:
                # The census importer always compares a new correction with the original CSV.
                year, area = archive.slot(row)
                if row["path"] == f"data/raw/{source}/{year}/{year}-{area}.csv":
                    dest = Path(row["path"])
            row = row | {"path": dest.as_posix()}
        check(row["path"] not in paths, "conflicting restore paths")
        paths.add(row["path"])
        yield row


def selection(root, docs, sources, include_tests=False, *, audit=True, live=(), periods=None, prepare=False):
    for source, doc in docs.items():
        if source in sources or include_tests:
            items = adopted(source, archive.local_reader(root))
            for row in placements(source, doc, items, root=root):
                fresh = (source, row["assetId"]) in live
                if not include_tests and not fresh:
                    if periods and source in periods and row["period"] not in periods[source]:
                        continue
                    # Match restored paths because Osaka rebuilds previous cycles
                    # and can need several copies of one PDF under different names.
                    if prepare and not audit and source in (PRICE, ROADS, STATIONS) and row["path"] not in items:
                        continue
                if archive_only(row) and not (audit or fresh):
                    continue
                if source in sources or fixture(source, row):
                    yield source, row


def verify_checkout(root, docs, base=None):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root)

    tracked = git("ls-files", "-z", "--", "data/raw").split(b"\0")
    check(not any(table_path(os.fsdecode(name)) for name in tracked), "tracked table input")
    if not base:
        return set()
    before = git("rev-parse", "--verify", "--end-of-options", base + "^{commit}").strip().decode("ascii")

    def canonical(value):
        return json.dumps(value, allow_nan=False, sort_keys=True)

    live = set()
    previous_groups = json.loads(git("show", f"{before}:data/archive/groups.json"), object_pairs_hook=unique)
    groups = archive.read(root, Path("data/archive/groups.json"))
    for source, doc in docs.items():
        tag = doc["tag"]
        for field in ("releaseId", "title"):
            check(previous_groups[tag][field] == groups[tag][field], "table storage target changed")
        old = json.loads(git("show", f"{before}:{archive.ledger(source)}"), object_pairs_hook=unique)
        records = old.pop("records")
        check(canonical(doc) == canonical(old | {"records": doc["records"]}) and len(records) <= len(doc["records"]),
              "table receipt history changed")
        # At the one-time cutover, the only new field value is the GitHub asset ID.
        for prior, row in zip(records, doc["records"]):
            if prior["assetId"] is None:
                live.add((source, row["assetId"]))
                prior = prior | {"assetId": row["assetId"]}
            check(canonical(prior) == canonical(row), "retained table receipt changed")
        live.update((source, row["assetId"]) for row in doc["records"][len(records):])
    return live


def resolve(root, items, *, via_release=False, from_git=None, offline=False, cache=None, live=()):
    check(not via_release or not (from_git or offline or cache), "conflicting restore modes")
    if cache:
        check(not cache.is_symlink() and (not cache.exists() or cache.is_dir()), "invalid cache")
    if from_git:
        check(re.fullmatch("[0-9a-f]{40}", from_git), "supply the full Git commit ID")
    files = []
    for source, row in items:
        path = Path(row["path"])
        local = root / path
        key = Path(archive.blob(row).name)
        if (source, row["assetId"]) in live:
            check(not (from_git or offline), "new receipts require live verification")
            location = "release"
        elif from_git:
            location = "git"
        elif not via_release and not archive_only(row) and (local.exists() or local.is_symlink()):
            safe_file(root, path)
            location = "local"
        elif cache and ((cache / key).exists() or (cache / key).is_symlink()):
            safe_file(cache, key)
            location = "cache"
        else:
            check(not offline, f"offline table unavailable: {path}")
            location = "release"
        files.append(dict(source=source, item=row, storage=location))
    return files


def restore(root, dest, files, mapping, *, client=None, from_git=None, cache=None):
    """Verify a complete selection, including compression and original-byte checks, before exposing it."""
    check(not dest.exists() and not dest.is_symlink(), "restore requires a fresh destination")
    with TemporaryDirectory(dir=dest.parent.resolve(strict=True)) as tmp:
        batch = Path(tmp)
        remote = []
        for req in files:
            row = req["item"]
            relative = Path(row["path"])
            path = batch / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            if req["storage"] == "release":
                remote.append((mapping[req["source"]], archive.blob(row), row))
                continue
            with path.open("xb") as output:
                if req["storage"] == "git":
                    check(from_git and re.fullmatch("[0-9a-f]{40}", from_git), "supply a full Git commit")
                    subprocess.run(["git", "cat-file", "blob", f"{from_git}:{relative}"], cwd=root,
                                   stdout=output, check=True, env={
                                       **os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "",
                                       "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0"})
                else:
                    base, key = ((cache, Path(archive.blob(row).name)) if req["storage"] == "cache"
                                 else (root, relative))
                    with safe_file(base, key).open("rb") as src:
                        archive.blob(row).copy(src, output)
            archive.verify_file(path, row)
        fetch(batch, remote, client=client)
        for _, _, row in remote:
            archive.verify_file(batch / row["path"], row)
        check(not dest.exists() and not dest.is_symlink(), "restore destination appeared")
        batch.rename(dest)


def safe_target(root, path):
    target = root / path
    check(target.resolve() == root.resolve() / path and not target.is_symlink(), "unsafe destination")
    return target


def install(root, files, mapping, **kwargs):
    pending = []
    for req in files:
        row = req["item"]
        path = Path(row["path"])
        if archive_only(row):
            continue
        if safe_target(root, path).exists():
            archive.verify_file(safe_file(root, path), row)
        else:
            pending.append(path)
    missing = [r for r in files if r["storage"] != "local"]
    if not missing:
        return
    with TemporaryDirectory(dir=root) as tmp:
        batch = Path(tmp) / "verified"
        restore(root, batch, missing, mapping, **kwargs)
        for path in pending:
            dest = safe_target(root, path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.hardlink_to(batch / path)


def seed_cache(root, cache, files):
    """Only trusted full runs export checked fixture bytes. Never cache by mutable relative path."""
    cache.mkdir(mode=0o700)
    for req in files:
        row = req["item"]
        if not archive_only(row) and fixture(req["source"], row):
            path = safe_file(root, Path(row["path"]))
            archive.verify_file(path, row)
            target = cache / archive.blob(row).name
            if not target.exists():
                with path.open("rb") as src, target.open("xb") as out:
                    archive.blob(row).copy(src, out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--all", action="store_true")
    mode.add_argument("--source", action="append", choices=sorted(TABLES))
    mode.add_argument("--group", help="one reviewed Release tag")
    mode.add_argument("--asset-id", type=int, help="one recorded attachment for inspection in a fresh --output folder")
    mode.add_argument("--prepare", help="restore inputs required by a changed collection")
    mode.add_argument("--checks", nargs="+", help="explicit verifier scope")
    mode.add_argument("--tests", action="store_true")
    mode.add_argument("--base", help="infer verifier scope from PR base")
    parser.add_argument("--plan", type=Path, help="validated discovery plan for --prepare")
    parser.add_argument("--include-tests", action="store_true")
    parser.add_argument("--check-index", action="store_true", help="reject tracked originals and changed receipts")
    parser.add_argument("--offline", action="store_true", help="refuse network access")
    parser.add_argument("--github-token", action="store_true", help="use GH_TOKEN for metadata reads only")
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--via-release", action="store_true", help="ignore local copies")
    inputs.add_argument("--cache", type=Path, help="read a verified cache of digest-named files")
    parser.add_argument("--seed-cache", type=Path, help="export test inputs after --all --install --via-release")
    inputs.add_argument("--from-git", help="pre-cutover Git commit, offline")
    dest = parser.add_mutually_exclusive_group()
    dest.add_argument("--output", type=Path, help="new directory; omit to print an offline plan")
    dest.add_argument("--install", action="store_true", help="restore ignored files in place")
    args = parser.parse_args()
    if args.asset_id is not None and (args.install or args.include_tests):
        parser.error("--asset-id is for inspection only; use --output without --include-tests")
    if args.seed_cache and not (args.all and args.install and args.via_release):
        parser.error("--seed-cache requires --all --via-release --install")
    try:
        if args.plan and not args.prepare:
            parser.error("--plan requires --prepare")
        if args.prepare:
            plan = json.loads(args.plan.read_bytes(), object_pairs_hook=unique) if args.plan else None
            prepared = preparation(args.prepare, plan)
            if not prepared:
                return
        mapping, docs = archive.inventory(ROOT)
        live = verify_checkout(ROOT, docs, args.base) if args.check_index else set()
        requested = ()
        if args.base:
            import verify_public_data as verifier
            plan = verifier.verification_plan(ROOT, args.base, "HEAD")
            requested = verifier.include_reading_guard(plan.checks)
            sources = sources_for(requested)
        elif args.all or args.asset_id is not None:
            sources = set(TABLES)
        elif args.group:
            sources = {s for s, t in mapping.items() if t.tag == args.group}
            check(sources, "unknown table group")
        else:
            requested = args.source or args.checks or [args.prepare]
            sources = prepared if args.prepare else sources_for(requested)
        sources.update(source for source, _ in live)
        items = selection(ROOT, docs, sources, args.include_tests or args.tests, prepare=bool(args.prepare),
                          audit=bool(args.via_release or args.output or args.all or args.asset_id is not None), live=live,
                          periods=required_periods(ROOT, docs, requested, prepare=bool(args.prepare),
                                                   verify=bool(args.checks or args.base)))
        if args.asset_id is not None:
            # An ID identifies the bytes, even if several logical tables share them.
            item = next((pair for pair in items if pair[1]["assetId"] == args.asset_id), None)
            check(item is not None, "unknown table attachment")
            items = [item]
        storage = dict(from_git=args.from_git, cache=args.cache)
        files = resolve(ROOT, items, offline=args.offline, via_release=args.via_release, live=live, **storage)
        client = GitHub(token=os.environ["GH_TOKEN"]) if args.github_token else None
        if args.output:
            restore(ROOT, args.output, files, mapping, client=client, **storage)
        elif args.install:
            install(ROOT, files, mapping, client=client, **storage)
            if args.seed_cache:
                seed_cache(ROOT, args.seed_cache, files)
        else:
            print(json.dumps(files, ensure_ascii=False, indent=2))
        distinct = {r["item"]["assetId"]: r["item"]["bytes"] for r in files if r["storage"] == "release"}
        count, total = len(distinct), sum(distinct.values())
        print(f"{'Verified' if args.output or args.install else 'Plan'} · {len(files)} tables · "
              f"{count} downloads · {total} Release bytes", file=sys.stderr)
    except (KeyError, TypeError, ValueError, OSError, IndexError, AttributeError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"統計表の復元・照合に失敗しました ({type(exc).__name__}) {exc}\n")


if __name__ == "__main__":
    main()
