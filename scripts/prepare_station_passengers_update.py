"""Prepare one manually reviewed S12 observation or publication update."""

import argparse
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from subprocess import CalledProcessError, check_output, run
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
from zlib import error as DecompressionError

from check_station_passengers_update import NEWS, OBSERVATION, archive_url, catalog_url, check, revision_for, stem
from ingest_land_prices import sha256 as file_sha256
from prepare_land_prices_update import check_station_context_pins, download
from publish_land_points import PUBLISHED as LAND_POINTS
from publish_land_station_context import PUBLISHED as STATION_CONTEXT, STATION_RAW, build_release as build_context
from publish_retail_rent import flat_area_files, flat_files, json_bytes
from publish_station_directory import PUBLISHED as STATION_DIRECTORY, build_release as build_directory
from publish_station_land_areas import (
    PUBLISHED as STATION_LAND_AREAS, build_release as build_station_land_areas,
    read_release as read_station_land_areas, stage_release as stage_station_land_areas,
)
from publish_station_passengers import DATASET, coverage, read_station_features, year_fields, build_release as build_stations
from source_update_errors import LocalUpdateError, RetrySource, TRANSPORT_ERRORS, fail, source_transport, validate_source


REPO = Path(__file__).resolve().parents[1]
STATIONS = Path("data/published") / DATASET


def read_json(path):
    return json.loads(path.read_bytes())


def metadata_date(path, year):
    base = stem(year)
    metadata = f"{base}_GML/KS-META-{base}.xml"
    with ZipFile(path) as archive:
        entries = archive.infolist()
        valid_path = rf"{re.escape(base)}_GML/(?:UTF-8/|Shift-JIS/)?[A-Za-z0-9_.-]*"
        if (len({entry.filename for entry in entries}) != len(entries)
                or sum(entry.file_size for entry in entries) > 400 * 1024 * 1024
                or any(not re.fullmatch(valid_path, item.filename) or item.filename.rsplit("/", 1)[-1] in {".", ".."}
                       for item in entries)
                or archive.getinfo(metadata).file_size > 1024 * 1024
                or f"{base}_GML/KsjAppSchema-S12-v3_3.xsd" not in archive.namelist()):
            raise ValueError(f"S12 FY{year}: unexpected archive paths, size or schema")
        if corrupt := archive.testzip():
            raise ValueError(f"S12 FY{year}: invalid ZIP member checksum for {corrupt}")
        text = archive.read(metadata).decode("cp932")
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError(f"S12 FY{year}: unexpected metadata declaration")
    xml = ElementTree.fromstring(text)
    title = xml.findtext(".//{*}MD_DataIdentification/{*}citation/{*}title", "")
    spec = {name.text for name in xml.findall(".//{*}title") if name.text and "製品仕様書" in name.text}
    stamp = date.fromisoformat(xml.findtext(".//{*}MD_DataIdentification/{*}citation/{*}date/{*}date", ""))
    if ("駅別乗降客数" not in title or base not in title or stamp.year <= year
            or not spec or any("第3.3版" not in name for name in spec)):
        raise ValueError(f"S12 FY{year}: official archive title, metadata date or specification differs")
    return stamp.isoformat()


def check_gml(path, base, features, years):
    ksj = "{http://nlftp.mlit.go.jp/ksj/schemas/ksj-app}"
    gml = "{http://www.opengis.net/gml/3.2}"
    xlink = "{http://www.w3.org/1999/xlink}"
    with ZipFile(path) as archive:
        raw = archive.read(f"{base}_GML/UTF-8/{base}.xml")
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ValueError("Unexpected declaration in the S12 GML archive")
    document = ElementTree.fromstring(raw)
    sites = document.findall(ksj + "TheNumberofTheStationPassengersGettingonandoff")
    curves = {curve.attrib[gml + "id"]: curve for curve in document.findall(gml + "Curve")}
    if len(sites) != len(features) or len(curves) != len(features):
        raise ValueError("S12 GML and GeoJSON station counts differ")
    identity_fields = (("stationCode", "001c"), ("groupCode", "001g"), ("stationName", "001"),
                       ("administrationCompany", "002"), ("routeName", "003"))
    annual_fields = ("duplicate", "dataEorN", "remarks", "passengers")
    for site, feature in zip(sites, features):
        row = feature["properties"]
        if any(site.findtext(ksj + key) != (row[f"S12_{field}"] or "") for key, field in identity_fields):
            raise ValueError("S12 GML and GeoJSON station identities differ")
        curve_id = site.find(ksj + "station").attrib[xlink + "href"].removeprefix("#")
        curve = curves[curve_id].findtext(f".//{gml}posList", "")
        positions = [float(value) for value in curve.split()]
        line = [[lon, lat] for lat, lon in zip(positions[::2], positions[1::2], strict=True)]
        if line != feature["geometry"]["coordinates"]:
            raise ValueError(f"S12 GML and GeoJSON station line differs for {curve_id}")
        for year in years:
            values = tuple(None if field is None else str(field) for field in year_fields(row, year))
            official = tuple(site.findtext(f"{ksj}{field}{year}") for field in annual_fields)
            if official != values:
                raise ValueError(f"S12 GML and GeoJSON yearly values differ for {curve_id}, FY{year}")


