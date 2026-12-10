#!/usr/bin/env python3
"""Rebuild the regional MLIT district-plan tables from the retained workbook."""

import argparse
from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from publish_land_prices import package_area_release
from publish_resident_registry import xls_rows
from publish_retail_rent import verify_flat, write_flat
from publish_urban_redevelopment import DATA, LICENSE, MLIT, REGISTRY, TERMS, geography_key, read_geography


DATASET = "urban-district-plans"
AS_OF = "2025-03-31"
RAW = DATA / "raw" / DATASET / AS_OF
PUBLISHED = DATA / "published" / DATASET
TABLE = "№11（1）地区計画"
HEADINGS = {
    1: "市町村コード", 2: "地区コード", 3: "番号", 4: "都道府県",
    5: "都市計画区域名", 6: "都市名", 7: "都市数", 8: "名　　称", 9: "地区数",
    10: "面　積", 11: "地 区 整 備\n計画の面積", 12: "再開発等\n促進区の\n面　　積",
    13: "地区計画のねらい", 14: "決定の概要", 17: "決定年月日", 18: "摘 　要",
}
JOINT_CITY_NAMES = {"江東区・品川区", "港区・新宿区・渋谷区", "港区・品川区", "千代田区・中央区・港区"}
AREA_FIELDS = ("areaHa", "districtImprovementAreaHa", "redevelopmentPromotionAreaHa")
TOTAL_FIELDS = ("cityCount", "districtCount", *AREA_FIELDS)


def read_edition(raw_dir, as_of=AS_OF):
    entry = json.loads((raw_dir / "manifest.json").read_bytes())
    digest = entry["archiveSha256"]
    if (entry["dataset"] != DATASET or entry["schemaVersion"] != 1 or entry["asOf"] != as_of
            or entry["table"] != TABLE or entry["worksheet"] != "地区計画"
            or entry["terms"] != TERMS or entry["license"] != LICENSE or not entry["credit"].strip()
            or not re.fullmatch(re.escape(MLIT) + r"toshi_tosiko_tk_[0-9]+\.html", entry["source"])
            or not re.fullmatch(re.escape(MLIT) + r"content/[0-9]+\.xls", entry["archiveSource"])
            or not re.fullmatch(r"[0-9a-f]{64}", digest) or entry["file"] != f"district-plans-{digest[:12]}.xls"
            or type(entry["archiveBytes"]) is not int or entry["archiveBytes"] <= 0
            or type(entry["worksheet_max_row"]) is not int or entry["worksheet_max_row"] < 68
            or entry["worksheet_max_column"] != 20):
        raise ValueError("Unexpected MLIT district-plan source manifest")
    source = raw_dir / entry["file"]
    if source.stat().st_size != entry["archiveBytes"]:
        raise ValueError(f"{source.name}: file size differs from the source manifest")
    archive = source.read_bytes()
    if sha256(archive).hexdigest() != digest:
        raise ValueError(f"{source.name}: SHA-256 differs from the source manifest")
    return entry, xls_rows(archive, entry)


def area_values(row, number):
    values = row[10:13]
    if any(type(value) not in (int, float) or not math.isfinite(value) or value < 0 for value in values):
        raise ValueError(f"Invalid or missing area in row {number}")
    return tuple(Decimal(str(value)) for value in values)


def totals_at(row, number):
    cities, districts = row[7], row[9]
    if type(cities) is not int or type(districts) is not int or not 0 <= cities <= districts:
        raise ValueError(f"Invalid official counts in row {number}")
    return cities, districts, *area_values(row, number)


def sum_columns(values):
    return tuple(map(sum, zip(*values)))


def read_totals(rows, prefectures, as_of=AS_OF):
    date_label = f"{int(as_of[:4]) - 2018}.3.31現在"
    if (rows[0][4] != "§11　地区計画等" or rows[1][4] != "（１）地区計画"
            or rows[2][18] != date_label
            or any(rows[3][i] != label for i, label in HEADINGS.items())
            or rows[4][14:17] != ("1号施設", "地区施設", "建築物等に\n関する事項")
            or rows[6][10:13] != ("ha", "ha", "ha") or rows[7][4] != "全国計"):
        raise ValueError("Unexpected district-plan worksheet headers, units or reference date")
    national = totals_at(rows[7], 8)
    regions = rows[9:19]
    if tuple(row[4] for row in regions) != (
            "北海道", "東北", "関東", "北陸", "中部", "近畿", "中国", "四国", "九州", "沖縄"):
        raise ValueError("Unexpected district-plan regional subtotals")
    if sum_columns(totals_at(row, number) for number, row in enumerate(regions, 10)) != national:
        raise ValueError("Regional subtotals differ from the official national totals")
    totals = {}
    for number, row in enumerate(rows[20:67], 21):
        prefecture = row[4]
        if prefecture not in prefectures or prefecture in totals or row[5] != "計":
            raise ValueError(f"Unexpected or repeated prefecture subtotal in row {number}")
        totals[prefecture] = number, totals_at(row, number)
    if totals.keys() != prefectures.keys() or sum_columns(value for _, value in totals.values()) != national:
        raise ValueError("Prefecture subtotals differ from the official national totals")
    return national, totals


def county_short_names(records):
    candidates = defaultdict(set)
    for code, area in records.items():
        if area["geographyType"] != "municipality":
            continue
        county, separator, municipality = area["areaName"].partition("郡")
        if county and separator and municipality.endswith(("町", "村")):
            candidates[geography_key(area["prefectureName"], municipality)].add(code)
    return candidates


