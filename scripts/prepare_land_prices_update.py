#!/usr/bin/env python3
"""Validate official L01 candidates and prepare a review patch from a clean checkout."""

import argparse
import json
import os
import re
import struct
from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime, parsedate_to_datetime
from hashlib import sha256 as digest_bytes
from pathlib import Path
from subprocess import CalledProcessError, check_output, run
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
from zlib import error as DecompressionError

from ingest_land_prices import build as build_recent, features, normalize_point, sha256
from publish_appraisal_roads import build_release as build_appraisal_roads
from publish_land_prices import FIRST_YEAR, PREFECTURES, build_release, dbf_points
from publish_land_points import PUBLISHED as LAND_POINTS, build_release as build_land_points
from publish_land_rollups import PUBLISHED as ROLLUPS, build_release as build_rollups
from publish_land_station_context import (
    PUBLISHED as LAND_STATION_CONTEXT, STATION_RAW, build_release as build_land_station_context,
)
from publish_retail_rent import flat_area_files, flat_files, json_bytes, write_flat
from publish_station_directory import PUBLISHED as STATION_DIRECTORY
from publish_station_land_areas import (
    PUBLISHED as STATION_LAND_AREAS, build_release as build_station_land_areas,
    read_release as read_station_land_areas, stage_release as stage_station_land_areas,
)
from source_update_errors import ManualReview, RetrySource, TRANSPORT_ERRORS, fail, source_transport, validate_source