def inspect_archive(path, candidate, previous):
    year = candidate["year"]
    entry = {
        **previous, "archive": path.name, "archiveSource": archive_url(year), "source": catalog_url(year),
        "years": list(range(2011, year + 1)), "archiveBytes": path.stat().st_size, "archiveSha256": file_sha256(path),
        "releasedOn": candidate["releasedOn"], "releaseNotice": NEWS, "metadataDate": metadata_date(path, year),
        "title": f"国土数値情報 駅別乗降客数（{year}年度版）",
        "credit": f"国土交通省「国土数値情報（駅別乗降客数）{year}年度版」をもとに街模様が加工",
    }
    features = read_station_features(path.parent, entry)
    rows = [feature["properties"] for feature in features]
    columns = {f"S12_{number:03d}" for number in range(1, 6 + 4 * len(entry["years"]))} | {"S12_001c", "S12_001g"}
    if not 8000 <= len(rows) <= 15000 or any(row.keys() != columns for row in rows):
        raise ValueError(f"S12 FY{year}: changed nationwide extent or fields require manual review")
    check_gml(path, stem(year), features, entry["years"])
    entry["archiveCoverage"] = coverage(rows)
    return entry, features


def retain_previous(stage, active, path):
    year = active["years"][-1]
    parent = STATION_RAW / "revisions" / str(year) / active["archiveSha256"]
    copies = {parent / active["archive"]: path, parent / "manifest.json": json_bytes(active)}
    paths = []
    for target, content in copies.items():
        original = REPO / target
        if original.exists():
            expected = active["archiveSha256"] if isinstance(content, Path) else sha256(content).hexdigest()
            if file_sha256(original) != expected:
                raise LocalUpdateError(f"Retained S12 revision differs from its original at {target}")
            continue
        actual = stage / target
        actual.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, Path):
            actual.hardlink_to(content)
        else:
            actual.write_bytes(content)
        paths.append(target)
    return paths


def stage_publication(stage, directory, publication):
    previous = read_json(REPO / directory / "current.json")
    manifest, payloads = publication
    if flat_area_files(REPO / directory) != {Path("areas") / f"{code}.json" for code in payloads}:
        raise LocalUpdateError(f"The S12 update expected the same areas in {directory}")
    if set(previous["sha256"]) != set(payloads):
        raise LocalUpdateError(f"The previous release has inconsistent areas in {directory}")
    paths = []
    for path, data in flat_files(manifest, payloads).items():
        before = (REPO / directory / path).read_bytes()
        if path.parent == Path("areas") and sha256(before).hexdigest() != previous["sha256"][path.stem]:
            raise LocalUpdateError(f"The previous release checksum differs in {directory / path}")
        if before != data:
            target = stage / directory / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            paths.append(directory / path)
    return paths


def stage_directory(stage, publication):
    target = REPO / STATION_DIRECTORY
    current_path = Path("current.json")
    current = (target / current_path).read_bytes()
    previous = json.loads(current)
    version = previous.pop("version")
    descriptors = {"index.json": previous["index"], **{
        f"shards/{prefix}.json": descriptor for prefix, descriptor in previous["shards"].items()
    }}
    if (previous["dataset"] != "station-directory" or previous["schemaVersion"] != 1
            or sha256(json_bytes(previous)).hexdigest() != version
            or any(not re.fullmatch(r"[0-9]{4}", prefix) for prefix in previous["shards"])
            or {path.relative_to(target).as_posix() for path in (target / "shards").glob("*.json")}
            != descriptors.keys() - {"index.json"}):
        raise LocalUpdateError("The previous S12 station directory manifest is inconsistent")
    previous_files = {current_path: current}
    for name, descriptor in descriptors.items():
        path = Path(name)
        raw = (target / path).read_bytes()
        if descriptor != {"path": name, "sha256": sha256(raw).hexdigest()}:
            raise LocalUpdateError(f"The previous S12 station directory checksum differs for {name}")
        previous_files[path] = raw

    paths = []
    for path in sorted(publication.keys() | previous_files.keys()):
        after = publication.get(path)
        if after == previous_files.get(path):
            continue
        destination = STATION_DIRECTORY / path
        if after is not None:
            (stage / destination).parent.mkdir(parents=True, exist_ok=True)
            (stage / destination).write_bytes(after)
        paths.append(destination)
    return paths


