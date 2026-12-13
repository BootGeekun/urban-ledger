#!/usr/bin/env python3
"""Check MLIT condominium transactions and prepare a review patch."""

import argparse
from hashlib import sha256
from pathlib import Path
import re
from subprocess import CalledProcessError
from urllib.parse import urljoin

from check_urban_redevelopment_sources import Listing, SourceReadError, section
from market_download import fetch_listing as fetch
from prepare_housing_starts_update import REPO, make_patch, read_json
from publish_condo_transactions import (
    ARCHIVE_KEYS, ARCHIVE_URL, DATASET, EDITION_KEYS, RELEASE_URL, SOURCE, WORKBOOK_ERRORS,
    archive_filename, build_release, json_bytes, read_manifest, validate_edition, verify_release, write_release,
)
from source_update_errors import (
    LocalUpdateError, ManualReview, RetrySource, TRANSPORT_ERRORS, fail, source_transport, validate_source,
)
from update_existing_home_sales_volume import fetch_archive, japanese_date, revision
from update_residential_condo_price_index import PERIOD


RAW = Path("data/raw") / DATASET
PUBLISHED = Path("data/published") / DATASET
MANIFEST = RAW / "manifest.json"
DOCUMENT = "不動産取引件数・面積"


def official_link(cell, label, pattern):
    text, links = cell
    url = urljoin(SOURCE, links[0][1]) if text == label and len(links) == 1 and links[0][0] == label else ""
    if not pattern.fullmatch(url):
        raise ValueError(f"Unexpected official transaction {label} link")
    return url


def current_listing(body):
    lines = Listing(body).lines
    latest = section(lines, "最新データ", re.compile(r"更新情報$"))
    if [label for label, _ in latest[:2]] != ["公表資料名", "公表資料"] or len(latest) % 2:
        raise ValueError("Unexpected official latest data table")
    archives = [link for (label, _), link in zip(latest[2::2], latest[3::2]) if label == DOCUMENT]
    if len(archives) != 1:
        raise ValueError("Expected one official transaction workbook link")
    archive_url = official_link(archives[0], "Excel", ARCHIVE_URL)

    releases = section(lines, "更新情報", re.compile(r"関連情報$"))
    if [label for label, _ in releases[:3]] != ["公表日", "対象期間", "公表資料"] or len(releases) % 3:
        raise ValueError("Unexpected official update table")
    editions = {}
    for day, period, document in zip(releases[3::3], releases[4::3], releases[5::3]):
        if period[0].startswith("(正誤表)"):
            continue  # Changes to the transaction series are established by the workbook digest.
        published = japanese_date(day[0], require_day=True)
        match = PERIOD.fullmatch(period[0])
        if match is None:
            raise ValueError(f"Unexpected official transaction period: {period[0]}")
        first, last = match.groups()
        month = japanese_date(first + "月")
        if last:
            if int(last) < month.month:
                raise ValueError(f"Invalid month range in the official update table: {period[0]}")
            month = month.replace(month=int(last))
        through = month.isoformat()[:7]
        if published < month or through in editions:
            raise ValueError(f"Ambiguous or invalid official update for {through}")
        pdf = official_link(document, "PDF", RELEASE_URL)
        editions[through] = {"through": through, "releasedOn": published.isoformat(), "releaseSource": pdf}
    if not editions:
        raise ValueError("No identifiable official update for the transaction workbook")
    return {**editions[max(editions)], "archiveSource": archive_url}


def observe(fetch_listing, fetch_workbook):
    with source_transport(), validate_source(SourceReadError):
        listing = current_listing(fetch_listing(SOURCE))
        archive = fetch_workbook(listing["archiveSource"])
        candidate = {**listing, "archiveSha256": sha256(archive).hexdigest()}
    return candidate, archive


def compare_series(before, after):
    prior = {(region["code"], row["month"]): row for region in before for row in region["rows"]}
    current = {(region["code"], row["month"]): row for region in after for row in region["rows"]}
    if prior.keys() - current.keys():
        raise ManualReview("Previously published transaction months or regions disappeared")
    return {"addedRows": len(current.keys() - prior.keys()),
            "revisedRows": sum(row != current[key] for key, row in prior.items())}