REPO = Path(__file__).resolve().parents[1]
RAW = Path("data/raw/land-prices")
APPRAISAL_RAW = Path("data/raw/appraisal-roads")
APPRAISAL_PUBLISHED = Path("data/published/appraisal-roads")
DERIVED = Path("data/derived/land-prices")
PUBLISHED = Path("data/published/land-prices")
ORIGIN = "https://nlftp.mlit.go.jp/ksj/gml"
RECENT_FIRST = 2022
JST = timezone(timedelta(hours=9))
MAX_DOWNLOAD = 50 * 1024 * 1024
MAX_UNCOMPRESSED = 600 * 1024 * 1024
RECENT_SPECS = {2022: "3.1", 2023: "3.1", 2024: "3.2", 2025: "3.3"}
DERIVED_FILES = ("manifest.json", "municipality-annual.csv", "points.csv")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    # The staging directory can contain hard links to the original inputs.
    path.unlink(missing_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def validate_plan(plan):
    candidates = plan["candidates"]
    latest = plan["latest_year"]
    if (not isinstance(candidates, list) or plan["changed"] is not bool(candidates)
            or type(latest) is not int or not RECENT_FIRST <= latest <= datetime.now(JST).year):
        raise ValueError("Invalid nationwide L01 plan")
    encoded = json.dumps(candidates, sort_keys=True, ensure_ascii=False).encode()
    if digest_bytes(encoded).hexdigest() != plan["revision"]:
        raise ValueError("The L01 plan failed its revision checksum")


def candidate_location(candidate):
    year = candidate["year"]
    if type(year) is not int or not FIRST_YEAR <= year <= datetime.now(JST).year:
        raise ValueError(f"{year}: unsupported year or prefecture-only correction; manual review required")
    group = "historical" if year < RECENT_FIRST else "current"
    stem = f"L01-{year % 100:02d}"
    expected_file = f"{stem}_GML.zip"
    expected_url = f"{ORIGIN}/data/L01/{stem}/{expected_file}"
    catalog_pattern = rf"{re.escape(ORIGIN)}/datalist/KsjTmplt-L01(?:-[0-9]{{4}}|-v[0-9]+_[0-9]+)?\.html"
    if (candidate["archive_group"] != group or candidate["file"] != expected_file
            or candidate["source_url"] != expected_url
            or not re.fullmatch(catalog_pattern, candidate["catalog_url"])):
        raise ValueError(f"{year}: unexpected nationwide L01 plan entry")
    if type(candidate["size_bytes"]) is not int or not 0 < candidate["size_bytes"] <= MAX_DOWNLOAD:
        raise ValueError(f"{year}: missing or excessive download size")
    return stem, group


def download(candidate, path):
    request = Request(candidate["source_url"], headers={"Accept-Encoding": "identity"})
    deadline = monotonic() + 120
    with source_transport():
        response = build_opener(NoRedirect()).open(request, timeout=30)
    with response, path.open("xb") as output:
        size = candidate["size_bytes"]
        if response.status != 200 or response.headers.get("Content-Encoding", "identity") != "identity":
            raise ManualReview("Expected a complete official ZIP")
        if response.headers.get("Content-Length") not in (None, str(size)):
            raise RetrySource("The ZIP size changed after the source check")
        for key, header in (("last_modified", "Last-Modified"), ("etag", "ETag")):
            actual = response.headers.get(header)
            if key == "last_modified" and actual is not None:
                try:
                    timestamp = parsedate_to_datetime(actual)
                except ValueError as error:
                    raise RetrySource("The ZIP Last-Modified changed after the source check") from error
                actual = format_datetime(timestamp.astimezone(timezone.utc), usegmt=True)
            if candidate[key] is not None and actual != candidate[key]:
                raise RetrySource(f"The ZIP {header} changed after the source check")
        remaining = size
        while remaining:
            with source_transport():
                block = response.read(min(1024 * 1024, remaining))
            if not block or monotonic() > deadline:
                raise RetrySource("Incomplete ZIP download")
            output.write(block)
            remaining -= len(block)
        with source_transport():
            if response.read(1):
                raise RetrySource("ZIP exceeds the checked byte count")


def zip_layout(archive, stem, old, recent):
    entries = archive.infolist()
    names = {item.filename for item in entries}
    if (len(entries) != len(names) or not 5 <= len(entries) <= 12
            or sum(item.file_size for item in entries) > MAX_UNCOMPRESSED):
        raise ValueError(f"{stem}: unexpected ZIP size or member count")
    # Current releases use one flat directory; the 2018 nationwide ZIP uses _00_GML.
    if any(not re.fullmatch(rf"(?:{stem}(?:_00)?_GML/)?[A-Za-z0-9_.-]+|{stem}(?:_00)?_GML/", name)
           or name.rsplit("/", 1)[-1] in (".", "..") for name in names):
        raise ValueError(f"{stem}: unexpected ZIP member path")

    def member(pattern, present=True):
        matches = sorted(name for name in names if re.fullmatch(pattern, name.rsplit("/", 1)[-1]))
        if len(matches) != int(present):
            raise ValueError(f"{stem}: unexpected ZIP members matching {pattern}")
        return matches[0] if present else None

    dbf = member(rf"{stem}(?:-g_LandPrice)?\.dbf")
    metadata = member(rf"KS-META-{stem}(?:-g)?\.xml")
    geojson = member(rf"{stem}\.geojson", recent or any(name.endswith(".geojson") for name in names))
    for pattern in (rf"{stem}(?:-g_LandPrice)?\.shp", rf"{stem}(?:-g_LandPrice)?\.shx",
                    rf"{stem}(?:-g)?\.xml"):
        member(pattern)
    if old and old.get("dbf_member", dbf) != dbf:
        raise ValueError(f"{stem}: DBF member changed; manual review required")
    if archive.getinfo(metadata).file_size > 1024 * 1024:
        raise ValueError(f"{stem}: excessive metadata size")
    corrupt = archive.testzip()
    if corrupt:
        raise ValueError(f"{stem}: invalid ZIP member checksum for {corrupt}")
    return dbf, metadata, geojson


def recent_metadata(archive, metadata_member, year, old, catalog_url):
    data = archive.read(metadata_member)
    declaration = re.match(rb'<\?xml[^>]*encoding=["\']([A-Za-z0-9_-]+)["\']', data)
    encoding = declaration[1].decode().lower() if declaration else "utf-8"
    if encoding not in ("shift_jis", "utf-8", "utf8", "cp932"):
        raise ValueError(f"{year}: unrecognized metadata encoding")
    xml = data.decode("cp932" if encoding == "shift_jis" else encoding)
    if "<!DOCTYPE" in xml or "<!ENTITY" in xml:
        raise ValueError(f"{year}: unexpected metadata declaration")
    root = ElementTree.fromstring(xml)
    citation = root.find(".//{*}MD_DataIdentification/{*}citation")
    title = citation.findtext("{*}title", "") if citation is not None else ""
    versions = {version for node in root.findall(".//{*}title")
                for version in re.findall(r"地価公示[^\n]*製品仕様書\s*第([0-9]+\.[0-9]+)版", node.text or "")}
    if not ("地価公示" in title and "全国" in title and len(versions) == 1):
        raise ValueError(f"{year}: expected nationwide L01 metadata with one documented product specification")
    version = versions.pop()
    expected_spec = RECENT_SPECS.get(year, "4.0")
    if version != expected_spec or (old and old["product_specification_version"] != version):
        raise ValueError(f"{year}: product specification {version} requires manual review")
    metadata_date = date.fromisoformat(citation.findtext("{*}date/{*}date", ""))
    if metadata_date.year != year or metadata_date < date(year, 1, 1):
        raise ValueError(f"{year}: unexpected metadata date {metadata_date}")
    if version != "3.1":
        period = root.find(".//{*}EX_TemporalExtent/{*}extent/{*}beginEnd")
        expected = f"{year}-01-01"
        if period is None or {period.findtext(f"{{*}}{name}") for name in ("begin", "end")} != {expected}:
            raise ValueError(f"{year}: invalid metadata valuation date")
    dictionary = catalog_url
    if old:
        dictionary = old["data_dictionary_url"]
    elif version == "3.1":
        dictionary = f"{ORIGIN}/datalist/KsjTmplt-L01-v3_1.html"
    return {
        "product_specification_version": version,
        "product_specification_url": f"{ORIGIN}/product_spec/KS-PS-L01-v{version.replace('.', '_')}.pdf",
        "data_dictionary_url": dictionary,
        "metadata_date": metadata_date.isoformat(),
        "metadata_member": metadata_member,
    }


def inspect_zip(path, candidate, stem, old, recent):
    year = candidate["year"]
    entry = {
        **(old or {}),
        "year": year,
        "valuation_date": f"{year}-01-01",
        "source_url": candidate["source_url"],
        "retrieved_on": datetime.now(JST).date().isoformat(),
        "file": candidate["file"],
        "size_bytes": path.stat().st_size,
        "sha256": sha256(path),
    }
    if "published_on" in candidate:
        published_on = date.fromisoformat(candidate["published_on"])
        if published_on.year != year:
            raise ValueError(f"{year}: unexpected official publication date {published_on}")
        entry["published_on"] = published_on.isoformat()
    with ZipFile(path) as archive:
        dbf, metadata, geojson = zip_layout(archive, stem, old, recent)
        with archive.open(dbf) as records:
            header = records.read(32)
            if len(header) != 32:
                raise ValueError(f"{year}: incomplete DBF header")
            count = struct.unpack_from("<I", header, 4)[0]
        if not 15_000 <= count <= 50_000:
            raise ValueError(f"{year}: unexpected nationwide DBF record count {count}")
        entry.update(dbf_member=dbf, point_count=count)
        if recent:
            entry.update(recent_metadata(archive, metadata, year, old, candidate["catalog_url"]))
            entry.update(geojson_member=geojson, geojson_zip_timestamp=datetime(
                *archive.getinfo(geojson).date_time,
            ).isoformat())

    dbf_sites = {}
    for site, price in dbf_points(path, entry):
        if site in dbf_sites:
            raise ValueError(f"{year}: duplicate DBF site {site}")
        dbf_sites[site] = price
    if {site[0][:2] for site, price in dbf_sites.items() if price} != PREFECTURES:
        raise ValueError(f"{year}: expected published prices in all 47 prefectures")
    if recent:
        legacy = entry["product_specification_version"] == "3.1"
        seen = set()
        for props in features(path, geojson):
            point = normalize_point(props, year, legacy)
            site = tuple(point[key] for key in ("municipality_code", "use_code", "point_number"))
            if site in seen or dbf_sites.get(site) != point["price_yen_per_m2"]:
                raise ValueError(f"{year}: inconsistent or duplicate GeoJSON point {site}")
            seen.add(site)
        if seen != dbf_sites.keys():
            raise ValueError(f"{year}: GeoJSON omits DBF sites")
    return entry, dbf_sites


def archive_candidate(stage, candidate, manifests, stem, group, old):
    year = candidate["year"]
    directory = RAW / ("historical" if group == "historical" else "")
    target = directory / candidate["file"]
    old_path = REPO / target
    retain_original = old is not None and old_path.exists()
    retained = []
    with TemporaryDirectory(dir=stage) as temp:
        candidate_zip = Path(temp) / candidate["file"]
        download(candidate, candidate_zip)
        if candidate_zip.stat().st_size != candidate["size_bytes"]:
            raise RetrySource(f"{year}: incomplete archive")
        matches_previous = old is not None and sha256(candidate_zip) == old["sha256"]
        if old is not None and not retain_original and not matches_previous:
            raise ValueError(f"{year}: restore the previous archive before adopting a different edition")
        if retain_original and matches_previous:
            if sha256(old_path) != old["sha256"]:
                raise ValueError(f"{year}: the retained archive is inconsistent with its manifest")
            new = old.copy()
        else:
            with validate_source(BadZipFile, DecompressionError, ElementTree.ParseError, struct.error):
                new, sites = inspect_zip(candidate_zip, candidate, stem, old, group == "current")
            if retain_original:
                old_sites = {site for site, price in dbf_points(old_path, old) if price}
                if not old_sites.issubset(site for site, price in sites.items() if price):
                    raise ManualReview(f"{year}: previously priced sites disappeared; manual review required")
                revision_dir = directory / "revisions" / str(year) / old["sha256"]
                saved_zip = revision_dir / old["file"]
                saved = revision_dir / "manifest.json"
                if (REPO / saved_zip).exists() or (REPO / saved).exists():
                    # An upstream reversion can make an already archived ZIP current again.
                    if not (REPO / saved_zip).is_file() or not (REPO / saved).is_file():
                        raise ValueError(f"{year}: incomplete retained revision {old['sha256']}")
                    if (sha256(REPO / saved_zip) != old["sha256"]
                            or read_json(REPO / saved)["sha256"] != old["sha256"]):
                        raise ValueError(f"{year}: retained revision does not match its manifest")
                else:
                    (stage / saved_zip).parent.mkdir(parents=True, exist_ok=True)
                    (stage / saved_zip).hardlink_to(old_path)
                    write_json(stage / saved, old)
                    retained.extend((saved_zip, saved))
            candidate_zip.replace(stage / target)
            retained.append(target)
        new["source_http"] = {key: candidate[key] for key in ("last_modified", "etag", "size_bytes")}
        if "catalog_license" in candidate:
            new["catalog_license"] = {key: candidate["catalog_license"][key] for key in (
                "name", "url", "dataset_terms_url", "source_terms",
            )}
        if "official_revision" in candidate:
            notice = candidate["official_revision"]
            with validate_source():
                date.fromisoformat(notice["published_on"])
                if not isinstance(notice["description"], str) or not notice["description"].strip():
                    raise ValueError(f"{year}: empty official correction notice")
            new["official_revision"] = {key: notice[key] for key in ("published_on", "description")}
        manifests[group][year] = new
    return retained


def git(*args, env=None):
    return check_output(["git", *args], cwd=REPO, env=env)


def read_published(manifest, directory):
    version = manifest["version"]
    index = {key: value for key, value in manifest.items() if key not in ("version", "areas")}
    if version != digest_bytes(json_bytes(index)).hexdigest():
        raise ValueError("The previous published version does not match its manifest")
    hashes = manifest["sha256"]
    if set(hashes) != set(manifest["areas"]):
        raise ValueError("The area lists in the previous published manifest differ")
    files = {Path("current.json"): json_bytes(manifest)}
    if directory == ROLLUPS:
        catalog = manifest["catalog"]
        path = Path("catalog.json")
        data = (REPO / directory / path).read_bytes()
        if catalog["path"] != path.as_posix() or catalog["sha256"] != digest_bytes(data).hexdigest():
            raise ValueError("Checksum or path mismatch for the previous land rollups catalog")
        files[path] = data
    for code, expected in hashes.items():
        if ((not re.fullmatch(r"[0-9]{5}", code) and not (directory == ROLLUPS and code in PREFECTURES))
                or manifest["areas"][code] != f"versions/{version}/{code}.json"):
            raise ValueError(f"Unexpected previous published area path for {code}")
        path = Path("areas") / f"{code}.json"
        data = (REPO / directory / path).read_bytes()
        if digest_bytes(data).hexdigest() != expected:
            raise ValueError(f"Checksum mismatch for previous published area {code}")
        files[path] = data
    if flat_area_files(REPO / directory, include_prefectures=directory == ROLLUPS) != {
        path for path in files if path.parent == Path("areas")
    }:
        raise ValueError("The previous published area files differ from the manifest")
    return files


def verify_catalog_license(manifest, candidate, latest):
    year = candidate["year"]
    official_terms = candidate.get("catalog_license", {})
    accepted_urls = {f"{ORIGIN}/datalist/KsjTmplt-L01-{value}.html" for value in (year, latest)}
    if (any(official_terms.get(key) != manifest["license"][key] for key in ("name", "url"))
            or official_terms.get("dataset_terms_url") not in accepted_urls
            or not official_terms.get("source_terms")):
        raise ManualReview(f"{year}: catalog license requires manual review")


def update_attribution(manifest, candidate):
    year = candidate["year"]
    catalog = candidate["catalog_url"]
    official_terms = candidate["catalog_license"]
    if catalog != f"{ORIGIN}/datalist/KsjTmplt-L01-{year}.html":
        raise ValueError(f"{year}: expected the new edition's official catalog")
    license_terms = manifest["license"]
    previous_catalog = manifest["catalog_url"]
    manifest["catalog_url"] = catalog
    license_terms["dataset_terms_url"] = catalog
    license_terms["source_terms"] = official_terms["source_terms"]
    license_terms["checked_on"] = datetime.now(JST).date().isoformat()
    license_terms["attribution"] = license_terms["attribution"].replace(previous_catalog, catalog)


def stage_release(stage, directory, previous, release, *, catalog=None):
    previous_files = read_published(previous, directory)
    current_files = flat_files(*release, catalog=catalog)
    for path, content in previous_files.items():
        if path.parent != Path("areas"):
            continue
        if path not in current_files:
            raise ManualReview(f"Published area {path.stem} disappeared; manual review required")
        before = {(row["year"], row["useCode"]) for row in json.loads(content)["annual"]}
        after = {(row["year"], row["useCode"]) for row in json.loads(current_files[path])["annual"]}
        if not before.issubset(after):
            raise ManualReview(f"Published annual rows disappeared for {path.stem}; manual review required")
    write_flat(stage / directory, *release, catalog=catalog)
    return [directory / path for path, data in current_files.items() if previous_files.get(path) != data]


def stage_land_snapshot(stage, previous, release, *, directory=LAND_POINTS, date_key="through"):
    previous_files = read_published(previous, directory)
    current_files = flat_files(*release)
    removed = previous_files.keys() - current_files.keys()
    if removed and previous[date_key] == release[0][date_key]:
        raise ManualReview("Published standard-site areas disappeared in a same-year correction")
    write_flat(stage / directory, *release)
    changed = {path for path, data in current_files.items() if previous_files.get(path) != data}
    return [directory / path for path in sorted(changed | removed)]


def stage_appraisal_correction(stage, candidate_years):
    """An L01 correction can change the price paired with an archived road appraisal."""
    previous = read_json(REPO / APPRAISAL_PUBLISHED / "current.json")
    if not set(candidate_years).intersection(previous["reportYears"]):
        return []
    with validate_source(DecompressionError):
        release = build_appraisal_roads(REPO / APPRAISAL_RAW, stage / DERIVED / "points.csv",
                                        stage / RAW / "manifest.json")
    if (release[0]["reportYears"] != previous["reportYears"]
            or release[0]["areas"].keys() != previous["areas"].keys()):
        raise ManualReview("A land-price correction changed appraisal coverage")
    return stage_land_snapshot(stage, previous, release, directory=APPRAISAL_PUBLISHED)


def check_station_context_pins(context, points, station):
    if (context["landPointsVersion"] != points["version"] or context["landArchiveSha256"] != points["archiveSha256"]
            or context["landAsOf"] != points["asOf"] or context["archiveSha256"] != station["archiveSha256"]
            or context["through"] != station["years"][-1]):
        raise ValueError("The published station context has out-of-date land-point or S12 inputs")


def prepare(plan, stage):
    manifests = {}
    sources = {}
    for group, directory in (("current", RAW), ("historical", RAW / "historical")):
        relative = directory / "manifest.json"
        sources[group] = read_json(REPO / relative)
        archives = sources[group]["archives"]
        manifests[group] = {entry["year"]: entry for entry in archives}
        if len(manifests[group]) != len(archives):
            raise ValueError(f"Duplicate archived L01 year in {relative}")
        (stage / directory).mkdir(parents=True, exist_ok=True)
        for entry in archives:
            year = entry["year"]
            if group == "historical" and year < FIRST_YEAR:
                continue
            expected_group = "historical" if year < RECENT_FIRST else "current"
            if group != expected_group or entry["file"] != f"L01-{year % 100:02d}_GML.zip":
                raise ValueError(f"{year}: unexpected archive path in {relative}")
            path = directory / entry["file"]
            if (REPO / path).exists():
                (stage / path).hardlink_to(REPO / path)

    previous = read_json(REPO / PUBLISHED / "current.json")
    previous_points = read_json(REPO / LAND_POINTS / "current.json")
    previous_year = int(previous["through"])
    if (previous_points["through"] != previous["through"]
            or previous_points["archiveSha256"] != manifests["current"][previous_year]["sha256"]):
        raise ValueError("The published standard sites do not match the current L01 edition")
    previous_context = read_json(REPO / LAND_STATION_CONTEXT / "current.json")
    check_station_context_pins(previous_context, previous_points, read_json(REPO / STATION_RAW / "manifest.json"))

    candidates = {}
    for candidate in plan["candidates"]:
        with validate_source():
            stem, group = candidate_location(candidate)
        year = candidate["year"]
        old = manifests[group].get(year)
        if year in candidates or year > plan["latest_year"]:
            raise ValueError(f"{year}: duplicate candidate or candidate beyond the latest edition")
        if group == "current" and (old is None or "catalog_license" in candidate):
            verify_catalog_license(sources[group], candidate, plan["latest_year"])
        candidates[year] = candidate, stem, group, old
    paths = []
    for year in sorted(candidates):
        candidate, stem, group, old = candidates[year]
        paths.extend(archive_candidate(stage, candidate, manifests, stem, group, old))
        spec = candidate.get("catalog_specification_url")
        if group == "current" and spec is not None:
            if spec != manifests[group][year]["product_specification_url"]:
                raise ManualReview(f"{year}: catalog product specification disagrees with the ZIP metadata")

    through = max(manifests["current"])
    if through != plan["latest_year"] or through < previous_year:
        raise ValueError("The L01 plan does not cover the latest published year")
    if through > previous_year:
        candidate, _, _, _ = candidates[through]
        verify_catalog_license(sources["current"], candidate, through)
        update_attribution(sources["current"], candidate)
    for group, directory in (("current", RAW), ("historical", RAW / "historical")):
        relative = directory / "manifest.json"
        manifest = sources[group]
        manifest["archives"] = [manifests[group][year] for year in sorted(manifests[group])]
        write_json(stage / relative, manifest)
        if (stage / relative).read_bytes() != (REPO / relative).read_bytes():
            paths.append(relative)
    if RAW / "manifest.json" in paths:
        with validate_source(BadZipFile, DecompressionError, struct.error):
            build_recent(stage / RAW, stage / DERIVED, offline=True)
        paths.extend(DERIVED / name for name in DERIVED_FILES
                     if not (REPO / DERIVED / name).exists()
                     or sha256(stage / DERIVED / name) != sha256(REPO / DERIVED / name))
        paths.extend(stage_appraisal_correction(stage, candidates))
    with validate_source(BadZipFile, DecompressionError, struct.error):
        release = build_release(stage / RAW, through)
        rollup_manifest, rollup_payloads, catalog = build_rollups(stage / RAW, through)
    paths.extend(stage_release(stage, PUBLISHED, previous, release))
    paths.extend(stage_release(stage, ROLLUPS, read_json(REPO / ROLLUPS / "current.json"),
                               (rollup_manifest, rollup_payloads), catalog=catalog))
    if through in candidates:
        directory = REPO / STATION_DIRECTORY
        station_directory = read_json(directory / "current.json")
        previous_station_land_areas = read_station_land_areas(REPO / STATION_LAND_AREAS, previous_context,
                                                             station_directory)
        with validate_source(BadZipFile, DecompressionError, struct.error):
            point_release = build_land_points(stage / RAW)
        paths.extend(stage_land_snapshot(stage, previous_points, point_release))
        with validate_source(BadZipFile, DecompressionError, struct.error):
            station_context = build_land_station_context(stage / LAND_POINTS, REPO / STATION_RAW)
            station_land_areas = build_station_land_areas(*station_context, station_directory,
                                                         (directory / "index.json").read_bytes())
        paths.extend(stage_land_snapshot(stage, previous_context, station_context,
                                         directory=LAND_STATION_CONTEXT, date_key="landAsOf"))
        paths.extend(stage_station_land_areas(stage, previous_station_land_areas, station_land_areas))
    return paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True, help="JSON emitted by the official source check")
    parser.add_argument("--expected-revision", help="Revision emitted by the separate source-check step")
    parser.add_argument("--patch", type=Path, required=True, help="New output path outside the checkout")
    args = parser.parse_args()
    try:
        prepare_update(args)
    except (OSError, KeyError, TypeError, ValueError, CalledProcessError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


def prepare_update(args):
    patch = args.patch.resolve()
    if patch.is_relative_to(REPO) or patch.exists():
        raise ValueError("The patch path must be outside the checkout and must not already exist")
    if git("status", "--porcelain=v1", "-z", "--untracked-files=all"):
        raise ValueError("A clean checkout is required")
    plan = read_json(args.plan)
    validate_plan(plan)
    if args.expected_revision is not None and args.expected_revision != plan["revision"]:
        raise ValueError("The plan revision differs from the source-check output")
    if not plan["candidates"]:
        print("No nationwide L01 candidates to prepare.")
        return
    with TemporaryDirectory(dir=REPO.parent) as temp:
        stage = Path(temp)
        paths = prepare(plan, stage)
        if not paths:
            print("The land-price archive and source records are current.")
            return
        env = {**os.environ, "GIT_INDEX_FILE": str(stage / "index"), "GIT_WORK_TREE": str(stage)}
        git("read-tree", "HEAD", env=env)
        # The staging directory contains many pinned archive inputs. Stage only explicit outputs.
        args_for_git = list(map(str, paths))
        run(["git", "add", "--", *args_for_git], cwd=REPO, env=env, check=True)
        diff = git("diff", "--cached", "--binary", "--full-index", "--no-renames", "--",
                   *args_for_git, env=env)
        if not diff:
            print("The land-price archive and source records are current.")
            return
        patch.parent.mkdir(parents=True, exist_ok=True)
        with patch.open("xb") as output:
            output.write(diff)
    print(f"Wrote land-price update patch to {patch}")


if __name__ == "__main__":
    main()
