#!/usr/bin/env python3
"""Check MLIT municipal land transaction workbooks and prepare a review patch."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from shutil import copytree
from subprocess import CalledProcessError
from urllib.error import HTTPError
from urllib.parse import urljoin

from check_urban_redevelopment_sources import Listing, section
from market_download import fetch_document, fetch_listing
from prepare_housing_starts_update import REPO, make_patch, read_json
from publish_land_transaction_counts import (
    FIRST_YEAR, PUBLISHED as RELEASE_DIRECTORY, RAW as ARCHIVE_DIRECTORY, SOURCE, WORKBOOK_LIMIT, WORKBOOK_URL,
    build_release, check_edition, publish, read_manifest, source_edition,
)
from publish_retail_rent import json_bytes
from source_update_errors import (
    LocalUpdateError, ManualReview, RetrySource, TRANSPORT_ERRORS, fail, source_transport, validate_source,
)


RAW = ARCHIVE_DIRECTORY.relative_to(REPO)
PUBLISHED = RELEASE_DIRECTORY.relative_to(REPO)
MANIFEST = RAW / "manifest.json"
CURRENT = PUBLISHED / "current.json"
HISTORICAL_CHECK_DAYS = 28
JAPAN = timezone(timedelta(hours=9))
HEADERS = ["全国", "市町村一括", "北海道・東北", "関東", "東海・北陸", "近畿", "中国・四国", "九州・沖縄"]
YEAR_LABEL = re.compile(r"(平成|令和)(元|[1-9][0-9]*)\(([0-9]{4})\)年")


def current_listing(body):
    cells = section(Listing(body).lines, "1.土地取引件数", re.compile(r"※"))
    width = len(HEADERS) + 1
    rows = cells[len(HEADERS):]
    if [text for text, _ in cells[:len(HEADERS)]] != HEADERS or not rows or len(rows) % width:
        raise ValueError("Unexpected official land transaction counts table")

    listing = {}
    for index in range(0, len(rows), width):
        (label, year_links), *downloads = rows[index:index + width]
        match = YEAR_LABEL.fullmatch(label)
        if not match or year_links or any(text != "●" or len(links) != 1 for text, links in downloads):
            raise ValueError(f"Unexpected official land transaction counts row: {label!r}")
        era, era_year, calendar_year = match.groups()
        year = int(calendar_year)
        from_era = (1988 if era == "平成" else 2018) + (1 if era_year == "元" else int(era_year))
        if year != from_era or year != FIRST_YEAR + len(listing):
            raise ValueError(f"Missing, repeated, or out-of-order official workbook year: {label!r}")
        _, links = downloads[HEADERS.index("市町村一括")]
        link_label, href = links[0]
        url = urljoin(SOURCE, href)
        if link_label != "●" or not WORKBOOK_URL.fullmatch(url) or url in listing.values():
            raise ValueError(f"{year}: unrecognized or repeated municipal workbook link")
        listing[year] = url
    return listing


def fetch_workbook(url):
    if not WORKBOOK_URL.fullmatch(url):
        raise ValueError("Unrecognized official municipal workbook URL")
    return fetch_document(url, WORKBOOK_LIMIT)


@contextmanager
def official_source():
    try:
        with source_transport(), validate_source():
            yield
    except HTTPError as error:
        with error:
            raise ManualReview(f"The official source returned HTTP {error.code} for {error.url}") from error


def observe_listing(adopted, load_listing):
    with official_source():
        listing = current_listing(load_listing(SOURCE))
        if any(edition["year"] not in listing for edition in adopted["editions"]):
            raise ManualReview("An adopted year disappeared from the official land transaction counts listing")
    return listing


def observe_workbook(year, url, load_workbook):
    with official_source():
        archive = load_workbook(url)
        return source_edition(year, url, archive), archive


def selected_years(adopted, listing, today):
    # The most recent year can continue receiving numbers after a new year is listed.
    # Spread full verification of stable historical URLs across scheduled checks.
    newest = max(listing)
    return [year for year, url in listing.items() if (
        year >= newest - 1 or year not in adopted or adopted[year]["url"] != url
        or (year - FIRST_YEAR) % HISTORICAL_CHECK_DAYS == today.toordinal() % HISTORICAL_CHECK_DAYS
    )]


def revision(candidate):
    return sha256(json_bytes(candidate)).hexdigest()


def listing_entries(listing):
    return [{"year": year, "url": url} for year, url in listing.items()]


def check(adopted, *, fetch_listing=fetch_listing, fetch_workbook=fetch_workbook, today=None):
    today = today or datetime.now(JAPAN).date()
    listing = observe_listing(adopted, fetch_listing)
    if max(listing) > today.year:
        raise ManualReview("The official land transaction counts listing contains a future year")
    editions = {entry["year"]: entry for entry in adopted["editions"]}
    history = {(entry["year"], entry["sha256"]) for entry in adopted["history"]}
    changed = []

    def compare(year):
        entry, _ = observe_workbook(year, listing[year], fetch_workbook)
        if entry == editions.get(year):
            return
        if (year, entry["sha256"]) in history:
            raise ManualReview(f"{year}: the official workbook returned to an older retained edition")
        changed.append(entry)

    selected = selected_years(editions, listing, today)
    for year in selected:
        compare(year)
    if changed:
        # A new proposal replaces the entire open PR from main. Include all
        # outstanding corrections, even after the rotating check has moved on.
        for year in listing:
            if year not in selected:
                compare(year)
        changed.sort(key=lambda entry: entry["year"])
    candidate = {"listing": listing_entries(listing), "editions": changed}
    return {"changed": bool(changed), "revision": revision(candidate), "candidate": candidate}


def compare_releases(before_directory, after):
    before_current = read_json(before_directory / "current.json")
    after_current = json.loads(after["current.json"])
    if (after_current["from"] > before_current["from"] or after_current["through"] < before_current["through"]
            or before_current["areas"].keys() - after_current["areas"].keys()):
        raise ManualReview("Previously published land transaction counts months or areas disappeared")

    added = revised = 0
    for code, area in after_current["areas"].items():
        previous = before_current["areas"].get(code)
        if previous and previous["sha256"] == area["sha256"]:
            continue
        before_rows = {}
        if previous:
            before_rows = {row["month"]: row for row in read_json(before_directory / previous["path"])["rows"]}
        after_rows = {row["month"]: row for row in json.loads(after[area["path"]])["rows"]}
        if before_rows.keys() - after_rows.keys():
            raise ManualReview(f"Previously published land transaction counts months disappeared: {code}")
        added += len(after_rows.keys() - before_rows.keys())
        revised += sum(row != after_rows[month] for month, row in before_rows.items())
    return added, revised


def prepare(repo, stage, plan, *, fetch_listing=fetch_listing, fetch_workbook=fetch_workbook):
    adopted = read_manifest(repo / RAW)
    editions = {entry["year"]: entry for entry in adopted["editions"]}
    history = {(entry["year"], entry["sha256"]) for entry in adopted["history"]}
    candidate = plan["candidate"]
    incoming = candidate["editions"]
    for entry in incoming:
        check_edition(entry)
    incoming_years = [entry["year"] for entry in incoming]
    if (plan["changed"] is not True or revision(candidate) != plan["revision"] or not incoming
            or incoming_years != sorted(set(incoming_years))):
        raise LocalUpdateError("The plan does not identify changed municipal workbook editions")
    listing = observe_listing(adopted, fetch_listing)
    if listing_entries(listing) != candidate["listing"]:
        raise RetrySource("The official land transaction counts listing changed after the source check")
    required = {year for year, url in listing.items() if year not in editions or editions[year]["url"] != url}
    if not required.issubset(incoming_years):
        raise LocalUpdateError("The plan omits a changed municipal workbook link")

    publish(repo / RAW, repo / PUBLISHED, verify=True)
    archive_stage = stage / RAW
    copytree(repo / RAW, archive_stage)
    outputs = [MANIFEST]
    for expected in incoming:
        year = expected["year"]
        previous = editions.get(year)
        if (expected == previous or listing.get(year) != expected["url"]
                or (year, expected["sha256"]) in history):
            raise LocalUpdateError(f"{year}: the plan does not identify a new official workbook edition")
        entry, archive = observe_workbook(year, listing[year], fetch_workbook)
        if entry != expected:
            raise RetrySource(f"{year}: the official workbook changed after the source check")
        if previous and previous["sha256"] != entry["sha256"]:
            adopted["history"].append(previous)
        editions[year] = entry
        retained = archive_stage / entry["file"]
        if retained.exists():
            if retained.read_bytes() != archive:
                raise LocalUpdateError(f"{year}: different bytes already exist at an immutable workbook path")
        else:
            retained.parent.mkdir(parents=True, exist_ok=True)
            retained.write_bytes(archive)
            outputs.append(RAW / entry["file"])

    if listing != observe_listing(adopted, fetch_listing):
        raise RetrySource("The official land transaction counts listing changed during preparation")
    adopted["editions"] = [editions[year] for year in sorted(editions)]
    (stage / MANIFEST).write_bytes(json_bytes(adopted))
    with validate_source():
        release = build_release(archive_stage)
        added, revised = compare_releases(repo / PUBLISHED, release)
    for relative, content in release.items():
        path = PUBLISHED / relative
        if not (repo / path).exists() or (repo / path).read_bytes() != content:
            target = stage / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            outputs.append(path)
    through = json.loads(release["current.json"])["through"]
    print(f"公表対象 {through}、追加 {added} 市区町村月、訂正 {revised} 市区町村月。")
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--plan", type=Path)
    mode.add_argument("--offline", action="store_true", help="Verify retained workbooks and published JSON")
    parser.add_argument("--expected-revision")
    parser.add_argument("--patch", type=Path)
    args = parser.parse_args()
    try:
        if args.check or args.offline:
            if args.expected_revision is not None or (args.check and args.patch is not None):
                raise LocalUpdateError("Preparing a patch requires --plan")
            if args.patch is not None and (args.patch.resolve().is_relative_to(REPO) or args.patch.exists()):
                raise LocalUpdateError("Use a new patch path outside the checkout")
            if args.check:
                print(json_bytes(check(read_manifest(REPO / RAW))).decode().strip())
            else:
                publish(REPO / RAW, REPO / PUBLISHED, verify=True)
        else:
            plan = read_json(args.plan)
            if args.patch is None or args.expected_revision != plan["revision"]:
                raise LocalUpdateError("Provide the checked revision and a new patch path")
            make_patch(REPO, plan, args.patch, prepare_source=prepare)
    except (OSError, KeyError, TypeError, ValueError, CalledProcessError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


if __name__ == "__main__":
    main()
