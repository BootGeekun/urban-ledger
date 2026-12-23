#!/usr/bin/env python3
"""Check the adopted residential index and prepare a separate review patch."""

import argparse
from datetime import date
from hashlib import sha256
from pathlib import Path
import re
from subprocess import CalledProcessError
from urllib.parse import urljoin
from urllib.request import Request, build_opener
from urllib.error import HTTPError
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from check_urban_redevelopment_sources import Listing, NoRedirect, fetch, section
from prepare_housing_starts_update import REPO, make_patch, read_json
from publish_residential_condo_price_index import (
    ARCHIVE_URL, DATASET, RELEASE_URL, SOURCE, SOURCE_LIMIT, build_release, compare_series, json_bytes, locate_archive,
)
from release_calendar import publication_due
from source_update_errors import (
    LocalUpdateError, ManualReview, RetrySource, TRANSPORT_ERRORS, fail, source_transport, validate_source,
)


RAW = Path("data/raw") / DATASET
PUBLISHED = Path("data/published") / DATASET / "current.json"
MANIFEST = RAW / "manifest.json"
MONTH = r"(?:令和|平成)(?:元|[0-9]+)年[0-9]+"
DATE = re.compile(r"(令和|平成)(元|[0-9]+)年([0-9]+)月(?:([0-9]+)日)?")
PERIOD = re.compile(rf"({MONTH})(?:~([0-9]+))?月・第[1-4]四半期分")
SHA = re.compile(r"[0-9a-f]{64}")
STRONG_ETAG = re.compile(r'"[!#-~]{1,128}"')


def official_date(text):
    match = DATE.fullmatch(text)
    if not match:
        raise ValueError(f"Unrecognized publication date: {text}")
    era, year, month, day = match.groups()
    first_year = {"令和": 2018, "平成": 1988}[era]
    return date(first_year + (1 if year == "元" else int(year)), int(month), int(day or 1))


def current_listing(body):
    archive_url = locate_archive(body)
    lines = section(Listing(body).lines, "更新情報", re.compile(r"関連情報$"))
    if [label for label, _ in lines[:3]] != ["公表日", "対象期間", "公表資料"] or len(lines) % 3:
        raise ValueError("Unexpected residential publication table")
    editions = {}
    for day, period, document in zip(lines[3::3], lines[4::3], lines[5::3]):
        if period[0].startswith("(正誤表)"):
            # An errata document may refer to a different measure or adjustment.
            # The checked workbook supplies evidence of changes to the original series.
            continue
        published = official_date(day[0])
        match = PERIOD.fullmatch(period[0])
        if not day[0].endswith("日") or not match or document[0] != "PDF" or len(document[1]) != 1:
            raise ValueError(f"Unrecognized release row for {period[0]}")
        first_month, last_month = match.groups()
        month = official_date(first_month + "月")
        if last_month:
            if int(last_month) < month.month:
                raise ValueError(f"Invalid month range for {period[0]}")
            month = month.replace(month=int(last_month))
        label, link = document[1][0]
        through = month.isoformat()[:7]
        pdf = urljoin(SOURCE, link)
        if published < month or label != "PDF" or not RELEASE_URL.fullmatch(pdf) or through in editions:
            raise ValueError(f"Ambiguous or invalid release row for {through}")
        editions[through] = {"through": through, "releasedOn": published.isoformat(), "releaseSource": pdf}
    if not editions:
        raise ValueError("No identifiable residential publication dates")
    return {"archiveSource": archive_url, **editions[max(editions)]}


def get_archive(url, etag=None):
    if not ARCHIVE_URL.fullmatch(url):
        raise ValueError("Unrecognized residential Excel URL")
    headers = {"Accept-Encoding": "identity"}
    if etag:
        headers["If-None-Match"] = etag
    try:
        with build_opener(NoRedirect()).open(Request(url, headers=headers), timeout=30) as response:
            length = response.headers.get("Content-Length")
            if (response.status != 200 or response.headers.get("Content-Encoding", "identity") != "identity"
                    or (length is not None and (not length.isdecimal() or int(length) > SOURCE_LIMIT))):
                raise ValueError("Unexpected status, encoding or length for the residential Excel response")
            body = response.read(SOURCE_LIMIT + 1)
            if not 0 < len(body) <= SOURCE_LIMIT or (length is not None and int(length) != len(body)):
                raise ValueError("Incomplete or oversized residential Excel response")
            tag = response.headers.get("ETag", "")
            return body, tag if STRONG_ETAG.fullmatch(tag) else None
    except HTTPError as error:
        if error.code != 304:
            raise
        with error:
            if not etag or error.headers.get("ETag") != etag:
                raise ValueError("Unexpected residential Excel 304 response") from error
        return None, etag


