#!/usr/bin/env python3
"""Publish regional land-price distributions and verified same-site changes."""

import argparse
import json
import re
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from statistics import mean, median

from ingest_land_prices import USE_LABELS, features, normalize_point
from publish_land_prices import (
    DATA, PREFECTURES, archive_verification, archived_sources, dbf_prices, package_release, release_index,
)
from publish_retail_rent import json_bytes, write_flat


PUBLISHED = Path("data/published/land-rollups")
AREA_NAMES = DATA / "reference/land-prices/area-names.json"
FIRST_OFFICIAL_RATE = 2022
RATE_SPECS = {"3.1", "3.2", "3.3", "4.0"}
TOKYO_WARDS = "13100"
# MIC municipal code list (2024-01-01) and its historical revisions. Hamamatsu's
# pre-2024 codes remain separate wards with the same designated-city parent.
WARD_OFFSETS = {
    "01100": range(1, 11), "04100": range(1, 6), "11100": range(1, 11), "12100": range(1, 7),
    TOKYO_WARDS: range(1, 24), "14100": range(1, 19), "14130": range(1, 8), "14150": range(1, 4),
    "15100": range(1, 9), "22100": range(1, 4), "22130": range(1, 11), "23100": range(1, 17),
    "26100": range(1, 12), "27100": (2, 3, 4, 6, 7, 8, 9, 11, 13, *range(14, 29)),
    "27140": range(1, 8), "28100": (1, 2, *range(5, 12)), "33100": range(1, 5), "34100": range(1, 9),
    "40100": (1, 3, 5, 6, 7, 8, 9), "40130": range(1, 8), "43100": range(1, 6),
}
PARENT_BY_WARD = {
    f"{int(parent) + offset:05d}": parent for parent, offsets in WARD_OFFSETS.items() for offset in offsets
}


def regions(area):
    parent = PARENT_BY_WARD.get(area)
    return (area, area[:2], parent) if parent else (area, area[:2])


def verified_comparisons(path, entry, prices, previous_prices):
    year = entry["year"]
    specification = entry["product_specification_version"]
    if specification not in RATE_SPECS:
        raise ValueError(f"{year}: unknown L01 comparison specification {specification}")
    legacy = specification == "3.1"
    seen = set()
    previous_sites = set()
    comparisons = {}
    for properties in features(path, entry["geojson_member"]):
        point = normalize_point(properties, year, legacy)
        site = (point["municipality_code"], point["use_code"], point["point_number"])
        if site in seen or prices.get(site) != point["price_yen_per_m2"]:
            raise ValueError(f"{year}: duplicate site or DBF/GeoJSON price discrepancy for {site}")
        seen.add(site)
        if point["yoy_pct"] is None:
            continue

        previous_area = site[0] if legacy else point["previous_municipality_code"]
        previous_use, previous_number = point["previous_use_code"], point["previous_point_number"]
        previous_site = (previous_area, previous_use, previous_number)
        if (not previous_area or not re.fullmatch(r"[0-9]{5}", previous_area)
                or previous_area[:2] not in PREFECTURES or previous_use not in USE_LABELS
                or not previous_number or not re.fullmatch(r"[0-9]{3}", previous_number)
                or previous_site in previous_sites):
            raise ValueError(f"{year} {site}: invalid or duplicate predecessor {previous_site}")
        previous_sites.add(previous_site)
        if previous_prices.get(previous_site) != point["previous_price_yen_per_m2"]:
            raise ValueError(f"{year} {site}: previous ZIP price disagrees for {previous_site}")
        comparisons[site] = (previous_site, int(point["yoy_pct"] * 10))

    if seen != prices.keys():
        raise ValueError(f"{year}: GeoJSON and DBF point coverage differs")
    return comparisons


def summarize_year(prices, comparisons, year, unavailable, annual):
    prices_by_group = defaultdict(list)
    rates_by_group = defaultdict(list)
    for site, price in prices.items():
        if not price:
            continue
        area, use, _ = site
        area_regions = regions(area)
        for code in area_regions:
            prices_by_group[code, use].append(price)
        if site in comparisons:
            (previous_area, previous_use, _), rate = comparisons[site]
            if previous_use == use:
                for code in regions(previous_area):
                    if code in area_regions:
                        rates_by_group[code, use].append(rate)

    for (area, use), values in sorted(prices_by_group.items()):
        rates = rates_by_group[area, use]
        row = {
            "year": year, "useCode": use, "pointCount": len(values),
            "medianYenPerM2": median(values), "meanYenPerM2": mean(values),
        }
        if unavailable:
            row["rateUnavailableReason"] = unavailable
        else:
            row.update(matchedPointCount=len(rates), medianChangePct=median(rates) / 10 if rates else None)
        annual[area].append(row)
    return prices_by_group