def build_candidate(adopted, release, candidate, archive):
    with validate_source(*WORKBOOK_ERRORS):
        validate_edition(candidate)
        if candidate["through"] < adopted["through"] or candidate["releasedOn"] < adopted["releasedOn"]:
            raise ManualReview("The official transaction listing went back to an older edition")
        digest = candidate["archiveSha256"]
        if any(digest == entry["archiveSha256"] for entry in adopted["history"]):
            raise ManualReview("The official transaction workbook went back to an older retained archive")
        history = list(adopted["history"])
        if digest != adopted["archiveSha256"]:
            history.append({key: adopted[key] for key in ARCHIVE_KEYS})
        manifest = {**adopted, **candidate, "file": archive_filename(candidate), "archiveBytes": len(archive),
                    "history": history}
        observed = build_release(manifest, archive)
        diff = compare_series(release["series"], observed["series"])
    return manifest, observed, diff


def check(adopted, *, fetch_listing=fetch, fetch_workbook=fetch_archive):
    # Checking updates requires only the retained manifest in a sparse checkout.
    candidate, _ = observe(fetch_listing, fetch_workbook)
    changed = any(adopted[key] != candidate[key] for key in EDITION_KEYS)
    return {"changed": changed, "revision": revision(candidate), "candidate": candidate}


def prepare(repo, stage, plan, *, fetch_listing=fetch, fetch_workbook=fetch_archive):
    adopted, release = verify_release(repo / RAW, repo / PUBLISHED)
    candidate = plan["candidate"]
    if (plan["changed"] is not True or candidate.keys() != set(EDITION_KEYS)
            or revision(candidate) != plan["revision"] or all(adopted[key] == candidate[key] for key in EDITION_KEYS)):
        raise LocalUpdateError("The checked plan does not identify a different transaction edition")
    observed_candidate, archive = observe(fetch_listing, fetch_workbook)
    if candidate != observed_candidate:
        raise RetrySource("The official transaction release or workbook changed after the source check")
    manifest, observed, diff = build_candidate(adopted, release, candidate, archive)

    archive_path = RAW / manifest["file"]
    retained = repo / archive_path
    if retained.exists() and retained.read_bytes() != archive:
        raise LocalUpdateError("An immutable transaction workbook path already contains different bytes")
    (stage / RAW).mkdir(parents=True)
    (stage / MANIFEST).write_bytes(json_bytes(manifest))
    outputs = [MANIFEST, *(path.relative_to(stage) for path in write_release(stage / PUBLISHED, observed))]
    if not retained.exists():
        (stage / archive_path).write_bytes(archive)
        outputs.append(archive_path)
    print(f"公表対象 {observed['through']}、公式公表日 {observed['releasedOn']}、"
          f"追加 {diff['addedRows']} 地域月、訂正 {diff['revisedRows']} 地域月。")
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--plan", type=Path)
    mode.add_argument("--offline", action="store_true", help="Verify retained workbooks and the published JSON")
    parser.add_argument("--expected-revision")
    parser.add_argument("--patch", type=Path)
    args = parser.parse_args()
    try:
        if args.check or args.offline:
            if args.expected_revision is not None or (args.check and args.patch is not None):
                raise LocalUpdateError("Preparing a patch requires --plan")
            if args.patch is not None and (args.patch.resolve().is_relative_to(REPO)
                                           or args.patch.exists() or args.patch.is_symlink()):
                raise LocalUpdateError("Use a new patch path outside the checkout")
            if args.check:
                print(json_bytes(check(read_manifest(REPO / RAW))).decode().strip())
            else:
                verify_release(REPO / RAW, REPO / PUBLISHED)
        else:
            plan = read_json(args.plan)
            if args.patch is None or args.expected_revision != plan["revision"]:
                raise LocalUpdateError("Provide the checked revision and a new patch path")
            make_patch(REPO, plan, args.patch, prepare_source=prepare)
    except (OSError, KeyError, TypeError, ValueError, CalledProcessError, *WORKBOOK_ERRORS, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


if __name__ == "__main__":
    main()
