#!/usr/bin/env python3
"""Publish nearby S12 series for the current MLIT land-price standard sites."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import cos, floor, hypot, radians
from pathlib import Path
import re

from publish_land_prices import package_area_release
from publish_retail_rent import flat_area_files, json_bytes, write_flat
from publish_station_passengers import IDENTITY, coverage, read_station_features, year_fields


DATA = Path(__file__).resolve().parents[1] / "data"
PUBLISHED = Path("data/published/land-station-context")
STATION_RAW = Path("data/raw/station-passengers")
RADIUS_M = 1000
EARTH_RADIUS_M = 6_371_008.8
CELLS_PER_DEGREE = 20
MISSING_AVAILABILITY = {2: "no_data", 3: "not_public", 4: "no_station"}
LICENSE = "https://creativecommons.org/licenses/by/4.0/"
AREA_CODE = re.compile(r"[0-9]{5}")
POINT_KEY = re.compile(r"[0-9]{3}-[0-9]{3}")


def reference_record(year, duplicate=None, availability=None, note=None, passengers=None, reason=None):
    return {
        "year": year, "duplicateCode": duplicate, "availabilityCode": availability,
        "note": note, "passengersPerDay": passengers, "missingReason": reason,
    }


def station_observation(rows, year):
    fields = [year_fields(row, year) for row in rows]
    if any(type(duplicate) is not int or type(availability) is not int
           or (note is not None and not isinstance(note, str))
           for duplicate, availability, note, _ in fields):
        return reference_record(year, reason="source_inconsistent")
    representative = [field for field in fields if field[0] == 1]
    if len(representative) > 1:
        return reference_record(year, duplicate=1, reason="multiple_representatives")
    if representative:
        duplicate, availability, note, passengers = representative[0]
        if availability == 1 and type(passengers) is int and 0 <= passengers <= 2**53 - 1:
            return reference_record(year, duplicate, availability, note, passengers)
        reason = MISSING_AVAILABILITY.get(availability) if passengers in (None, 0) else None
        return reference_record(year, duplicate, availability, note, reason=reason or "source_inconsistent")

    markers = {(duplicate, availability, note) for duplicate, availability, note, _ in fields}
    if len(markers) == 1:
        duplicate, availability, note = next(iter(markers))
        if any(passengers not in (None, 0) for _, _, _, passengers in fields):
            return reference_record(year, duplicate, availability, note, reason="source_inconsistent")
        if duplicate == 2 and availability in (1, 2, 3):
            return reference_record(year, duplicate, availability, note, reason="other_line")
        if (duplicate, availability) == (3, 4):
            return reference_record(year, duplicate, availability, note, reason="no_station")
        if (duplicate, availability) == (0, 0):
            return reference_record(year, duplicate, availability, note, reason="source_undefined")
    return reference_record(year, reason="source_inconsistent")


def coordinate_pair(coordinates):
    # Both source editions cover Japan. This bound also keeps the metric valid for grid searches.
    if (len(coordinates) != 2 or any(type(value) not in (int, float) for value in coordinates)
            or not 120 <= coordinates[0] <= 155 or not 20 <= coordinates[1] <= 50):
        raise ValueError("Unexpected coordinate in Japanese land or rail data")
    return coordinates


def grid_position(value):
    return floor(value * CELLS_PER_DEGREE)


def index_stations(features, manifest):
    rows = [feature["properties"] for feature in features]
    original_coverage = coverage(rows)
    if original_coverage != manifest["archiveCoverage"]:
        raise ValueError("S12 archive coverage differs from its pinned source manifest")
    station_features = defaultdict(list)
    identities = {}
    shapes = []
    cells = defaultdict(set)
    uncoded_published = 0
    years = manifest["years"]
    latest_year = years[-1]
    for i, (row, feature) in enumerate(zip(rows, features)):
        shape = [coordinate_pair(coordinates) for coordinates in feature["geometry"]["coordinates"]]
        if len(shape) < 2:
            raise ValueError("Expected an S12 line with at least two positions")
        xs, ys = zip(*shape)
        if max(xs) - min(xs) > 1 or max(ys) - min(ys) > 1:
            raise ValueError("Unexpected bounds for an S12 station line")
        for x in range(grid_position(min(xs)), grid_position(max(xs)) + 1):
            for y in range(grid_position(min(ys)), grid_position(max(ys)) + 1):
                cells[x, y].add(i)
        shapes.append(shape)

        identity = {key: row[field] for key, field in IDENTITY.items()}
        code = identity.pop("stationCode")
        if code is None:
            uncoded_published += station_observation([row], latest_year)["passengersPerDay"] is not None
            continue
        if not all(isinstance(label, str) and label.strip() for label in identity.values()):
            raise ValueError(f"{code}: incomplete S12 station, operator or line identity")
        if identities.setdefault(code, identity) != identity:
            raise ValueError(f"{code}: S12 station code has more than one identity in the source edition")
        station_features[code].append(i)

    profiles = {}
    representatives = {}
    latest_exclusions = Counter()
    annual_status = Counter()
    for code, indexes in station_features.items():
        members = [rows[i] for i in indexes]
        latest = station_observation(members, latest_year)
        if latest["passengersPerDay"] is None:
            latest_exclusions[latest["missingReason"]] += 1
            continue
        representative, = (i for i in indexes if year_fields(rows[i], latest_year)[0] == 1)
        representatives[representative] = code
        observations = [station_observation(members, year) for year in years[:-1]] + [latest]
        annual_status.update(row["missingReason"] or "published" for row in observations)
        profiles[code] = {**identities[code], "annual": observations}
    verification = {
        **original_coverage, "uncodedPublishedFeatureCount": uncoded_published,
        "currentPublishedSeriesCount": len(profiles), "currentExcludedStationCodes": dict(latest_exclusions),
        "currentPublishedZeroCount": sum(profile["annual"][-1]["passengersPerDay"] == 0 for profile in profiles.values()),
        "annualStatusCounts": dict(annual_status),
    }
    return shapes, cells, profiles, representatives, verification


def distance_to_line(shape, lon, lat, longitude_m, latitude_m):
    positions = [((x - lon) * longitude_m, (y - lat) * latitude_m) for x, y in shape]
    nearest = hypot(*positions[0])
    for (ax, ay), (bx, by) in zip(positions, positions[1:]):
        dx, dy = bx - ax, by - ay
        square = dx * dx + dy * dy
        fraction = min(1, max(0, -(ax * dx + ay * dy) / square)) if square else 0
        nearest = min(nearest, hypot(ax + fraction * dx, ay + fraction * dy))
    return nearest


def nearby_features(coordinates, shapes, cells):
    lon, lat = coordinate_pair(coordinates)
    latitude_m = radians(1) * EARTH_RADIUS_M
    longitude_m = latitude_m * cos(radians(lat))
    radius_x = RADIUS_M / longitude_m
    radius_y = RADIUS_M / latitude_m
    possible = set()
    for x in range(grid_position(lon - radius_x), grid_position(lon + radius_x) + 1):
        for y in range(grid_position(lat - radius_y), grid_position(lat + radius_y) + 1):
            possible.update(cells.get((x, y), ()))
    return [(distance, i) for i in possible
            if (distance := distance_to_line(shapes[i], lon, lat, longitude_m, latitude_m)) <= RADIUS_M]


def land_manifest(land_dir):
    manifest = json.loads((land_dir / "current.json").read_bytes())
    version = manifest["version"]
    version_fields = {key: value for key, value in manifest.items() if key not in ("version", "areas")}
    if (manifest["dataset"] != "land-points" or sha256(json_bytes(version_fields)).hexdigest() != version
            or set(manifest["areas"]) != set(manifest["sha256"])
            or flat_area_files(land_dir) != {Path("areas") / f"{code}.json" for code in manifest["areas"]}):
        raise ValueError("Land-point publication manifest and shards do not match")
    for code, path in manifest["areas"].items():
        if not AREA_CODE.fullmatch(code) or path != f"versions/{version}/{code}.json":
            raise ValueError(f"Unexpected land-point publication path for {code}")
    return manifest


def build_release(land_dir, raw_dir):
    land = land_manifest(land_dir)
    station = json.loads((raw_dir / "manifest.json").read_bytes())
    if land["license"]["url"] != LICENSE or station["license"] != LICENSE:
        raise ValueError("The L01 and S12 companion requires the reviewed CC BY 4.0 source terms")
    if station["unit"] != "人/日":
        raise ValueError("The S12 indicator must be passengers per day")
    features = read_station_features(raw_dir, station)
    shapes, cells, profiles, representatives, verification = index_stations(features, station)

    areas = {}
    result_counts = Counter()
    for code, expected_hash in land["sha256"].items():
        raw = (land_dir / "areas" / f"{code}.json").read_bytes()
        if sha256(raw).hexdigest() != expected_hash:
            raise ValueError(f"Land-point publication shard checksum mismatch for {code}")
        shard = json.loads(raw)
        if shard["areaCode"] != code or shard["asOf"] != land["asOf"]:
            raise ValueError(f"Unexpected land-point code or date for {code}")
        points = {}
        area_series = {}
        for point in shard["points"]:
            key = f"{point['useCode']}-{point['pointNumber']}"
            if not POINT_KEY.fullmatch(key) or key in points:
                raise ValueError(f"{code}: invalid or repeated land-point key {key}")
            nearby = nearby_features(point["coordinates"], shapes, cells)
            ranked = sorted((distance, representatives[i]) for distance, i in nearby if i in representatives)
            candidates = []
            for distance, station_code in ranked:
                area_series[station_code] = profiles[station_code]
                candidates.append({"stationCode": station_code, "straightLineDistanceM": round(distance)})
            points[key] = {"nearbyGeometryCount": len(nearby), "candidates": candidates}
            result_counts["pointsWithGeometry"] += bool(nearby)
            result_counts["pointsWithCandidate"] += bool(candidates)
            result_counts["candidateLinks"] += len(candidates)
        result_counts["pointCount"] += len(points)
        result_counts["areasWithCandidate"] += bool(area_series)
        areas[code] = {"areaCode": code, "points": points, "profiles": area_series}
    if result_counts["pointCount"] != land["pointCount"]:
        raise ValueError("Land-point publication count does not match the companion")

    index = {
        "dataset": "land-station-context",
        "unit": station["unit"], "through": station["years"][-1], "years": station["years"],
        "source": station["source"], "archiveSource": station["archiveSource"],
        "archiveSha256": station["archiveSha256"], "license": LICENSE,
        "landPointsVersion": land["version"], "landAsOf": land["asOf"],
        "landSource": land["source"], "landArchiveSha256": land["archiveSha256"],
        "radiusM": RADIUS_M,
        "credit": "国土交通省「国土数値情報（地価公示データ、駅別乗降客数）」をもとに街模様が加工",
        "methods": {
            "distance": "最新の地価公示の標準地点から、駅別乗降客数データの駅を表す線形地物までの直線での概算距離。道路距離とは異なる。",
            "geometry": "近傍地物数には同じ駅の複数の線形、過去の線形、駅コードがない線形を含む。実際の営業状況は原資料で別途確認する。",
            "selection": "半径1,000 m以内の線形のうち、駅・グループコード・事業者・路線を特定でき、最新収録年度に当該路線駅の公表値がある代表行が一意の系列を掲載。",
            "annual": "同一系列の年度ごとの原本フラグを確認する。データなし、非公開、駅なし、他路線駅に記載、判断できない原本値は理由とともに空欄とする。",
            "scope": "地価は地価公示の基準日時点、乗降客数は駅別乗降客数の各収録年度。事業者・路線ごとの系列を掲載し、原注を保持する。",
        },
        "verification": {**verification, **result_counts},
    }
    return package_area_release(index, areas)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--land", type=Path, default=DATA / "published/land-points")
    parser.add_argument("--output", type=Path, default=DATA.parent / PUBLISHED)
    args = parser.parse_args()
    manifest, payloads = build_release(args.land, DATA.parent / STATION_RAW)
    write_flat(args.output, manifest, payloads)
    print(f"{manifest['landAsOf']} / FY{manifest['through']}: "
          f"{manifest['verification']['pointCount']} points in {len(payloads)} areas (version {manifest['version']})")


if __name__ == "__main__":
    main()
