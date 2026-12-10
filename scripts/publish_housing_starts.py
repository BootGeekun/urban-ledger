#!/usr/bin/env python3
"""Publish calendar-year housing starts from the retained nationwide table 18."""

import argparse
import json
import lzma
import re
import unicodedata
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

from extract_housing_rent_2013 import XLRD_INSTALL, XLRD_VERSION
from housing_starts_source import DATA, FILE_LIST, RAW, SURVEY, TABLE, TERMS, read_workbook, validate_years
from publish_land_prices import package_release
from publish_retail_rent import json_bytes, write_flat

DATASET = "housing-starts"
REGISTRY = DATA / "published" / "resident-registry"
PREFECTURES = {f"{number:02d}000" for number in range(1, 48)}
SPECIAL_WARDS = {f"131{number:02d}" for number in range(1, 24)}
KINDS = {"national", "prefecture", "municipality", "designated_city", "designated_city_ward",
         "special_ward", "special_ward_area"}
# These administrative offices appear alongside municipalities in table 18.
OFFICES = {
    "01300": "石狩振興局", "01330": "渡島総合振興局", "01360": "檜山振興局",
    "01390": "後志総合振興局", "01420": "空知総合振興局", "01450": "上川総合振興局",
    "01480": "留萌振興局", "01510": "宗谷総合振興局", "01540": "オホーツク総合振興局",
    "01570": "胆振総合振興局", "01600": "日高振興局", "01630": "十勝総合振興局",
    "01660": "釧路総合振興局", "01690": "根室振興局", "13360": "大島支庁",
    "13380": "三宅支庁", "13400": "八丈支庁", "13420": "小笠原支庁",
}
# The annual construction table can show codes before the January 2014 registry
# series or newly formed cities in the same calendar year.
HISTORICAL = {
    (2012, "03305"): "滝沢村", (2013, "03305"): "滝沢村",
    (2012, "11445"): "白岡町", (2012, "12402"): "大網白里町", (2012, "43201"): "熊本市",
    (2016, "04216"): "富谷市", (2018, "40231"): "那珂川市",
}
UNIT_FIELDS = ("condoForSaleUnits", "rentalApartmentUnits")
FLOOR_AREA_FIELDS = ("condoForSaleFloorAreaM2", "rentalApartmentFloorAreaM2")
FIELDS = UNIT_FIELDS + FLOOR_AREA_FIELDS
BUILDING_TYPE_COLUMNS = (
    (3, "totalUnits", "小計"), (5, "detachedUnits", "一戸建"),
    (7, "rowHouseUnits", "長屋建"), (9, "apartmentUnits", "共同住宅"),
)
BUILDING_TYPE_FIELDS = tuple(field for _, field, _ in BUILDING_TYPE_COLUMNS)
TENURES = ("計", "持家", "貸家", "給与住宅", "分譲住宅")
MARKERS = {"X": "原表の記号", "x": "原表の記号", "…": "原表の記号", "...": "原表の記号",
           "-": "原表の記号", "－": "原表の記号"}
AREA_CODES_SOURCE = "https://www.e-stat.go.jp/municipalities/cities/areacode"
CODE_REVISIONS = "https://www.soumu.go.jp/main_content/000875487.pdf"
CODE_REVISIONS_SHA256 = "a8a9823db1f6fbc6047186889df793e3a516cc1750c0273827effc08e2a226bf"


def label(value):
    return "".join(unicodedata.normalize("NFKC", str(value)).split())


def read_geographies(registry):
    inventory = json.loads((registry / "current.json").read_bytes())
    catalog_bytes = (registry / "catalog.json").read_bytes()
    if (inventory["dataset"] != "resident-registry" or inventory["catalog"]["path"] != "catalog.json"
            or inventory["catalog"]["sha256"] != sha256(catalog_bytes).hexdigest()):
        raise ValueError("Resident registry geography catalog differs from its manifest")
    entries = json.loads(catalog_bytes)["areas"]
    codes = {entry["areaCode"]: entry for entry in entries}
    if (len(codes) != len(entries) or codes.keys() != inventory["sha256"].keys()
            or {code for code, entry in codes.items() if entry["geographyType"] == "prefecture"} != PREFECTURES
            or {code for code, entry in codes.items() if entry["geographyType"] == "special_ward"} != SPECIAL_WARDS):
        raise ValueError("Incomplete resident registry geography catalog")
    return codes


