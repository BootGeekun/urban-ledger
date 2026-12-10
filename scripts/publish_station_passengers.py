#!/usr/bin/env python3
"""Publish verified station passenger profiles from a pinned nationwide S12 archive."""

import argparse
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile

from publish_land_prices import package_area_release
from publish_retail_rent import write_flat


DATA = Path(__file__).resolve().parents[1] / "data"
DATASET = "station-passengers"
LICENSE = "https://creativecommons.org/licenses/by/4.0/"
YEARS = list(range(2011, 2025))
MISSING_AVAILABILITY = {2: "no_data", 3: "not_public", 4: "no_station"}
IDENTITY = {
    "stationName": "S12_001", "stationCode": "S12_001c", "groupCode": "S12_001g",
    "operator": "S12_002", "line": "S12_003",
}


def read_station_features(raw_dir, manifest):
    years = manifest["years"]
    if (not years or type(years[-1]) is not int or not YEARS[-1] <= years[-1] <= 9998
            or years != list(range(YEARS[0], years[-1] + 1))):
        raise ValueError("Expected consecutive S12 reporting years from 2011")
    year = years[-1]
    stem = f"S12-{(year + 1) % 100:02d}"
    archive_name = f"{stem}_GML.zip"
    archive_url = f"https://nlftp.mlit.go.jp/ksj/gml/data/S12/{stem}/{archive_name}"
    source_url = f"https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-S12-{year}.html"
    if (manifest["archive"] != archive_name or manifest["archiveSource"] != archive_url
            or manifest["source"] != source_url
            or manifest["specification"] != "https://nlftp.mlit.go.jp/ksj/gml/product_spec/KS-PS-S12-v3_3.pdf"):
        raise ValueError(f"Unexpected S12 {year} release metadata")
    data = (raw_dir / archive_name).read_bytes()
    if len(data) != manifest["archiveBytes"] or sha256(data).hexdigest() != manifest["archiveSha256"]:
        raise ValueError(f"{archive_name}: size or SHA-256 differs from the source manifest")
    member = f"{stem}_GML/UTF-8/{stem}_NumberOfPassengers.geojson"
    with ZipFile(BytesIO(data)) as archive:
        if archive.namelist().count(member) != 1:
            raise ValueError("Expected one UTF-8 S12 GeoJSON member")
        geojson = json.loads(archive.read(member))
    if geojson["type"] != "FeatureCollection" or geojson["crs"]["properties"]["name"] != "urn:ogc:def:crs:EPSG::6668":
        raise ValueError("Unexpected S12 geometry or CRS")
    features = geojson["features"]
    if any(feature["geometry"]["type"] != "LineString" for feature in features):
        raise ValueError("Unexpected S12 geometry type")
    return features


def read_archive(raw_dir, manifest):
    return [feature["properties"] for feature in read_station_features(raw_dir, manifest)]


def coverage(rows):
    codes = Counter(row["S12_001c"] for row in rows)
    groups = {row["S12_001g"] for row in rows} - {None}
    missing = codes.pop(None, 0)
    valid_code = re.compile(r"[0-9]{6}").fullmatch
    if (any(not valid_code(code) for code in codes.keys() | groups) or not groups.issubset(codes)
            or any((row["S12_001c"] is None) != (row["S12_001g"] is None) for row in rows)):
        raise ValueError("Unexpected geographic identifiers in the archived S12 data")
    return {"featureCount": len(rows), "stationCodeCount": len(codes), "groupCodeCount": len(groups),
            "uncodedFeatureCount": missing, "repeatedStationCodeCount": sum(count > 1 for count in codes.values())}


def year_fields(row, year):
    offset = 6 + 4 * (year - YEARS[0])
    return tuple(row[f"S12_{offset + index:03d}"] for index in range(4))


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


def source_year(row, year):
    duplicate, availability, note, passengers = year_fields(row, year)
    if (type(duplicate) is not int or duplicate not in (1, 2, 3) or type(availability) is not int
            or availability not in (1, 2, 3, 4) or (note is not None and not isinstance(note, str))
            or (passengers is not None and (type(passengers) is not int or not 0 <= passengers <= 2**53 - 1))):
        raise ValueError(f"{year}: unexpected station passenger fields")
    if not (duplicate == 1 and availability == 1):
        if passengers not in (0, None):
            raise ValueError(f"{year}: unpublished or non-representative row has a nonzero passenger count")
        passengers = None
    elif passengers is None:
        raise ValueError(f"{year}: published station passenger count is missing")
    return {"year": year, "duplicateCode": duplicate, "availabilityCode": availability,
            "passengersPerDay": passengers, "note": note}


def station_profile(rows, station, years=YEARS):
    selected = [row for row in rows if all(row[field] == station[key] for key, field in IDENTITY.items())]
    if len(selected) != station["sourceFeatureCount"]:
        raise ValueError(f"{station['stationName']}: unexpected number of matching source features")
    annual = []
    for year in years:
        observations = [source_year(row, year) for row in selected]
        representatives = [observation for observation in observations if observation["duplicateCode"] == 1]
        if len(representatives) != 1:
            raise ValueError(f"{station['stationName']} {year}: expected one representative source feature")
        annual.append(representatives[0])
    return {key: station[key] for key in (*IDENTITY, "stationSource")} | {"annual": annual}


def build_release(raw_dir, *, manifest=None, features=None):
    if manifest is None:
        manifest = json.loads((raw_dir / "manifest.json").read_bytes())
    if features is None:
        features = read_station_features(raw_dir, manifest)
    rows = [feature["properties"] for feature in features]
    if coverage(rows) != manifest["archiveCoverage"]:
        raise ValueError("S12 original coverage differs from the pinned source manifest")
    stations = manifest["stations"]
    if {item["areaCode"] for item in stations} != {"01202", "27144"} or len(stations) != 2:
        raise ValueError("Expected the two verified pilot station profiles")
    areas = {station["areaCode"]: {"areaCode": station["areaCode"], "stations": [station_profile(rows, station, manifest["years"])]}
             for station in stations}
    index = {key: value for key, value in manifest.items() if key != "stations"}
    index["through"] = manifest["years"][-1]
    return package_area_release(index, areas)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=DATA / "raw" / DATASET)
    parser.add_argument("--output", type=Path, default=DATA / "published" / DATASET)
    args = parser.parse_args()
    try:
        manifest, payloads = build_release(args.raw)
        write_flat(args.output, manifest, payloads)
    except (OSError, ValueError, KeyError, BadZipFile) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    print(f"{manifest['years'][0]}–{manifest['through']}: {len(payloads)} station profiles (version {manifest['version']})")


if __name__ == "__main__":
    main()
