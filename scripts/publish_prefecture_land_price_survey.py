#!/usr/bin/env python3
"""Publish regional medians and basis sites from a retained national MLIT L02 release."""

import argparse
from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import json
import re
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from ingest_land_prices import point_features, sha256
from publish_land_points import text
from publish_land_prices import package_area_release
from publish_resident_registry import ESTAT, read_pinned_source, summarize
from publish_retail_rent import verify_flat, write_flat


DATA = Path(__file__).resolve().parents[1] / "data"
DATASET = "prefecture-land-price-survey"
RAW = DATA / "raw" / DATASET
PUBLISHED = DATA / "published" / DATASET
REGISTRY = DATA / "raw" / "resident-registry"
SOURCE = "https://nlftp.mlit.go.jp"
TERMS = SOURCE + "/ksj/other/agreement_01.html"
LICENSE = "https://creativecommons.org/licenses/by/4.0/"
SPECIFICATION = SOURCE + "/ksj/gml/product_spec/KS-PS-L02-v5_0.pdf"
USE_LABELS = {"000": "住宅地", "003": "宅地見込地", "005": "商業地", "009": "工業地"}
GEOGRAPHY_TYPES = {"municipality", "designated_city", "designated_city_ward", "special_ward"}
MAX_SHARD_BYTES = 512 * 1024


def reviewed_source(raw_dir):
    entry = json.loads((raw_dir / "manifest.json").read_bytes())
    year = entry["year"]
    if type(year) is not int or not 2026 <= year < 2100:
        raise ValueError("Unexpected L02 survey year")
    date_label = f"{year}-07-01"
    archive_id = f"L02-{year % 100:02}"
    digest = entry["archiveSha256"]
    if (entry["dataset"] != DATASET or entry["schemaVersion"] != 1
            or entry["asOf"] != date_label or entry["source"] != f"{SOURCE}/ksj/gml/datalist/KsjTmplt-L02-{year}.html"
            or entry["archiveSource"] != f"{SOURCE}/ksj/gml/data/L02/{archive_id}/{archive_id}_GML.zip"
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or entry["file"] != f"{archive_id}_GML-{digest[:12]}.zip"
            or entry["geojson"] not in {f"{archive_id}.geojson", f"{archive_id}_GML/{archive_id}.geojson"}
            or entry["terms"] != TERMS or entry["license"] != LICENSE or entry["specification"] != SPECIFICATION
            or not entry["registrySource"].startswith(ESTAT + "files?")
            or not entry["credit"].strip() or type(entry["archiveBytes"]) is not int
            or not 0 < entry["archiveBytes"] <= 50 * 1024 * 1024
            or type(entry["sourcePointCount"]) is not int or type(entry["forestPointCount"]) is not int
            or not 0 <= entry["forestPointCount"] < entry["sourcePointCount"]):
        raise ValueError("Invalid reviewed L02 source manifest")
    if "correctionNotice" in entry:
        notice = entry["correctionNotice"]
        corrected = date.fromisoformat(notice["date"])
        if (corrected.isoformat() != notice["date"] or notice["date"] < date_label
                or notice["source"] != SOURCE + "/ksj_error.html" or not notice["note"].strip()):
            raise ValueError("Invalid official correction notice in the L02 source manifest")
    path = raw_dir / date_label / entry["file"]
    if path.stat().st_size != entry["archiveBytes"] or sha256(path) != digest:
        raise ValueError("L02 archive size or SHA-256 differs from the reviewed source")
    # Verify the official reference date and disallow an unexpected GEOJSON layout or expansion size.
    with ZipFile(path) as archive:
        member = entry["geojson"]
        metadata_name = str(Path(member).with_name(f"KS-META-{archive_id}.xml"))
        if archive.getinfo(member).file_size > 160 * 1024 * 1024 or archive.getinfo(metadata_name).file_size > 1024 * 1024:
            raise ValueError("Unexpected expanded L02 metadata or GeoJSON size")
        metadata = ElementTree.fromstring(archive.read(metadata_name).decode("cp932"))
        periods = [(element.findtext("{*}begin"), element.findtext("{*}end"))
                   for element in metadata.findall("./{*}identificationInfo//{*}beginEnd")]
        if (date_label, date_label) not in periods:
            raise ValueError("L02 archive does not have the approved July 1 reference date")
        coordinate_system = metadata.findtext("./{*}referenceSystemInfo//{*}referenceSystemIdentifier/{*}code")
        if coordinate_system != "JGD2011 / (B,L)":
            raise ValueError("L02 archive does not declare the approved JGD2011 coordinate system")
    return entry, path