def identify_area(code, name, year, geographies):
    if code in OFFICES:
        if label(name) != label(OFFICES[code]):
            raise ValueError(f"{year}: unexpected name for office {code}: {name!r}")
        return "office"
    if (year, code) in HISTORICAL:
        if label(name) != label(HISTORICAL[year, code]):
            raise ValueError(f"{year}: unexpected historical municipality name for {code}: {name!r}")
        return "municipality"
    entry = geographies.get(code)
    if entry and entry["firstYear"] <= max(2014, year) <= entry["lastYear"]:
        return entry["geographyType"]
    raise ValueError(f"{year}: unverified geography {code} {name!r}")


def check_sheet(sheet, year):
    period = re.fullmatch(r"(平成|令和)(元|[0-9]+)年計分", label(sheet.cell_value(3, 1)))
    if (not period or {"平成": 1988, "令和": 2018}[period[1]] + (1 if period[2] == "元" else int(period[2])) != year
            or label(sheet.cell_value(1, 1)) != "第18表" or label(sheet.cell_value(1, 3)) != label(TABLE.split("　", 1)[1])
            or tuple(label(sheet.cell_value(row, col)) for row, col in ((4, 3), (5, 9), (6, 9), (6, 10)))
            != ("総計", "共同住宅", "戸数(戸)", "床面積の合計(m2)") or (sheet.nrows - 7) % 6 or sheet.nrows <= 7):
        raise ValueError(f"{year} {sheet.name}: unexpected calendar year, table 18 layout or apartment units or floor area column")
    if any((label(sheet.cell_value(5, column)), label(sheet.cell_value(6, column))) != (heading, "戸数(戸)")
           for column, _, heading in BUILDING_TYPE_COLUMNS):
        raise ValueError(f"{year} {sheet.name}: unexpected building type unit columns")


def read_count(cell, xlrd):
    value = cell.value
    if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK) or (cell.ctype == xlrd.XL_CELL_TEXT and not value.strip()):
        return None, None
    if cell.ctype == xlrd.XL_CELL_TEXT and (marker := value.strip()) in MARKERS:
        return None, marker
    if cell.ctype != xlrd.XL_CELL_NUMBER or not 0 <= value <= 2**53 - 1 or value != int(value):
        raise ValueError(f"Expected nonnegative whole number, found {value!r}")
    return int(value), None


def read_building_type_counts(sheet, row, year, code, xlrd):
    counts = {}
    markers = {}
    for column, field, _ in BUILDING_TYPE_COLUMNS:
        try:
            counts[field], marker = read_count(sheet.cell(row, column), xlrd)
        except ValueError as error:
            raise ValueError(f"{year} {sheet.name}: {xlrd.cellname(row, column)} {code}: {error}") from error
        if marker is not None:
            markers[field] = marker
    total, detached, row_houses, apartments = counts.values()
    if None not in (total, detached, row_houses, apartments) and total != detached + row_houses + apartments:
        raise ValueError(f"{year} {sheet.name}:{row + 1} {code}: building type counts do not reconcile")
    return {**counts, **({"sourceMarkers": markers} if markers else {})}


def check_aggregate(areas, year, name, parent, members, fields, nested=None):
    rows = [areas[code][nested] if nested else areas[code] for code in (parent, *members)]
    checked = []
    for field in fields:
        total, *parts = (row[field] for row in rows)
        if total is not None and None not in parts:
            if total != sum(parts):
                raise ValueError(f"{year}: {name} does not reconcile for {field}")
            checked.append(field)
    return checked


def check_building_type_totals(areas, year, geographies, aggregates):
    nested = "buildingTypeCounts"
    cities = {label(geographies[code]["areaName"]): code for code, row in areas.items()
              if row["geographyType"] == "designated_city"}
    wards_by_city = defaultdict(list)
    for code, row in areas.items():
        if row["geographyType"] == "designated_city_ward":
            official_name = label(geographies[code]["areaName"])
            matches = [city for name, city in cities.items() if official_name.startswith(name)]
            if len(matches) != 1:
                raise ValueError(f"{year}: unverified designated city for ward {code}")
            wards_by_city[matches[0]].append(code)
    if set(wards_by_city) != set(cities.values()):
        raise ValueError(f"{year}: missing ward rows for a designated city")
    counts = [row[nested] for row in areas.values()]
    return {
        "zeroCounts": {field: sum(row[field] == 0 for row in counts) for field in BUILDING_TYPE_FIELDS},
        "missingCounts": {field: sum(row[field] is None for row in counts) for field in BUILDING_TYPE_FIELDS},
        "checkedTotals": {
            name: check_aggregate(areas, year, name, parent, members, BUILDING_TYPE_FIELDS, nested)
            for name, parent, members in aggregates
        },
        "fullyCheckedDesignatedCityCount": sum(
            check_aggregate(areas, year, city, city, wards, BUILDING_TYPE_FIELDS, nested) == list(BUILDING_TYPE_FIELDS)
            for city, wards in wards_by_city.items()
        ),
    }