def observed_etag(path, adopted, url):
    if path is None:
        return {}
    try:
        prior = read_json(path)
        if (prior["archiveSource"] == url and STRONG_ETAG.fullmatch(prior["etag"])
                and SHA.fullmatch(prior["archiveSha256"])
                and (prior["adoptedSha256"] == adopted["archiveSha256"]
                     or prior["archiveSha256"] == adopted["archiveSha256"])):
            return prior
    except (OSError, KeyError, TypeError, ValueError):
        pass  # A missing or invalid cache cannot establish an HTTP validator.
    return {}


def get_listing(fetch_listing):
    with source_transport(), validate_source():
        listing = current_listing(fetch_listing(SOURCE))
        if not publication_due(listing["releasedOn"]):
            raise RetrySource("Residential price edition has a future publication date")
        return listing


def check(adopted, observation=None, *, fetch_listing=fetch, fetch_archive=get_archive):
    listing = get_listing(fetch_listing)
    url = listing["archiveSource"]
    prior = observed_etag(observation, adopted, url)
    with source_transport(), validate_source():
        archive, etag = fetch_archive(url, prior.get("etag"))
        if archive is None:
            if not prior or prior["etag"] != etag:
                raise ValueError("Unverified residential Excel validator")
            digest = prior["archiveSha256"]
        else:
            digest = sha256(archive).hexdigest()
        if observation is not None:
            observation.write_bytes(json_bytes({
                "archiveSource": url, "archiveSha256": digest, "etag": etag or "",
                "adoptedSha256": adopted["archiveSha256"],
            }))
    candidate = {**listing, "archiveSha256": digest}
    changed = any(adopted[key] != value for key, value in candidate.items())
    return {"changed": changed, "revision": sha256(json_bytes(candidate)).hexdigest(), "candidate": candidate}


def prepare(repo, stage, plan, *, fetch_listing=fetch, fetch_archive=get_archive):
    adopted = build_release(repo / RAW)
    candidate = plan["candidate"]
    if (plan["changed"] is not True or sha256(json_bytes(candidate)).hexdigest() != plan["revision"]
            or all(adopted[key] == value for key, value in candidate.items())):
        raise LocalUpdateError("The update plan does not identify a different residential edition")
    url = candidate["archiveSource"]
    with source_transport(), validate_source():
        archive, _ = fetch_archive(url)
        if archive is None or candidate["archiveSha256"] != sha256(archive).hexdigest():
            raise RetrySource("The residential Excel changed after the source check")
    observed = get_listing(fetch_listing)
    if any(candidate[key] != value for key, value in observed.items()):
        raise RetrySource("The official publication listing changed after the source check")

    archive_file = f"residential-{candidate['through']}-{candidate['archiveSha256'][:12]}.xlsx"
    archive_path = RAW / archive_file
    retained = repo / archive_path
    if retained.exists() and retained.read_bytes() != archive:
        raise LocalUpdateError("An immutable residential workbook path already contains different bytes")
    manifest = read_json(repo / MANIFEST)
    entry = {**manifest, **candidate, "archiveBytes": len(archive), "file": archive_file}
    (stage / RAW).mkdir(parents=True)
    (stage / archive_path).write_bytes(archive)
    (stage / MANIFEST).write_bytes(json_bytes(entry))

    with validate_source(BadZipFile, ParseError, IndexError, ArithmeticError, RuntimeError):
        if candidate["through"] < adopted["through"] or candidate["releasedOn"] < adopted["releasedOn"]:
            raise ManualReview("The listed residential edition precedes the adopted edition")
        release = build_release(stage / RAW)
        diff = compare_series(adopted["series"], release["series"])
        if diff["removedRows"] or diff["clearedRows"]:
            raise ManualReview("Previously published residential rows or values are missing")

    (stage / PUBLISHED).parent.mkdir(parents=True)
    (stage / PUBLISHED).write_bytes(json_bytes(release))
    print(f"公表対象 {release['through']}、公式公表日 {release['releasedOn']}、"
          f"追加 {diff['addedRows']} 行、訂正 {diff['revisedRows']} 行。")
    return [MANIFEST, PUBLISHED] if retained.exists() else [MANIFEST, PUBLISHED, archive_path]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--plan", type=Path)
    parser.add_argument("--observation", type=Path, help="Optional trusted Actions cache outside the checkout")
    parser.add_argument("--expected-revision")
    parser.add_argument("--patch", type=Path)
    args = parser.parse_args()
    try:
        if args.check:
            if args.observation and args.observation.resolve().is_relative_to(REPO):
                raise LocalUpdateError("Keep the HTTP observation outside the checkout")
            if args.expected_revision or args.patch:
                raise LocalUpdateError("Preparing a patch requires --plan")
            print(json_bytes(check(read_json(REPO / MANIFEST), args.observation)).decode().strip())
        else:
            plan = read_json(args.plan)
            if args.patch is None or args.expected_revision != plan["revision"] or args.observation is not None:
                raise LocalUpdateError("Provide the checked revision and a new path for the patch")
            make_patch(REPO, plan, args.patch, prepare_source=prepare)
    except (OSError, KeyError, TypeError, ValueError, CalledProcessError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


if __name__ == "__main__":
    main()