def registry_codes(directory, year, digest, source):
    reference_date = f"{year}-01-01"
    entry, workbook = read_pinned_source(directory, year, digest)
    areas = summarize(workbook, entry, year)
    municipalities = {code for code, row in areas.items() if row["geographyType"] in GEOGRAPHY_TYPES}
    prefectures = {code for code, row in areas.items() if row["geographyType"] == "prefecture"}
    return municipalities, prefectures, {"asOf": reference_date, "archiveSha256": digest, "source": source}


def median_value(values):
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    total = ordered[middle - 1] + ordered[middle]
    return total / 2 if total % 2 else total // 2


def same_site_rate_tenths(point, year, key):
    _, use, number = key
    status = point["L02_008"]
    if type(status) is not int or status not in (1, 2, 4, 5):
        raise ValueError(f"Invalid L02 selection status for {key}")
    if status in (4, 5):
        return None

    flags = point["L02_055"]
    if not re.fullmatch(rf"[01]{{{year - 1982}}}", flags) or flags[-1] != "1":
        raise ValueError(f"Invalid L02 selection flags for {key}")
    previous_price = point[f"L02_{year - 1928:03}"]
    if type(previous_price) is not int or previous_price < 0:
        raise ValueError(f"Invalid L02 previous price for {key}")
    if flags[-2] != "1" or previous_price == 0 or point["L02_003"] != use:
        return None

    previous_number = point["L02_004"]
    if (not re.fullmatch(r"[0-9]{3}", previous_number) or previous_number == "000"
            or (number == previous_number) != (status == 1)):
        raise ValueError(f"Inconsistent L02 previous standard site number for {key}")
    official_rate = point["L02_007"]
    expected_rate = (Decimal(point["L02_006"] - previous_price) * 100 / previous_price).quantize(
        Decimal("0.1"), rounding=ROUND_HALF_UP,
    )
    if type(official_rate) not in (int, Decimal) or official_rate != expected_rate:
        raise ValueError(f"L02 official rate disagrees with published prices for {key}")
    return int(official_rate * 10)


def site_details(feature, key, price):
    _, use, serial = key
    properties = feature["properties"]
    location = text(properties["L02_022"], f"L02 location for {key}")
    address = text(properties["L02_023"], f"L02 address for {key}", optional=True)
    coordinates = feature["geometry"]["coordinates"]
    if not isinstance(coordinates, list) or len(coordinates) != 2 or not all(
        type(value) in (int, Decimal) and -limit <= value <= limit
        for value, limit in zip(coordinates, (180, 90))
    ):
        raise ValueError(f"Invalid L02 longitude or latitude for {key}")
    return {
        "useCode": use, "serial": serial, "priceYenPerM2": price,
        "location": location, "address": address, "coordinates": [float(value) for value in coordinates],
    }


def summarize_points(features, year, municipalities, prefectures):
    prices = defaultdict(lambda: defaultdict(list))
    rates = defaultdict(list)
    sites = defaultdict(list)
    forest = 0
    seen = set()
    previous_sites = set()
    for feature in features:
        p = feature["properties"]
        code, use, serial = p["L02_020"], p["L02_001"], p["L02_002"]
        price = p["L02_006"]
        key = code, use, serial
        if (not re.fullmatch(r"[0-9]{5}", code) or not re.fullmatch(r"[0-9]{3}", serial) or serial == "000"
                or p["L02_005"] != year or type(price) is not int or price <= 0
                or price != p[f"L02_{year - 1927:03}"]):
            raise ValueError(f"Invalid L02 point or price for {key}")
        if key in seen:
            raise ValueError(f"Duplicate L02 point {key}")
        seen.add(key)
        if use == "020":
            if not code.endswith("900") or code[:2] + "000" not in prefectures:
                raise ValueError(f"Invalid survey forest code for {key}")
            forest += 1
            continue
        if use not in USE_LABELS or code not in municipalities:
            raise ValueError(f"Unexpected survey geography or use for {key}")
        prices[code][use].append(price)
        rate = same_site_rate_tenths(p, year, key)
        if rate is not None:
            previous_key = code, use, p["L02_004"]
            if previous_key in previous_sites:
                raise ValueError(f"Duplicate L02 previous site {previous_key}")
            previous_sites.add(previous_key)
            rates[code, use].append(rate)
        sites[code].append(site_details(feature, key, price))
    results = {}
    for code, groups in prices.items():
        results[code] = {}
        for use, values in groups.items():
            changes = rates.get((code, use), [])
            results[code][use] = {
                "pointCount": len(values),
                "medianYenPerM2": median_value(values),
                "sameSiteChange": {
                    "pointCount": len(changes),
                    "medianPercent": median_value(changes) / 10 if changes else None,
                },
            }
    for observations in sites.values():
        observations.sort(key=lambda site: (site["useCode"], site["serial"]))
    return results, sites, forest, len(seen)