def read_rows(data, year, geographies):
    try:
        import xlrd
    except ModuleNotFoundError as error:
        if error.name != "xlrd":
            raise
        raise ValueError(f"Install xlrd {XLRD_VERSION} with {XLRD_INSTALL}") from error
    if xlrd.__version__ != XLRD_VERSION:
        raise ValueError(f"Expected xlrd {XLRD_VERSION}. Install it with {XLRD_INSTALL}")
    areas = {}
    seen_codes = set()
    city_totals = set()
    excluded = Counter()
    expected_city_totals = {"全国市部計", *(entry["areaName"] + "市部計" for code, entry in geographies.items() if code in PREFECTURES)}
    with xlrd.open_workbook(file_contents=data, on_demand=True) as workbook:
        sheet_names = workbook.sheet_names()
        for sheet_index in range(workbook.nsheets):
            sheet = workbook.sheet_by_index(sheet_index)
            check_sheet(sheet, year)
            for row in range(7, sheet.nrows, 6):
                if tuple(label(sheet.cell_value(row + offset, 1)) for offset in range(1, 6)) != TENURES:
                    raise ValueError(f"{year} {sheet.name}:{row + 1}: unexpected tenure rows")
                heading = sheet.cell_value(row, 1)
                if not isinstance(heading, str):
                    raise ValueError(f"{year} {sheet.name}:{row + 1}: expected a geography label")
                heading = heading.strip()
                if heading in expected_city_totals:
                    if heading in city_totals:
                        raise ValueError(f"{year}: duplicate city subtotal {heading}")
                    city_totals.add(heading)
                    continue
                if heading == "全国計":
                    code, name = "00000", heading
                elif heading == "特別区部":
                    code, name = "13100", heading
                else:
                    match = re.fullmatch(r"([0-9]{5})(.+)", heading)
                    if not match:
                        raise ValueError(f"{year}: unexpected table 18 geography {heading!r}")
                    code, name = match[1], match[2].strip()
                if code in seen_codes:
                    raise ValueError(f"{year}: duplicate source area code {code}")
                seen_codes.add(code)
                kind = identify_area(code, name, year, geographies)
                if kind not in KINDS:
                    if kind not in {"county", "office"}:
                        raise ValueError(f"{year}: unexpected geography type {kind!r} for {code}")
                    excluded[kind] += 1
                    continue
                if ((code == "00000" and name != "全国計") or (code == "13100" and name != "特別区部")
                        or (kind == "prefecture" and label(name) not in {
                            label(geographies[code]["areaName"]), label(geographies[code]["areaName"][:-1]),
                        })):
                    raise ValueError(f"{year}: unexpected name for aggregate {code}: {name!r}")
                record = {"year": year, "sourceAreaName": name, "geographyType": kind}
                markers = {}
                for offset, units_field, area_field in zip((5, 3), UNIT_FIELDS, FLOOR_AREA_FIELDS):
                    for column, letter, field in ((9, "J", units_field), (10, "K", area_field)):
                        try:
                            record[field], marker = read_count(sheet.cell(row + offset, column), xlrd)
                        except ValueError as error:
                            raise ValueError(f"{year} {sheet.name}: {letter}{row + offset + 1} {code}: {error}") from error
                        if marker is not None:
                            markers[field] = marker
                if markers:
                    record["sourceMarkers"] = markers
                record["buildingTypeCounts"] = read_building_type_counts(sheet, row + 1, year, code, xlrd)
                areas[code] = record
            workbook.unload_sheet(sheet_index)
    if city_totals != expected_city_totals or not {"00000", "13100", *PREFECTURES, *SPECIAL_WARDS} <= areas.keys():
        raise ValueError(f"{year}: incomplete national, prefecture, special ward or source subtotal coverage")
    excluded["city_subtotal"] = len(city_totals)
    aggregates = (("nationalPrefectures", "00000", PREFECTURES), ("tokyoSpecialWards", "13100", SPECIAL_WARDS))
    verification = {
        "worksheetCount": len(sheet_names), "areaCount": len(areas), "sourceAreaCount": len(seen_codes) + len(city_totals),
        "geographyCounts": dict(Counter(row["geographyType"] for row in areas.values())),
        "excludedAreaCounts": dict(excluded),
        "zeroCounts": {field: sum(row[field] == 0 for row in areas.values()) for field in FIELDS},
        "missingCounts": {field: sum(row[field] is None for row in areas.values()) for field in FIELDS},
        "checkedTotals": {
            name: check_aggregate(areas, year, name, parent, members, FIELDS)
            for name, parent, members in aggregates
        },
        "buildingTypeCounts": check_building_type_totals(areas, year, geographies, aggregates),
    }
    return areas, verification