def area_codes(prefecture, city, number, records, names, short_names):
    key = geography_key(prefecture, city)
    if prefecture == "東京都" and city in JOINT_CITY_NAMES:
        codes = [names.get(geography_key(prefecture, ward), ()) for ward in city.split("・")]
        if all(len(match) == 1 and records[match[0]]["geographyType"] == "special_ward" for match in codes):
            return [match[0] for match in codes]
        raise ValueError(f"Unmatched jointly listed Tokyo ward in row {number}: {city}")
    candidates = set(names.get(key, ())) | short_names.get(key, set())
    if key == ("福岡県", "須恵町"):
        # The town website uses 須恵町, while the registry retains 須惠町.
        if names.get(("福岡県", "糟屋郡須惠町")) != ["40344"]:
            raise ValueError("The official Sue municipality alias no longer matches the registry")
        candidates.add("40344")
    if len(candidates) != 1:
        raise ValueError(f"Unmatched or ambiguous municipality in row {number}: {prefecture} {city}")
    return sorted(candidates)


def read_details(rows, records, names, prefecture_totals, *, allow_empty_dates=False):
    short_names = county_short_names(records)
    seen = set()
    cities = defaultdict(set)
    quantities = defaultdict(list)
    regional_rows = defaultdict(list)
    joint_count = 0
    for number, row in enumerate(rows[67:], 68):
        prefecture, planning_area, city, name, dates = (row[i] for i in (4, 5, 6, 8, 17))
        goal, building_matters = row[13], row[16]
        if (prefecture not in prefecture_totals or any(not isinstance(s, str) or not s.strip()
                for s in (planning_area, city, name)) or row[9] not in (1, None)
                or not (isinstance(dates, str) and dates.strip() or allow_empty_dates and dates in (None, ""))
                or any(value is not None and not isinstance(value, str) for value in (goal, building_matters))
                or any(cell not in (None, "") for cell in row[:4])):
            raise ValueError(f"Unexpected district-plan detail in row {number}")
        key = (prefecture, city, name)
        if key in seen:
            raise ValueError(f"Repeated district name in the same source municipality in row {number}")
        seen.add(key)
        codes = area_codes(prefecture, city, number, records, names, short_names)
        quantities[prefecture].append(area_values(row, number))
        counted_city = "東京都区部" if prefecture == "東京都" and city.endswith("区") else city
        cities[prefecture].add(counted_city)
        detail = {"sourceRow": number, "name": name, "areaHa": row[10], "goal": goal or "",
                  "decisionDateText": dates or "", "buildingMatters": building_matters or ""}
        if len(codes) > 1:
            joint_count += 1
            detail.update(sourceCity=city, areaCodes=codes)
        for code in codes:
            regional_rows[code].append(detail)
    for prefecture, (number, official) in prefecture_totals.items():
        values = quantities[prefecture]
        calculated = (len(cities[prefecture]), len(values), *(sum_columns(values) if values else (0, 0, 0)))
        if calculated != official:
            raise ValueError(f"District-plan details differ from {prefecture}'s official totals in row {number}")
    return regional_rows, joint_count


def totals_json(totals):
    # Keep the manifest's canonical JSON numbers identical to JSON.stringify in the Worker.
    areas = [int(value) if value == value.to_integral_value() else float(value) for value in totals[2:]]
    return dict(zip(TOTAL_FIELDS, (*totals[:2], *areas)))


def build_release(raw_dir=RAW, registry_dir=REGISTRY):
    entry, rows = read_edition(raw_dir)
    index, areas = survey(entry, rows, registry_dir)
    return package_area_release(index, areas)


def survey(entry, rows, registry_dir, *, allow_empty_dates=False):
    records, prefectures, names, geography = read_geography(registry_dir, entry["asOf"])
    national, totals = read_totals(rows, prefectures, entry["asOf"])
    regional_rows, joint_count = read_details(rows, records, names, totals, allow_empty_dates=allow_empty_dates)
    areas = {code: {"areaCode": code, "areaName": records[code]["areaName"], "rows": regional_rows[code]}
             for code in sorted(regional_rows)}
    manifest = {
        **{key: entry[key] for key in ("dataset", "schemaVersion", "asOf", "table", "source", "archiveSource",
                                      "archiveBytes", "archiveSha256", "worksheet", "terms", "license", "credit")},
        "geography": geography,
        "units": {"areaHa": "ha", "districtImprovementAreaHa": "ha", "redevelopmentPromotionAreaHa": "ha"},
        "counts": {**totals_json(national), "publishedAreaCount": len(areas), "jointDistrictCount": joint_count},
        "prefectureCounts": {prefectures[name]: {"name": name, "sourceRow": number, **totals_json(values)}
                             for name, (number, values) in totals.items()},
        "sourceNotes": [
            "調査基準日時点の原表です。決定年月日は原表の記載順と表記を保持します。",
            "面積はha。ねらい・建築物等に関する事項の空欄は空文字で保持します。",
            "公式都市数では東京都区部を1市とし、共同掲載の地区は全国・県計で1件と数えます。",
            "政令指定都市は市全体の掲載です。原表の都市名に行政区はありません。",
        ],
    }
    return manifest, areas


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--registry", type=Path, default=REGISTRY)
    parser.add_argument("--output", type=Path, default=PUBLISHED)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    try:
        manifest, payloads = build_release(args.raw, args.registry)
        (verify_flat if args.verify else write_flat)(args.output, manifest, payloads)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
    print(f"{manifest['asOf']}: {manifest['counts']['districtCount']} districts in {len(payloads)} areas")


if __name__ == "__main__":
    main()