def build_release(raw_dir=RAW, registry_dir=REGISTRY):
    entry, path = reviewed_source(raw_dir)
    municipalities, prefectures, geography = registry_codes(registry_dir, entry["year"], entry["registryArchiveSha256"],
                                                         entry["registrySource"])
    rows, sites, forest, total = summarize_points(point_features(path, entry["geojson"]), entry["year"],
                                                  municipalities, prefectures)
    if (forest, total) != (entry["forestPointCount"], entry["sourcePointCount"]):
        raise ValueError("Source point totals differ from the approved national file")
    grouped = {code: {"areaCode": code, "rows": {}, "sites": {}} for code in sorted(prefectures)}
    for code, entry_rows in rows.items():
        shard = grouped[code[:2] + "000"]
        shard["rows"][code] = entry_rows
        shard["sites"][code] = sites[code]
    published = {key: entry[key] for key in (
        "dataset", "schemaVersion", "year", "asOf", "source", "specification", "archiveSource", "archiveBytes",
        "archiveSha256", "terms", "license", "credit")}
    if "correctionNotice" in entry:
        published["correctionNotice"] = entry["correctionNotice"]
    published.update(unit="円/㎡", useLabels=USE_LABELS, registry=geography, sameSiteChange={
        "from": f"{entry['year'] - 1}-07-01", "through": entry["asOf"], "unit": "%", "sourceField": "L02_007",
    }, sites={
        "locationField": "L02_022", "addressField": "L02_023", "coordinates": "geojson-lon-lat",
        "coordinateReferenceSystem": "JGD2011",
    }, counts={
        "pointCount": total - forest, "publishedAreaCount": len(rows), "forestPointCount": forest, "sourcePointCount": total,
    }, methods={
        "price": "当年7月1日現在の基準地の正の調査価格を市区町村・用途ごとに集計し、地点数と価格中央値を掲載。",
        "sameSiteChange": "前年と当年に同じ用途で調査され、両年の価格が正の継続基準地（選定状況1・2）を対象に、"
        "公表対前年変動率（小数1桁）の中央値と比較地点数を市区町村・用途ごとに掲載。番号変更は前年番号を使い、"
        "新設・選定替えや隔年調査で前年と比較できない地点、用途区分が変わった地点、林地を除きます。0地点の率はnullです。",
        "forest": "林地は円/10aで都道府県別の独自コードを使うため、原本と検査の件数にのみ含めます。",
        "sites": "当年の基準地の所在並びに地番、住居表示、用途、番号、調査価格とGeoJSONの座標を掲載。"
        "住居表示が未記載の地点はnullです。座標はJGD2011の経度・緯度で、地図で位置を確認するためのものであり、敷地の境界を示すものではありません。",
    })
    index, payloads = package_area_release(published, grouped)
    for code, payload in payloads.items():
        if len(payload) >= MAX_SHARD_BYTES:
            raise ValueError(f"{code}: L02 prefecture file must fit below {MAX_SHARD_BYTES} bytes")
    return index, payloads


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--registry", type=Path, default=REGISTRY)
    parser.add_argument("--output", type=Path, default=PUBLISHED)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    try:
        index, payloads = build_release(args.raw, args.registry)
        (verify_flat if args.verify else write_flat)(args.output, index, payloads)
    except (BadZipFile, ElementTree.ParseError, KeyError, OSError, TypeError, ValueError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
    print(f"{index['asOf']}: {index['counts']['pointCount']} non-forest points in {len(payloads)} prefecture files")


if __name__ == "__main__":
    main()