def build_release(raw, registry=REGISTRY):
    archive = json.loads((raw / "manifest.json").read_bytes())
    if (archive["dataset"], archive["survey"], archive["table"], archive["source"], archive["terms"]) != (
            DATASET, SURVEY, TABLE, FILE_LIST, TERMS):
        raise ValueError("Unexpected housing starts archive scope or attribution")
    entries = archive["files"]
    years = validate_years(entries)
    geographies = read_geographies(registry)
    annual = defaultdict(list)
    verification = []
    for entry in entries:
        year = entry["year"]
        areas, checks = read_rows(read_workbook(raw, entry), year, geographies)
        for code, row in areas.items():
            annual[code].append(row)
        verification.append({
            "year": year, "source": entry["sourceUrl"], "archiveSource": entry["downloadUrl"],
            "archiveSha256": entry["sha256"], "archiveBytes": entry["bytes"],
            "statisticalTableId": entry["statisticalTableId"], "publishedOrUpdated": entry["publishedOrUpdated"],
            "tableNumber": "18", **checks,
        })
    verified_types = {code: sorted({row["geographyType"] for row in rows}) for code, rows in annual.items()}
    index = {
        "dataset": DATASET, "years": years, "unit": "戸", "floorAreaUnit": "㎡", "calendar": archive["calendar"],
        "source": FILE_LIST, "terms": TERMS, "survey": SURVEY, "table": TABLE,
        "credit": f"国土交通省「{SURVEY}」{TABLE}（e-Stat）の原表をもとに街模様が加工",
        "regionCodeReference": {
            "source": AREA_CODES_SOURCE, "revisionSource": CODE_REVISIONS, "revisionSha256": CODE_REVISIONS_SHA256,
            "typesSha256": sha256(json_bytes(verified_types)).hexdigest(),
        },
        "markers": MARKERS, "yearlyVerification": verification,
        "methods": {
            "counts": "暦年の着工新設住宅の戸数。構造は総計、建て方は共同住宅。利用関係が分譲住宅と貸家の行から戸数を抽出。",
            "floorArea": "第18表の同じ利用関係・構造・建て方に掲載された床面積の合計（㎡）。住宅の工事部分の床面積を集計した公表値で、建物と一体の車庫などを含む場合がある。",
            "buildingTypeCounts": "第18表の利用関係「計」・構造「総計」の新設住宅着工戸数（戸）。小計と一戸建・長屋建・共同住宅の戸数を原表から抽出。全国計と47都道府県、特別区部と23特別区、政令指定都市と各行政区は別々に照合。",
            "meaning": "建築を始めた時点の供給戸数。分譲住宅と貸家は着工時点の利用関係の区分。",
            "geography": "原表の5桁コードと名称を使用。全国計は00000、東京都の特別区部は13100。政令指定都市と行政区は別々に掲載し、郡・市部計・振興局・支庁は対象外。",
            "coverage": "数値0は原表の0戸または0㎡。空欄や記号のセルはnullとし、記号の場合は原表表記も収録。原表に該当行がない地域・年は年次行なし。",
            "comparability": "各年の原表の区域を採用。合併・市制・区再編をまたいだコードの接続や過年度の組み替えは行わない。",
            "verification": "全国計と47都道府県、特別区部と23特別区を検算。掲載値はいずれも原表の行から抽出。",
        },
    }
    return package_release(index, annual)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--registry", type=Path, default=REGISTRY)
    parser.add_argument("--output", type=Path, default=DATA / "published" / DATASET)
    args = parser.parse_args()
    try:
        manifest, payloads = build_release(args.raw, args.registry)
        write_flat(args.output, manifest, payloads)
    except (OSError, ValueError, KeyError, lzma.LZMAError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    print(f"{manifest['years'][0]}–{manifest['years'][-1]}: {len(payloads)} areas (version {manifest['version']})")


if __name__ == "__main__":
    main()