def area_catalog(annual, survey_labels):
    reference_bytes = AREA_NAMES.read_bytes()
    reference = json.loads(reference_bytes)
    names = reference.pop("names")
    entries = []
    for code, rows in sorted(annual.items()):
        labels = survey_labels.get(code, [])
        if code == TOKYO_WARDS:
            name, name_source = "東京都特別区部", "estat_special_ward_area"
        elif code in names:
            name, name_source = names[code], "mic_code_list"
        else:
            name, name_source = labels[-1], "mlit_survey"
        entry = {
            "areaCode": code, "areaName": name, "nameSource": name_source,
            "firstYear": rows[0]["year"], "lastYear": rows[-1]["year"],
        }
        entry["aliases"] = sorted(set(labels) - {entry["areaName"]})
        if code in PREFECTURES:
            entry["type"] = "prefecture"
        else:
            parent = PARENT_BY_WARD.get(code)
            if parent:
                kind = "special_ward" if parent == TOKYO_WARDS else "ward"
            elif code in WARD_OFFSETS:
                kind = "special_ward_area" if code == TOKYO_WARDS else "designated_city"
            else:
                kind = "municipality"
            entry.update(parentAreaCode=parent or code[:2], type=kind)
        entries.append(entry)
    return json_bytes({
        "areas": entries, "nameReference": {**reference, "referenceSha256": sha256(reference_bytes).hexdigest()},
        "specialWardAreaSource": "https://www.e-stat.go.jp/dbview?sid=0003421913",
    })


def build_release(raw_dir, through):
    archives, historical, recent = archived_sources(raw_dir, through)
    annual = defaultdict(list)
    survey_labels = defaultdict(list)
    verification = []
    previous_entry = None
    previous_prices = None
    known_urban_codes = PARENT_BY_WARD.keys() | WARD_OFFSETS.keys()
    for path, entry in archives:
        year = entry["year"]
        labels = {}
        prices = dbf_prices(path, entry, area_names=labels)
        if unknown := {area for area in labels if area[2] == "1"} - known_urban_codes:
            raise ValueError(f"{year}: unknown designated-city or ward codes {', '.join(sorted(unknown))}")
        for area in {site[0] for site, price in prices.items() if price}:
            survey_labels[area].append(labels[area])

        comparisons = {}
        comparison = {}
        if previous_entry is None or previous_entry["year"] != year - 1:
            unavailable = "previous_archive_unavailable"
        elif year < FIRST_OFFICIAL_RATE:
            unavailable = "comparison_source_unavailable"
        else:
            unavailable = None
            comparisons = verified_comparisons(path, entry, prices, previous_prices)
            comparison.update(previousArchiveSha256=previous_entry["sha256"],
                              sourceComparablePointCount=len(comparisons), matchedPreviousPointCount=len(comparisons))
        if unavailable:
            comparison["unavailableReason"] = unavailable
        groups = summarize_year(prices, comparisons, year, unavailable, annual)
        verification.append({**archive_verification(entry, prices, groups), "comparison": comparison})
        previous_entry, previous_prices = entry, prices

    catalog = area_catalog(annual, survey_labels)
    index = {
        **release_index(historical, recent, through),
        "dataset": "land-rollups",
        "catalog": {"path": "catalog.json", "sha256": sha256(catalog).hexdigest()},
        "methods": {
            "price": "各年1月1日の正の公示価格を地域・用途別に集計し、標準地数、中央値、算術平均を掲載。",
            "geography": "当年の原本の市区町村・区コードを採用。都道府県・政令指定都市・東京都特別区部は標準地をまとめて集計。旧区域の履歴を保持。",
            "comparison": "選定状況1・2に限り、同じ地域集計範囲と用途に属する前年地点と比較。地点ごとの変動率を小数第1位に丸めて公式値と照合し、その中央値を集計。",
            "verification": "当年DBFとGeoJSONの全地点および、当年に記録された比較対象の前年価格と前年DBFを照合。仕様3.1は当年の市区町村コードと公式の前年用途コード・連番を使用。",
        },
        "yearlyVerification": verification,
    }
    return (*package_release(index, annual), catalog)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--through", type=int, required=True, help="Last year to include")
    parser.add_argument("--output", type=Path, default=DATA.parent / PUBLISHED)
    args = parser.parse_args()
    manifest, payloads, catalog = build_release(DATA / "raw/land-prices", args.through)
    write_flat(args.output, manifest, payloads, catalog=catalog)
    print(f"{manifest['through']}: {len(payloads)} areas (version {manifest['version']})")


if __name__ == "__main__":
    main()