def prepare(plan, stage):
    raw = stage / STATION_RAW
    raw.mkdir(parents=True)
    accepted = read_json(REPO / STATION_RAW / "manifest.json")
    active = accepted
    source_path = REPO / STATION_RAW / active["archive"]
    paths = []
    downloads = [record for record in plan["candidates"] if record["action"] == "download"]
    if downloads and (not source_path.is_file() or file_sha256(source_path) != active["archiveSha256"]):
        raise LocalUpdateError("Restore the pinned S12 archive before preparing another edition")
    for candidate in downloads:
        year = candidate["year"]
        source = f"{stem(year)}_GML.zip"
        with TemporaryDirectory(dir=stage) as temp:
            archive = Path(temp) / source
            download(candidate, archive)
            if active["archive"] == source and file_sha256(archive) == active["archiveSha256"]:
                continue
            with validate_source(BadZipFile, DecompressionError, ElementTree.ParseError, AttributeError):
                next_active, features = inspect_archive(archive, candidate, active)
            paths.extend(retain_previous(stage, active, source_path))
            active = next_active
            source_path = raw / source
            archive.replace(source_path)
            paths.append(STATION_RAW / source)

    if active != accepted:
        previous_context = read_json(REPO / STATION_CONTEXT / "current.json")
        check_station_context_pins(previous_context, read_json(REPO / LAND_POINTS / "current.json"), accepted)
        previous_directory = read_json(REPO / STATION_DIRECTORY / "current.json")
        previous_station_land_areas = read_station_land_areas(REPO / STATION_LAND_AREAS, previous_context,
                                                             previous_directory)
        manifest_path = STATION_RAW / "manifest.json"
        (stage / manifest_path).write_bytes(json_bytes(active))
        paths.append(manifest_path)
        with validate_source(BadZipFile, DecompressionError):
            stations = build_stations(raw, manifest=active, features=features)
            context = build_context(REPO / LAND_POINTS, raw, station=active, features=features)
            directory = build_directory(raw, station=active, features=features)
            station_land_areas = build_station_land_areas(*context, json.loads(directory[Path("current.json")]),
                                                         directory[Path("index.json")])
        paths.extend(stage_publication(stage, STATIONS, stations))
        paths.extend(stage_publication(stage, STATION_CONTEXT, context))
        paths.extend(stage_directory(stage, directory))
        paths.extend(stage_station_land_areas(stage, previous_station_land_areas, station_land_areas))
    observation_path = STATION_RAW / OBSERVATION
    (stage / observation_path).write_bytes(json_bytes({
        "activeArchiveSha256": active["archiveSha256"], "archives": plan["observed"],
    }))
    if (stage / observation_path).read_bytes() != (REPO / observation_path).read_bytes():
        paths.append(observation_path)
    return paths


def prepare_patch(args):
    patch = args.patch.resolve()
    if patch.is_relative_to(REPO) or patch.exists():
        raise ValueError("The new patch path must be outside the checkout")
    if check_output(["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"], cwd=REPO):
        raise ValueError("A clean checkout is required")
    plan = read_json(args.plan)
    revision = plan["revision"]
    if revision != revision_for(plan) or (args.expected_revision is not None and args.expected_revision != revision):
        raise ValueError("S12 plan revision checksum mismatch")
    if not plan["changed"]:
        return
    with source_transport(), TemporaryDirectory(dir=REPO.parent) as temp:
        if check(REPO / STATION_RAW) != plan:
            raise RetrySource("The S12 observation changed before preparing the update")
        stage = Path(temp)
        paths = prepare(plan, stage)
        if check(REPO / STATION_RAW) != plan:
            raise RetrySource("The S12 observation changed while preparing the update")
        if paths:
            env = {**os.environ, "GIT_INDEX_FILE": str(stage / "index"), "GIT_WORK_TREE": str(stage)}
            run(["git", "read-tree", "HEAD"], cwd=REPO, env=env, check=True)
            run(["git", "add", "--", *map(str, paths)], cwd=REPO, env=env, check=True)
            difference = check_output(["git", "diff", "--cached", "--binary", "--full-index", "--no-renames"], cwd=REPO, env=env)
            if difference:
                patch.parent.mkdir(parents=True, exist_ok=True)
                with patch.open("xb") as stream:
                    stream.write(difference)
                print(f"Wrote S12 update patch to {patch}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--expected-revision")
    parser.add_argument("--patch", type=Path, required=True)
    try:
        prepare_patch(parser.parse_args())
    except (OSError, KeyError, TypeError, ValueError, CalledProcessError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


if __name__ == "__main__":
    main()
