#!/usr/bin/env python3
"""Publish regional counts and nearest distances from land-station-context."""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re

from publish_retail_rent import flat_area_files, json_bytes
from publish_station_directory import DATA, PUBLISHED as DIRECTORY, write_release
from source_update_errors import LocalUpdateError


DATASET = "station-land-areas"
PUBLISHED = Path("data/published") / DATASET
CONTEXT = Path("data/published/land-station-context")
AREA_CODE = re.compile(r"[0-9]{5}")
STATION_CODE = re.compile(r"[0-9]{6}")
PREFIX = re.compile(r"[0-9]{4}")
CURRENT = Path("current.json")
INDEX = Path("index.json")


def source_pins(context, directory):
    return {
        "through": context["through"],
        "landAsOf": context["landAsOf"],
        "radiusM": context["radiusM"],
        "stationArchiveSha256": context["archiveSha256"],
        "stationDirectoryVersion": directory["version"],
        "landPointsVersion": context["landPointsVersion"],
        "landStationContextVersion": context["version"],
    }


def build_release(context, payloads, directory, index):
    version = context["version"]
    hashes = context["sha256"]
    fields = {key: value for key, value in context.items() if key not in ("version", "areas")}
    if (context["dataset"] != "land-station-context" or sha256(json_bytes(fields)).hexdigest() != version
            or payloads.keys() != hashes.keys() or context["areas"].keys() != hashes.keys()):
        raise ValueError("The land-station-context manifest and areas do not match")
    directory_fields = {key: value for key, value in directory.items() if key != "version"}
    if (directory["dataset"] != "station-directory" or directory["schemaVersion"] != 1
            or sha256(json_bytes(directory_fields)).hexdigest() != directory["version"]
            or directory["index"] != {"path": INDEX.as_posix(), "sha256": sha256(index).hexdigest()}
            or directory["archiveSha256"] != context["archiveSha256"] or directory["through"] != context["through"]):
        raise ValueError("The station-directory manifest and index must match the S12 edition in land-station-context")

    search = json.loads(index)
    station_statuses = {}
    for code, _, _, _, _, status_id in search["stations"]:
        if type(code) is not int or not 0 <= code <= 999999 or type(status_id) is not int:
            raise ValueError("Unexpected station code or status in the station-directory index")
        station_code = f"{code:06d}"
        if station_code in station_statuses or not 0 <= status_id < len(search["statuses"]):
            raise ValueError(f"Invalid or repeated station in the station-directory index: {station_code}")
        station_statuses[station_code] = search["statuses"][status_id]
    if len(station_statuses) != directory["verification"]["stationCodeCount"]:
        raise ValueError("The station count differs from the station-directory manifest")

    stations = defaultdict(list)
    candidate_links = 0
    for area_code, raw in payloads.items():
        if (not AREA_CODE.fullmatch(area_code)
                or context["areas"][area_code] != f"versions/{version}/{area_code}.json"
                or sha256(raw).hexdigest() != hashes[area_code]):
            raise ValueError(f"Invalid land-station-context path or checksum for {area_code}")
        shard = json.loads(raw)
        if shard["areaCode"] != area_code:
            raise ValueError(f"Unexpected land-station-context area code for {area_code}")
        distances = defaultdict(list)
        for point in shard["points"].values():
            seen = set()
            for row in point["candidates"]:
                station_code = row["stationCode"]
                distance = row["straightLineDistanceM"]
                if (not STATION_CODE.fullmatch(station_code) or station_code in seen
                        or station_statuses.get(station_code) != "published"
                        or type(distance) is not int or not 0 <= distance <= context["radiusM"]):
                    raise ValueError(f"Invalid or repeated station candidate for {area_code}: {station_code}")
                seen.add(station_code)
                distances[station_code].append(distance)
        for station_code, values in distances.items():
            stations[station_code].append({"areaCode": area_code, "pointCount": len(values),
                                           "nearestDistanceM": min(values)})
            candidate_links += len(values)
    if candidate_links != context["verification"]["candidateLinks"]:
        raise ValueError("The number of standard-site links differs from land-station-context")

    shards = defaultdict(dict)
    for code in station_statuses:
        shards[code[:4]][code] = sorted(stations.get(code, ()),
                                       key=lambda area: (area["nearestDistanceM"], area["areaCode"]))
    files = {Path(f"shards/{prefix}.json"): json_bytes(shard) for prefix, shard in shards.items()}
    manifest = {
        "dataset": DATASET,
        "schemaVersion": 1,
        **source_pins(context, directory),
        **{key: context[key] for key in ("source", "landSource", "archiveSource", "landArchiveSha256", "license", "credit")},
        "shards": {path.stem: {"path": path.as_posix(), "sha256": sha256(raw).hexdigest()}
                   for path, raw in files.items()},
        "verification": {"stationCount": len(station_statuses), "stationsWithNearbyPoints": len(stations),
                         "candidateLinks": candidate_links,
                         "multipleAreaStationCount": sum(len(areas) > 1 for areas in stations.values())},
        "methods": {
            "coverage": "地価公示の基準日時点の標準地と、S12の最新収録年度に公表値を一意に対応付けられる駅・事業者・路線の代表線形を対象とする。",
            "distance": "land-station-context に収録した、標準地からS12代表線形までの半径内の概算直線距離を使う。",
            "area": "地域コードは標準地の所在地域を示す。駅の所在地は推定しない。同じ駅コードの地域を、最短概算距離、地域コードの順に並べる。",
        },
    }
    manifest["version"] = sha256(json_bytes(manifest)).hexdigest()
    files[CURRENT] = json_bytes(manifest)
    return files


