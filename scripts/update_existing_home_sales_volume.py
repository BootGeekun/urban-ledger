#!/usr/bin/env python3
"""Check the official existing-home sales volume index and prepare a review patch."""

import argparse
from datetime import date
from hashlib import sha256
from pathlib import Path
import re
from subprocess import CalledProcessError
from urllib.parse import urljoin
from urllib.request import Request, build_opener

from check_urban_redevelopment_sources import Listing, NoRedirect, SourceReadError, fetch, section
from prepare_housing_starts_update import REPO, make_patch, read_json
from publish_existing_home_sales_volume import (
    ARCHIVE_KEYS, ARCHIVE_LIMIT, ARCHIVE_URL, DATASET, EDITION_KEYS, RELEASE_URL, SOURCE, WORKBOOK_ERRORS,
    archive_filename, build_release, json_bytes, read_manifest, validate_edition, verify_release,
)
from source_update_errors import (
    LocalUpdateError, ManualReview, RetrySource, TRANSPORT_ERRORS, fail, source_transport, validate_source,
)


RAW = Path("data/raw") / DATASET
PUBLISHED = Path("data/published") / DATASET
MANIFEST = RAW / "manifest.json"
CURRENT = PUBLISHED / "current.json"
OFFICIAL_DATE = re.compile(r"(令和|平成)(元|[0-9]+)年([0-9]+)月(?:([0-9]+)日)?")


def japanese_date(label, *, require_day=False):
    match = OFFICIAL_DATE.fullmatch(label)
    if not match or bool(match[4]) != require_day:
        raise ValueError(f"Unrecognized official date: {label!r}")
    era, year, month, day = match.groups()
    offset = 2018 if era == "令和" else 1988
    return date(offset + (1 if year == "元" else int(year)), int(month), int(day or 1))


def official_link(cell, label, pattern):
    text, links = cell
    url = urljoin(SOURCE, links[0][1]) if text == label and len(links) == 1 and links[0][0] == label else ""
    if not pattern.fullmatch(url):
        raise ValueError(f"Unrecognized official sales volume {label} link")
    return url


def current_listing(body):
    lines = Listing(body).lines
    latest = section(lines, "最新データ", re.compile(r"更新情報$"))
    if [text for text, _ in latest] != ["公表資料名", "公表資料", "既存住宅販売量指数", "Excel"]:
        raise ValueError("Unexpected official sales volume Excel table")
    url = official_link(latest[-1], "Excel", ARCHIVE_URL)
    releases = section(lines, "更新情報", re.compile(r"関連情報$"))
    if len(releases) < 6 or [text for text, _ in releases[:3]] != ["公表日", "対象期間", "公表資料"]:
        raise ValueError("Unexpected official sales volume release table")

    published = japanese_date(releases[3][0], require_day=True)
    through = japanese_date(releases[4][0].removesuffix("分"))
    if not releases[4][0].endswith("月分") or published < through:
        raise ValueError("Unexpected current month in the official sales volume listing")
    pdf = official_link(releases[5], "PDF", RELEASE_URL)
    # Historical releases include multi-month tables, but the current month must
    # have exactly one release row and be the most recent monthly entry.
    for label, _ in releases[7::3]:
        if label.endswith("月分") and OFFICIAL_DATE.fullmatch(label[:-1]) and japanese_date(label[:-1]) >= through:
            raise ValueError("Duplicate or out-of-order month in the official sales volume listing")
    return {"through": through.isoformat()[:7], "releasedOn": published.isoformat(),
            "releaseSource": pdf, "archiveSource": url}


def fetch_archive(url):
    if not ARCHIVE_URL.fullmatch(url):
        raise ValueError("Unrecognized sales volume workbook URL")
    request = Request(url, headers={"Accept-Encoding": "identity", "User-Agent": "urban-ledger-source-audit/1.0"})
    with build_opener(NoRedirect()).open(request, timeout=30) as response:
        length = response.headers.get("Content-Length")
        if (response.status != 200 or response.headers.get("Content-Encoding", "identity") != "identity"
                or (length is not None and (not length.isdecimal() or int(length) > ARCHIVE_LIMIT))):
            raise ValueError("Unexpected sales volume workbook response")
        body = response.read(ARCHIVE_LIMIT + 1)
        if not body.startswith(b"PK\x03\x04") or len(body) > ARCHIVE_LIMIT or (
                length is not None and int(length) != len(body)):
            raise ValueError("Unexpected sales volume workbook size or file signature")
        return body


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
        raise ManualReview("Previously published sales volume months or regions disappeared")
    return {
        "addedRows": len(current.keys() - prior.keys()),
        "revisedRows": sum(row != current[key] for key, row in prior.items()),
    }


def build_candidate(adopted, release, candidate, archive):
    with validate_source(*WORKBOOK_ERRORS):
        validate_edition(candidate)
        if candidate["through"] < adopted["through"] or candidate["releasedOn"] < adopted["releasedOn"]:
            raise ManualReview("The official sales volume listing went back to an older edition")
        previous = [{key: adopted[key] for key in ARCHIVE_KEYS}] if (
            candidate["archiveSha256"] != adopted["archiveSha256"]) else []
        if any(candidate["archiveSha256"] == entry["archiveSha256"] for entry in adopted["history"]):
            raise ManualReview("The official sales volume workbook went back to an older retained archive")
        manifest = {**adopted, **candidate, "file": archive_filename(candidate), "archiveBytes": len(archive),
                    "history": [*adopted["history"], *previous]}
        observed = build_release(manifest, archive)
        diff = compare_series(release["series"], observed["series"])
    return manifest, observed, diff


def revision(candidate):
    return sha256(json_bytes(candidate)).hexdigest()


def check(adopted, *, fetch_listing=fetch, fetch_workbook=fetch_archive):
    # The scheduled check only has the retained manifest in its sparse checkout.
    candidate, _ = observe(fetch_listing, fetch_workbook)
    changed = any(adopted[key] != candidate[key] for key in EDITION_KEYS)
    return {"changed": changed, "revision": revision(candidate), "candidate": candidate}


def prepare(repo, stage, plan, *, fetch_listing=fetch, fetch_workbook=fetch_archive):
    adopted, release = verify_release(repo / RAW, repo / PUBLISHED)
    candidate = plan["candidate"]
    if (plan["changed"] is not True or candidate.keys() != set(EDITION_KEYS)
            or revision(candidate) != plan["revision"] or all(adopted[key] == candidate[key] for key in EDITION_KEYS)):
        raise LocalUpdateError("The checked plan does not identify a different sales volume edition")
    observed_candidate, archive = observe(fetch_listing, fetch_workbook)
    if candidate != observed_candidate:
        raise RetrySource("The official sales volume release or workbook changed after the source check")
    manifest, observed, diff = build_candidate(adopted, release, candidate, archive)

    archive_path = RAW / manifest["file"]
    retained = repo / archive_path
    if retained.exists() and retained.read_bytes() != archive:
        raise LocalUpdateError("An immutable sales volume workbook path already contains different bytes")
    (stage / RAW).mkdir(parents=True)
    (stage / MANIFEST).write_bytes(json_bytes(manifest))
    (stage / PUBLISHED).mkdir(parents=True)
    (stage / CURRENT).write_bytes(json_bytes(observed))
    outputs = [MANIFEST, CURRENT]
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
        if args.offline or args.check:
            if args.expected_revision is not None or (args.check and args.patch is not None):
                raise LocalUpdateError("Preparing a patch requires --plan")
            if args.patch is not None and (args.patch.resolve().is_relative_to(REPO) or args.patch.exists()):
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
