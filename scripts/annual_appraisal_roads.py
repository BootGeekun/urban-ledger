"""Prepare the next XCT001 edition against an adopted nationwide L01 release."""

import json
import os
from pathlib import Path
import re
from shutil import copytree
from tempfile import TemporaryDirectory
from zipfile import BadZipFile
from zlib import error as DecompressionError

from fetch_appraisal_roads import api_key, collect
from ingest_land_prices import sha256
from publish_appraisal_roads import (
    DATASET, FIRST_YEAR, build_release, land_dictionary_url, reference_points, report_years,
)
from publish_land_prices import dbf_prices
from publish_retail_rent import verify_flat, write_flat
from source_update_errors import LocalUpdateError, ManualReview, PublicationPending, RetrySource


RAW = Path("data/raw") / DATASET
PUBLISHED = Path("data/published") / DATASET
LAND_RAW = Path("data/raw/land-prices")
LAND_DERIVED = Path("data/derived/land-prices")
API = "XCT001"
DIGEST = re.compile(r"[0-9a-f]{64}")


def read_json(path):
    return json.loads(path.read_bytes())


def adopted_land(repo):
    """Match the adopted L01 archives to the pinned output of their offline ingest."""
    path = repo / LAND_RAW / "manifest.json"
    manifest = read_json(path)
    derived = read_json(repo / LAND_DERIVED / "manifest.json")
    points_sha = derived["outputs"]["points.csv"]["sha256"]
    source_sha = sha256(path)
    if (manifest["dataset_code"] != "L01" or derived["source_manifest_sha256"] != source_sha
            or not DIGEST.fullmatch(points_sha)):
        raise ManualReview("The adopted L01 input and point manifests are inconsistent")

    entries = manifest["archives"]
    years = [entry["year"] for entry in entries]
    if (not years or not all(type(year) is int for year in years) or max(years) > 2100
            or sorted(years) != list(range(FIRST_YEAR, max(years) + 1))):
        raise ManualReview("The adopted L01 archives must contain every edition from 2022")
    expected = []
    for entry in sorted(entries, key=lambda entry: entry["year"]):
        year = entry["year"]
        filename = f"L01-{year % 100:02d}_GML.zip"
        if (entry["file"] != filename or not DIGEST.fullmatch(entry["sha256"])
                or entry["data_dictionary_url"] != land_dictionary_url(year)
                or type(entry["point_count"]) is not int or entry["point_count"] < 47):
            raise ManualReview(f"Unexpected adopted L01 metadata for {year}")
        expected.append((year, filename, entry["sha256"], entry["point_count"]))
    verified = [(entry["year"], entry["input_zip"], entry["input_zip_sha256"], entry["point_count"])
                for entry in derived["yearly_verification"]]
    if verified != expected:
        raise ManualReview("The L01 point inventory is missing an adopted archive edition")
    return {entry["year"]: entry for entry in entries}, source_sha, points_sha


def retained_release(repo):
    years = report_years(repo / RAW)
    release = read_json(repo / PUBLISHED / "current.json")
    if release["dataset"] != DATASET or release["api"] != API or not DIGEST.fullmatch(release["version"]):
        raise ManualReview("The published appraisal index is invalid")
    if (release["reportYears"] != years or release["years"] != [year - 1 for year in years]
            or release["through"] != years[-1] - 1):
        raise ManualReview("A retained appraisal edition is missing from the published index")
    expected = [(year, sha256(repo / RAW / str(year) / "manifest.json")) for year in years]
    verified = [(entry["reportYear"], entry["manifestSha256"]) for entry in release["yearlyVerification"]]
    if verified != expected:
        raise ManualReview("The published appraisal index does not match the retained edition manifests")
    return years[-1], release["version"]


def check(repo: Path):
    """Detect an adopted L01 edition needing XCT001 using only local, public metadata."""
    try:
        last_report, appraisal_version = retained_release(repo)
        land, source_sha, points_sha = adopted_land(repo)
    except ManualReview:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise ManualReview("The local L01 or appraisal publication metadata could not be verified") from None
    latest_land = max(land)
    year = last_report + 1
    if latest_land < last_report:
        raise ManualReview("An archived appraisal edition has no corresponding adopted L01 edition")
    if year > latest_land:
        return None
    if latest_land - year >= 5:
        raise ManualReview(f"XCT001 {year}: missing edition is outside the API's five-year window")
    return {"year": year, "landArchiveSha256": land[year]["sha256"], "landManifestSha256": source_sha,
            "landPointsSha256": points_sha, "appraisalVersion": appraisal_version}


def prepare(repo: Path, stage: Path, candidate: dict):
    """Stage one completely validated year and rebuild all release files."""
    if not candidate or check(repo) != candidate:
        raise RetrySource("The adopted L01 or appraisal release changed after the source check")
    key = api_key(os.environ.get("REINFOLIB_API_KEY", "")).encode("ascii")
    year = candidate["year"]
    land_manifest = repo / LAND_RAW / "manifest.json"
    land_points = repo / LAND_DERIVED / "points.csv"
    try:
        entry = next(entry for entry in read_json(land_manifest)["archives"] if entry["year"] == year)
        if sha256(land_points) != candidate["landPointsSha256"]:
            raise ManualReview("The L01 point CSV failed its adopted output checksum")
        reference = reference_points(year, land_points)
        source_sites = dbf_prices(repo / LAND_RAW / entry["file"], entry)
        if {point for sites in reference.values() for point in sites} != source_sites.keys():
            raise ManualReview(f"XCT001 {year}: the L01 point inventory differs from its adopted archive")
        verify_flat(repo / PUBLISHED, *build_release(repo / RAW, land_points, land_manifest))
    except ManualReview:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, EOFError, StopIteration,
            BadZipFile, DecompressionError):
        raise ManualReview("The retained appraisal series or its adopted L01 inputs could not be verified") from None

    if any((stage / path).exists() for path in (RAW, PUBLISHED)):
        raise ManualReview("The appraisal staging output already exists")
    stage.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="appraisal-", dir=stage) as work, TemporaryDirectory(prefix="xct001-") as cache:
        working = Path(work)
        archived = working / "raw"
        published = working / "published"
        copytree(repo / RAW, archived)
        try:
            collect(year, Path(cache), True, archived / str(year), land=land_points)
            index, payloads = build_release(archived, land_points, land_manifest)
        except (LocalUpdateError, ManualReview, PublicationPending, RetrySource):
            raise
        except (OSError, ValueError, KeyError, TypeError, AttributeError, EOFError, DecompressionError):
            raise ManualReview(f"XCT001 {year}: the new appraisal release could not be verified") from None
        if index["yearlyVerification"][-1]["priced"] == 0:
            raise PublicationPending(f"XCT001 {year}: complete report inventory has no confirmed road prices")
        if any(key in data for data in payloads.values()):
            raise ManualReview(f"XCT001 {year}: unexpected response content")
        write_flat(published, index, payloads)
        if check(repo) != candidate or sha256(land_points) != candidate["landPointsSha256"]:
            raise RetrySource("The adopted L01 or appraisal release changed during preparation")
        for source, target in ((archived, stage / RAW), (published, stage / PUBLISHED)):
            target.parent.mkdir(parents=True, exist_ok=True)
            source.rename(target)
