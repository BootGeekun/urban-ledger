#!/usr/bin/env python3
"""Check official national L02 editions and prepare a reviewed update patch."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timezone
from email.utils import format_datetime, parsedate_to_datetime
from hashlib import sha256
from os import link
from pathlib import Path
import re
from struct import unpack_from
from subprocess import CalledProcessError
from urllib.error import HTTPError
from urllib.request import Request, build_opener
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from check_land_prices_update import CORRECTIONS, NEWS, catalog_terms, cc_by_license, official_date, official_url, read_page
from check_urban_redevelopment_sources import NoRedirect
from prepare_housing_starts_update import REPO, make_patch, read_json
import publish_prefecture_land_price_survey as latest
import publish_prefecture_land_price_survey_history as history
from publish_retail_rent import json_bytes, write_flat
from source_update_errors import LocalUpdateError, ManualReview, RetrySource, TRANSPORT_ERRORS, fail, source_transport, validate_source


RAW = latest.RAW.relative_to(REPO)
LATEST = RAW / "manifest.json"
HISTORY = RAW / "history-manifest.json"
REGISTRY = latest.REGISTRY.relative_to(REPO)
STRONG_ETAG = re.compile(r'"[!#-~]{1,128}"')
SHA = re.compile(r"[0-9a-f]{64}")


def catalog_url(year):
    return f"{latest.SOURCE}/ksj/gml/datalist/KsjTmplt-L02-{year}.html"


def archive_url(year):
    name = f"L02-{year % 100:02}"
    return f"{latest.SOURCE}/ksj/gml/data/L02/{name}/{name}_GML.zip"


def next_announced_year(page, current_year):
    years = {}
    for row, links in zip(page.rows, page.row_links, strict=True):
        if len(row) != 2:
            continue
        day, label = row
        if not ("都道府県地価調査データ" in label and re.search(r"提供(?:を)?開始しました", label)):
            continue
        match = re.search(r"(20[0-9]{2})年", label)
        if match:
            year = int(match[1])
        elif era := re.search(r"(令和|平成)(元|[0-9]+)年", label):
            year = {"令和": 2018, "平成": 1988}[era[1]] + (1 if era[2] == "元" else int(era[2]))
        else:
            raise ManualReview(f"Could not read the L02 announcement year: {label}")
        published = official_date(day, "/")
        if not published or published < f"{year}-07-01":
            raise ManualReview(f"{year}: the L02 publication date is invalid")
        catalogs = years.setdefault(year, set())
        if "JPGIS2.1" in label:
            catalogs.update(official_url(ref, NEWS) for ref in links)
    if not years:
        raise ManualReview("No identifiable L02 national editions in the official announcements")
    newest = max(years)
    if newest < current_year:
        raise ManualReview(f"{current_year}: the adopted edition is missing from the L02 announcements")
    year = min(newest, current_year + 1)
    if catalog_url(year) not in years.get(year, ()):
        raise ManualReview(f"{year}: no supported L02 announcement with a matching catalog link")
    return year


def confirm_catalog(year, *, current, fetch_page):
    url = catalog_url(year)
    page = fetch_page(url)
    links = {official_url(ref, url) for ref in page.links}
    terms = catalog_terms(page)
    if archive_url(year) not in links:
        raise ManualReview(f"{year}: the official catalog does not list the national L02 ZIP")
    if year == 2017:
        if terms != "商用可" or history.LEGACY_TERMS not in links:
            raise ManualReview(f"{year}: the L02 commercial-use terms require review")
    elif cc_by_license(year, terms, latest.TERMS) is None or latest.TERMS not in links:
        raise ManualReview(f"{year}: the L02 CC BY 4.0 terms require review")
    if current:
        specs = {ref for ref in links if ref and re.fullmatch(
            re.escape(latest.SOURCE) + r"/ksj/gml/product_spec/KS-PS-L02-v[0-9]+_[0-9]+\.pdf", ref)}
        if specs != {latest.SPECIFICATION}:
            raise ManualReview(f"{year}: the L02 product specification requires review")


def read_state(repo):
    current = read_json(repo / LATEST)
    retained = read_json(repo / HISTORY)
    editions = retained["sources"]
    years = [row["year"] for row in editions]
    if (retained["dataset"] != history.DATASET or not years
            or years != list(range(years[0], current["year"] + 1))
            or years[-1] != current["year"]):
        raise LocalUpdateError("Latest and historic L02 source lists disagree")
    shared = ("archiveSha256", "archiveBytes", "archiveSource", "asOf", "file", "source")
    if any(current[k] != editions[-1][k] for k in shared):
        raise LocalUpdateError("Latest L02 source disagrees with the newest history edition")
    for row in editions:
        year = row["year"]
        digest = row["archiveSha256"]
        if (not SHA.fullmatch(digest) or not STRONG_ETAG.fullmatch(row.get("archiveEtag", ""))
                or row["source"] != catalog_url(year) or row["archiveSource"] != archive_url(year)
                or row["asOf"] != f"{year}-07-01" or row["file"] != f"L02-{year % 100:02}_GML-{digest[:12]}.zip"):
            raise LocalUpdateError(f"{year}: retained L02 ZIP has no verified source identity")
    return current, retained


def archive_headers(response, year):
    length = response.headers.get("Content-Length", "")
    tag = response.headers.get("ETag", "")
    modified = response.headers.get("Last-Modified")
    if (response.status != 200 or response.headers.get_content_type() not in
            {"application/zip", "application/x-zip-compressed", "application/octet-stream"}
            or response.headers.get("Content-Encoding", "identity") != "identity"
            or not STRONG_ETAG.fullmatch(tag) or not re.fullmatch(r"[0-9]{1,8}", length)
            or not 0 < int(length) <= history.ARCHIVE_LIMIT):
        raise ManualReview(f"{year}: L02 ZIP response has no strong validator or valid length")
    if modified:
        timestamp = parsedate_to_datetime(modified)
        if timestamp.tzinfo is None:
            raise ManualReview(f"{year}: Last-Modified has no time zone")
        modified = format_datetime(timestamp.astimezone(timezone.utc), usegmt=True)
    return {"archiveEtag": tag, "archiveBytes": int(length), "archiveLastModified": modified}


def request_zip(year, method, **headers):
    key_headers = {"Accept-Encoding": "identity", "Cache-Control": "no-cache"}
    return build_opener(NoRedirect()).open(
        Request(archive_url(year), method=method, headers={**key_headers, **headers}), timeout=60)


def probe_zip(year, previous):
    expected_tag = previous["archiveEtag"] if previous else None
    try:
        with request_zip(year, "HEAD", **({"If-None-Match": expected_tag} if expected_tag else {})) as response:
            observed = archive_headers(response, year)
    except HTTPError as error:
        if error.code != 304:
            raise
        with error:
            if not expected_tag or error.headers.get("ETag") != expected_tag:
                raise ManualReview(f"{year}: the L02 ZIP 304 has an unverified validator") from error
        return None
    if observed["archiveEtag"] == expected_tag:
        if observed["archiveBytes"] != previous["archiveBytes"]:
            raise ManualReview(f"{year}: the L02 ZIP length changed under the retained ETag")
        return None
    return observed


def download_zip(year, candidate):
    try:
        with request_zip(year, "GET", **{"If-Match": candidate["archiveEtag"]}) as response:
            observed = archive_headers(response, year)
            if any(observed[k] != candidate[k] for k in ("archiveEtag", "archiveBytes")):
                raise RetrySource(f"{year}: national ZIP changed after the source check")
            body = response.read(observed["archiveBytes"] + 1)
    except HTTPError as error:
        if error.code == 412:
            error.close()
            raise RetrySource(f"{year}: national ZIP changed after the source check") from error
        raise
    if len(body) != candidate["archiveBytes"]:
        raise RetrySource(f"{year}: incomplete national ZIP")
    return body


def check(repo, *, fetch_page=read_page, probe=probe_zip):
    current, retained = read_state(repo)
    previous = {entry["year"]: entry for entry in retained["sources"]}
    with source_transport(), validate_source():
        newest = next_announced_year(fetch_page(NEWS), current["year"])
        if newest not in previous:
            confirm_catalog(newest, current=True, fetch_page=fetch_page)
        years = sorted(set(previous) | {newest})
        with ThreadPoolExecutor(max_workers=3) as pool:
            observations = list(pool.map(lambda year: probe(year, previous.get(year)), years))
    candidates = [{"year": year, **observed} for year, observed in zip(years, observations) if observed]
    return {
        "changed": bool(candidates), "revision": sha256(json_bytes(candidates)).hexdigest(),
        "candidates": candidates,
    }


def correction_notices(page, years):
    # The 2026 notice names L01 files. Only explicit national L02 filenames qualify.
    notices = {}
    for row in page.rows:
        if len(row) != 4 or "都道府県地価調査" not in row[1]:
            continue
        for short_year in re.findall(r"(?<![\w-])L02-([0-9]{2})_GML\.zip(?![\w.])", row[2]):
            year = int(short_year) + 2000
            if year not in years:
                continue
            published = official_date(row[0], ".")
            if published is None or published < f"{year}-07-01" or not row[3]:
                raise ManualReview(f"{year}: malformed national L02 correction notice")
            if year not in notices or published > notices[year]["date"]:
                notices[year] = {"date": published, "source": CORRECTIONS, "note": row[3]}
    return notices


def archive_layout(path, year, *, current):
    stem = f"L02-{year % 100:02}"
    with ZipFile(path) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise ManualReview(f"{year}: duplicate archive members")
        dbfs = [name for name in names if re.fullmatch(rf"(?:{stem}_GML/)?L02[-_]{year % 100:02}\.dbf", name)]
        if len(dbfs) != 1 or not 32 <= archive.getinfo(dbfs[0]).file_size <= history.DBF_MEMBER_LIMIT:
            raise ManualReview(f"{year}: no unique national L02 DBF")
        with archive.open(dbfs[0]) as stream:
            count, = unpack_from("<I", stream.read(32), 4)
        layout = {"dbf": dbfs[0], "sourcePointCount": count}
        if current:
            geos = [name for name in names if name in {f"{stem}.geojson", f"{stem}_GML/{stem}.geojson"}]
            if len(geos) != 1:
                raise ManualReview(f"{year}: no unique national L02 GeoJSON")
            layout["geojson"] = geos[0]
    return layout


def stage_archive(repo, stage, edition, changed):
    target = RAW / edition["asOf"] / edition["file"]
    retained = repo / target
    if retained.exists():
        if latest.sha256(retained) != edition["archiveSha256"]:
            raise LocalUpdateError(f"Immutable L02 archive differs: {target}")
    else:
        target_path = stage / target
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(changed)
        return target
    (stage / target).parent.mkdir(parents=True, exist_ok=True)
    if not (stage / target).exists():
        link(retained, stage / target)
    return None


def new_latest_manifest(repo, current, edition, layout, counts):
    year = edition["year"]
    registry = {}
    if year != current["year"]:
        references = [row for row in read_json(repo / REGISTRY / "manifest.json")["files"]
                      if row["reference_date"] == f"{year}-01-01"]
        if len(references) != 1:
            raise ManualReview(f"{year}: adopt the same-year resident registry before updating L02")
        registry = {"registryArchiveSha256": references[0]["sha256"], "registrySource": references[0]["catalog_url"]}
    result = {**{key: value for key, value in current.items() if key != "correctionNotice"}, **registry}
    shared = ("year", "asOf", "source", "archiveSource", "archiveSha256", "archiveBytes", "archiveLastModified",
              "file", "sourcePointCount", "terms", "license", "credit", "correctionNotice")
    result.update({key: edition[key] for key in shared if key in edition})
    return {**result, "geojson": layout["geojson"], "forestPointCount": counts["forestPointCount"]}


def stage_release(repo, stage, directory, release):
    relative = directory.relative_to(REPO)
    write_flat(stage / relative, *release)
    return [path.relative_to(stage) for path in sorted((stage / relative).rglob("*.json"))
            if not (repo / path.relative_to(stage)).exists()
            or (repo / path.relative_to(stage)).read_bytes() != path.read_bytes()]


def verify_latest_agrees(latest_release, history_release):
    year = str(latest_release[0]["year"])
    if latest_release[0]["year"] != history_release[0]["throughYear"]:
        raise ManualReview("Latest and historical L02 releases have different ending years")
    for code, shard in latest_release[1].items():
        prices = {code: {use: {k: v for k, v in row.items() if k != "sameSiteChange"}
                         for use, row in uses.items()}
                  for code, uses in json.loads(shard)["rows"].items()}
        history_prices = {code: values[year] for code, values in json.loads(history_release[1][code])["rows"].items()
                          if year in values}
        if prices != history_prices:
            raise ManualReview(f"{code}: latest GeoJSON and historical DBF prices disagree")


def prepare(repo, stage, plan, *, fetch_page=read_page, fetch_zip=download_zip):
    current, retained = read_state(repo)
    candidates = plan["candidates"]
    if (plan["changed"] is not True or not candidates or sha256(json_bytes(candidates)).hexdigest() != plan["revision"]):
        raise LocalUpdateError("L02 update plan has no checked revision")
    previous = {entry["year"]: entry for entry in retained["sources"]}
    years = [entry["year"] for entry in candidates]
    if (years != sorted(set(years)) or not set(years) <= previous.keys() | {current["year"] + 1}
            or not all(STRONG_ETAG.fullmatch(entry["archiveEtag"])
                       and type(entry["archiveBytes"]) is int and 0 < entry["archiveBytes"] <= history.ARCHIVE_LIMIT
                       and entry["archiveEtag"] != previous.get(entry["year"], {}).get("archiveEtag")
                       for entry in candidates)):
        raise LocalUpdateError("Invalid L02 ZIP candidate")
    newest = max(current["year"], years[-1])
    with source_transport(), validate_source(BadZipFile, ParseError, IndexError, ArithmeticError):
        if newest != next_announced_year(fetch_page(NEWS), current["year"]):
            raise RetrySource("The announced L02 year changed after the source check")
        try:
            with source_transport():
                notices = correction_notices(fetch_page(CORRECTIONS), years)
        except RetrySource as error:
            print(f"Could not read the supplementary KSJ correction notices: {error}")
            notices = {}
        for row in previous.values():
            path = RAW / row["asOf"] / row["file"]
            (stage / path).parent.mkdir(parents=True, exist_ok=True)
            link(repo / path, stage / path)
        outputs = [HISTORY]
        changed_years = []
        latest_manifest = current
        for candidate in candidates:
            year = candidate["year"]
            before = previous.get(year)
            confirm_catalog(year, current=year == newest, fetch_page=fetch_page)
            body = fetch_zip(year, candidate)
            digest = sha256(body).hexdigest()
            if before and digest == before["archiveSha256"]:
                previous[year] = {**before, "archiveEtag": candidate["archiveEtag"]}
                continue
            as_of = f"{year}-07-01"
            edition = {
                **(before or {}), **candidate, "asOf": as_of, "archiveSource": archive_url(year),
                "source": catalog_url(year), "archiveSha256": digest,
                "file": f"L02-{year % 100:02}_GML-{digest[:12]}.zip",
                "terms": history.LEGACY_TERMS if year == 2017 else latest.TERMS,
                "license": history.LEGACY_TERMS if year == 2017 else latest.LICENSE,
                "licenseLabel": "商用可" if year == 2017 else "CC BY 4.0",
                "credit": current["credit"],
            }
            if year in notices and notices[year]["date"] >= edition.get("correctionNotice", {}).get("date", ""):
                edition["correctionNotice"] = notices[year]
            from land_archive import reject_reversion
            reject_reversion(repo, "L02", year, digest)
            stage_archive(repo, stage, edition, body)  # build input only, never a Git output
            layout = archive_layout(stage / RAW / as_of / edition["file"], year, current=year == newest)
            edition.update({key: value for key, value in layout.items() if key != "geojson"})
            rows, counts = history.read_edition(stage / RAW, edition)
            if before and rows.keys() != history.read_edition(repo / RAW, before)[0].keys():
                raise ManualReview(f"{year}: municipal coverage changed in the L02 correction")
            if year == newest:
                latest_manifest = new_latest_manifest(repo, current, edition, layout, counts)
            previous[year] = edition
            changed_years.append(year)
        (stage / HISTORY).write_bytes(json_bytes({**retained, "sources": [previous[y] for y in sorted(previous)]}))
        if changed_years:
            (stage / LATEST).write_bytes(json_bytes(latest_manifest))
            latest_release = latest.build_release(stage / RAW, repo / REGISTRY)
            historical_release = history.build_release(stage / RAW)
            verify_latest_agrees(latest_release, historical_release)
            if latest_manifest != current:
                outputs.append(LATEST)
                outputs += stage_release(repo, stage, latest.PUBLISHED, latest_release)
            outputs += stage_release(repo, stage, history.PUBLISHED, historical_release)
        print(f"L02 ZIP changed: {', '.join(map(str, changed_years)) or 'no'}; checked {len(candidates)} candidate(s).")
        return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--plan", type=Path)
    parser.add_argument("--expected-revision")
    parser.add_argument("--patch", type=Path)
    args = parser.parse_args()
    try:
        if args.check:
            if args.expected_revision or args.patch:
                raise LocalUpdateError("Preparing a patch requires --plan")
            print(json_bytes(check(REPO)).decode().strip())
        else:
            plan = read_json(args.plan)
            if args.patch is None or args.expected_revision != plan["revision"]:
                raise LocalUpdateError("Provide the checked revision and a new path for the patch")
            make_patch(REPO, plan, args.patch, prepare_source=prepare)
    except (OSError, KeyError, TypeError, ValueError, CalledProcessError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


if __name__ == "__main__":
    main()