def read_release(target, context, directory):
    current = (target / CURRENT).read_bytes()
    manifest = json.loads(current)
    version = manifest.pop("version")
    descriptors = manifest["shards"]
    if (manifest["dataset"] != DATASET or manifest["schemaVersion"] != 1
            or sha256(json_bytes(manifest)).hexdigest() != version
            or any(manifest[key] != value for key, value in source_pins(context, directory).items())
            or any(not PREFIX.fullmatch(prefix) for prefix in descriptors)
            or {path.stem for path in (target / "shards").glob("*.json")} != descriptors.keys()):
        raise LocalUpdateError("The previous station-land-areas release is inconsistent or out-of-date")
    previous = {CURRENT: current}
    for prefix, descriptor in descriptors.items():
        path = Path(f"shards/{prefix}.json")
        raw = (target / path).read_bytes()
        if descriptor != {"path": path.as_posix(), "sha256": sha256(raw).hexdigest()}:
            raise LocalUpdateError(f"Invalid previous station-land-areas path or checksum for {prefix}")
        previous[path] = raw
    return previous


def stage_release(stage, previous, files):
    paths = []
    for path in sorted(previous.keys() | files.keys()):
        raw = files.get(path)
        if raw == previous.get(path):
            continue
        destination = PUBLISHED / path
        if raw is not None:
            (stage / destination).parent.mkdir(parents=True, exist_ok=True)
            (stage / destination).write_bytes(raw)
        paths.append(destination)
    return paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", type=Path, default=DATA.parent / CONTEXT)
    parser.add_argument("--directory", type=Path, default=DATA.parent / DIRECTORY)
    parser.add_argument("--output", type=Path, default=DATA.parent / PUBLISHED)
    args = parser.parse_args()
    context = json.loads((args.context / CURRENT).read_bytes())
    paths = flat_area_files(args.context)
    directory = json.loads((args.directory / CURRENT).read_bytes())
    files = build_release(context, {path.stem: (args.context / path).read_bytes() for path in paths},
                          directory, (args.directory / INDEX).read_bytes())
    write_release(args.output, files)
    manifest = json.loads(files[CURRENT])
    print(f"{manifest['landAsOf']} / FY{manifest['through']}: "
          f"{manifest['verification']['stationCount']} station series (version {manifest['version']})")


if __name__ == "__main__":
    main()
