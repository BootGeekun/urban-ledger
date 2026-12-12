#!/usr/bin/env python3
"""Build the regional rent survey publication from the retained e-Stat workbooks."""

import argparse
from hashlib import sha256 as digest_bytes
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from extract_housing_rent_2013 import RENT_BANDS, extract_table84, read_rent_band_counts
from extract_housing_rent_2013_geographies import SURVEY_RESULTS, extract_geographies
from ingest_land_prices import sha256
from publish_land_prices import package_release
from publish_retail_rent import write_flat


DATA = Path(__file__).resolve().parents[1] / "data"
DATASET = "housing-rent"
ESTAT = "https://www.e-stat.go.jp/stat-search/file-download"
ESTAT_VIEW = "https://www.e-stat.go.jp/dbview"
UNIT = "円/月・1住戸"
MARKERS = {"-": "該当数値がない、または数値が得られない"}
AREA_TYPES = {"a", "0", "1", "2"}
BUILDINGS = {
    "0": "総数", "1": "一戸建", "2": "長屋建", "3": "共同住宅(木造)", "4": "共同住宅(非木造)", "5": "その他",
}
FLOOR_AREAS = {
    "0": "総数", "1": "29ｍ2以下", "2": "30～49ｍ2", "3": "50～69ｍ2",
    "4": "70～99ｍ2", "5": "100～149ｍ2", "6": "150ｍ2以上",
}
# The source has 7 floor-area codes for each building code except 5_その他,
# which has only its total. Missing combinations never become a zero or a dash.
COMBINATIONS = {code: (set(FLOOR_AREAS) if code != "5" else {"0"}) for code in BUILDINGS}
MEASURE = "住宅の１か月当たり家賃"
MEAN = "住宅の家賃の平均"
EXCLUDE_ZERO = "2_家賃０円を含まない"
XLSX_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
SHEET_PATH = "xl/worksheets/sheet1.xml"
RENT_BAND_COUNT_UNIT = "戸"
RENT_BAND_COLUMNS_2018 = (*"KLMNOPQRSTUVWXYZ", "AA", "AB", "AC", "AD", "AE")
RENT_BAND_COLUMNS_2023 = tuple("EFGHIJKLMNOPQRSTUVWXY")


def rent_band_headers(columns, measure_row, dimension_row, band_row, unit_row):
    return {f"{column}{row}": label for column, band in zip(columns, RENT_BANDS, strict=True)
            for row, label in ((measure_row, "借家（専用住宅）数"), (dimension_row, MEASURE),
                               (band_row, f"{band['code']}_{band['label']}"), (unit_row, RENT_BAND_COUNT_UNIT))}


@dataclass(frozen=True)
class Layout:
    table_number: str
    stat_info_id: str
    view_id: str
    first_data_row: int
    columns: tuple[str, ...]
    survey_title_cell: str
    table_title_cell: str
    headers: dict[str, str]


LAYOUTS = {
    2018: Layout(
        "131", "000031865913", "0003356469", 12, ("E", "F", "H", "J", *RENT_BAND_COLUMNS_2018, "AG"), "D2", "D3", {
            "AG6": MEASURE, "AG7": MEAN, "AG9": EXCLUDE_ZERO, "AG10": "円",
            "E11": "地域識別コード", "F11": "地域区分－全国・都道府県・市区町村",
            "H11": "住宅の建て方", "J11": "住宅の延べ面積",
            **rent_band_headers(RENT_BAND_COLUMNS_2018, 6, 7, 9, 10),
        },
    ),
    2023: Layout(
        "130", "000040210078", "0004021532", 10, ("A", "B", "C", "D", *RENT_BAND_COLUMNS_2023, "AA"), "A1", "A2", {
            "AA5": MEASURE, "AA6": MEAN, "AA7": EXCLUDE_ZERO, "AA8": "円",
            "A9": "地域識別コード", "B9": "地域区分", "C9": "住宅の建て方", "D9": "住宅の延べ面積",
            **rent_band_headers(RENT_BAND_COLUMNS_2023, 5, 6, 7, 8),
        },
    ),
}


def archived_workbook(raw_dir, entry, layout):
    year = entry["year"]
    file = f"{year}-table-{layout.table_number}.xlsx"
    url = f"{ESTAT}?statInfId={layout.stat_info_id}&fileKind=0"
    if (entry["archive"] != file or entry["archiveSource"] != url or entry["statInfId"] != layout.stat_info_id
            or entry["source"] != f"{ESTAT_VIEW}?sid={layout.view_id}"
            or entry["tableNumber"] != layout.table_number or entry["viewTableNumber"] != f"{layout.table_number}-2"
            or entry["surveyDate"] != f"{year}-10-01"):
        raise ValueError(f"{year}: unexpected source workbook metadata")
    path = raw_dir / file
    if not path.is_file():
        raise ValueError(f"Missing source workbook {path}; restore the pinned original from {url}")
    if path.stat().st_size != entry["archiveBytes"] or sha256(path) != entry["archiveSha256"]:
        raise ValueError(f"{path}: size or SHA-256 differs from the archived workbook manifest")
    return path


def read_xml(workbook, member):
    if workbook.getinfo(member).file_size > 1024 * 1024:
        raise ValueError(f"Unexpected size for XLSX metadata {member}")
    return ElementTree.fromstring(workbook.read(member))


def shared_strings(workbook, layout):
    sheets = read_xml(workbook, "xl/workbook.xml").findall(f".//{XLSX_NS}sheet")
    if len(sheets) != 1 or sheets[0].get("name") != f"e{layout.table_number}":
        raise ValueError("Expected exactly one worksheet for the selected e-Stat table")
    relation_id = sheets[0].get(f"{REL_NS}id")
    relations = read_xml(workbook, "xl/_rels/workbook.xml.rels")
    targets = [node.get("Target") for node in relations if node.get("Id") == relation_id]
    if targets != ["worksheets/sheet1.xml"]:
        raise ValueError("Unexpected e-Stat worksheet path")
    root = read_xml(workbook, "xl/sharedStrings.xml")
    return ["".join(node.text or "" for node in item.iter(f"{XLSX_NS}t")) for item in root]


def cell_value(cell, strings):
    value = cell.findtext(f"{XLSX_NS}v")
    if cell.find(f"{XLSX_NS}f") is not None:
        raise ValueError(f"Unexpected formula in {cell.get('r')}")
    if value is None:
        return None
    kind = cell.get("t", "n")
    if kind == "s" and re.fullmatch(r"[0-9]+", value) and int(value) < len(strings):
        return strings[int(value)]
    if kind == "n" and re.fullmatch(r"[0-9]+", value):
        return int(value)
    raise ValueError(f"Unexpected XLSX cell type or value in {cell.get('r')}")


def worksheet_rows(workbook, strings, layout):
    if workbook.getinfo(SHEET_PATH).file_size > 64 * 1024 * 1024:
        raise ValueError("Unexpected size for the e-Stat worksheet")
    metadata_columns = {re.match(r"[A-Z]+", ref)[0] for ref in (
        *layout.headers, layout.survey_title_cell, layout.table_title_cell,
    )}
    data_columns = set(layout.columns)
    with workbook.open(SHEET_PATH) as stream:
        sheet = None
        for event, node in ElementTree.iterparse(stream, events=("start", "end")):
            if event == "start" and node.tag == f"{XLSX_NS}sheetData":
                sheet = node
            if event != "end" or node.tag != f"{XLSX_NS}row":
                continue
            if sheet is None:
                raise ValueError("Worksheet row outside sheet data")
            row_number = int(node.attrib["r"])
            columns = data_columns if row_number >= layout.first_data_row else metadata_columns
            cells = {}
            for cell in node.iterfind(f"{XLSX_NS}c"):
                match = re.fullmatch(r"([A-Z]{1,3})([0-9]+)", cell.attrib["r"])
                if match is None or int(match[2]) != row_number:
                    raise ValueError(f"Invalid cell reference in worksheet row {row_number}")
                column = match[1]
                if column in columns:
                    if column in cells:
                        raise ValueError(f"Duplicate worksheet cell {column}{row_number}")
                    cells[column] = cell_value(cell, strings)
            yield row_number, cells
            sheet.remove(node)


def coded_label(value, codes):
    code, _, label = value.partition("_") if isinstance(value, str) else (None, None, None)
    if not label or codes.get(code) != label:
        raise ValueError(f"Unexpected survey category {value!r}")
    return code


def mean_value(value):
    if value is None or value in MARKERS or type(value) is int and 0 <= value <= 2**53 - 1:
        return value
    raise ValueError(f"Unexpected rent value {value!r}")


def read_table(path, entry, layout):
    headers = {
        **layout.headers, layout.survey_title_cell: entry["surveyTitle"], layout.table_title_cell: entry["tableTitle"],
    }
    selected_headers = {}
    areas = {}
    counts = Counter()
    with ZipFile(path) as workbook:
        strings = shared_strings(workbook, layout)
        for number, cells in worksheet_rows(workbook, strings, layout):
            if number < layout.first_data_row:
                selected_headers.update({f"{column}{number}": value for column, value in cells.items()
                                         if f"{column}{number}" in headers})
                continue
            area_type, area, building, floor, *band_counts, value = (cells.get(column) for column in layout.columns)
            # XLSX stores a as text and the numeric geography codes as numbers.
            area_type = str(area_type)
            area_code, _, area_name = area.partition("_") if isinstance(area, str) else ("", "", "")
            if not re.fullmatch(r"[0-9]{5}", area_code) or not area_name or area_type not in AREA_TYPES:
                raise ValueError(f"{path.name} row {number}: unexpected area code, name or type")
            building_code = coded_label(building, BUILDINGS)
            floor_code = coded_label(floor, FLOOR_AREAS)
            name, kind, values, rent_band_counts = areas.setdefault(area_code, (area_name, area_type, {}, {}))
            bucket = values.setdefault(building_code, {})
            if name != area_name or kind != area_type or floor_code in bucket:
                raise ValueError(f"{path.name} row {number}: inconsistent or duplicate area/category")
            bucket[floor_code] = mean_value(value)
            try:
                rent_band_counts.setdefault(building_code, {})[floor_code] = read_rent_band_counts(band_counts)
            except ValueError as error:
                raise ValueError(f"{path.name} row {number}: {error}") from error
            if value is None:
                counts["blank"] += 1
            elif type(value) is int:
                counts["published"] += 1
                counts["zero"] += value == 0
            else:
                counts[value] += 1

    if selected_headers != headers:
        raise ValueError(f"{path.name}: table identity, dimensions, rent band count or zero-excluded mean header changed")
    if len(areas) != entry["areaCount"]:
        raise ValueError(f"{path.name}: expected {entry['areaCount']} survey areas, found {len(areas)}")
    for code, (_, _, values, _) in areas.items():
        if {building: set(floors) for building, floors in values.items()} != COMBINATIONS:
            raise ValueError(f"{path.name}: incomplete or unexpected building/floor-area coverage for {code}")
    return areas, counts


def legacy_manifest(raw_dir, reference, name):
    if reference["manifest"] != name:
        raise ValueError("Unexpected location for a 2013 workbook manifest")
    path = raw_dir / name
    manifest_bytes = path.read_bytes()
    manifest_hash = digest_bytes(manifest_bytes).hexdigest()
    if manifest_hash != reference["manifestSha256"]:
        raise ValueError(f"{path}: SHA-256 differs from the housing survey manifest")
    return path, json.loads(manifest_bytes)


def legacy_edition(raw_dir, reference, geography_reference):
    path, manifest = legacy_manifest(raw_dir, reference, "2013/manifest.json")
    if (manifest["year"] != 2013 or manifest["unit"] != UNIT
            or manifest["viewTableNumber"] != "203-1-2" or manifest["source"] != f"{ESTAT_VIEW}?sid=0003105143"):
        raise ValueError("Unexpected identity or unit for the 2013 rent table")
    records = extract_table84(path.parent, manifest)
    geo_path, geography = legacy_manifest(raw_dir, geography_reference, "2013-geographies/manifest.json")
    prefectures = {item["prefectureCode"]: item["prefectureName"] for item in manifest["archives"]}
    aggregates, area_sources, city_comparisons = extract_geographies(geo_path.parent, geography, records, prefectures)
    if records.keys() & aggregates.keys():
        raise ValueError("2013 city and aggregate tables have overlapping area codes")
    records.update(aggregates)
    counts = Counter(value for row in records.values() for floors in row["values"].values() for value in floors.values())
    archives = manifest["archives"] + geography["archives"]
    verification = {
        **{key: value for key, value in manifest.items() if key not in {"archives", "viewTableNumber"}},
        "tableNumber": "84・96・113", "source": SURVEY_RESULTS,
        "tableTitle": "建て方・延べ面積別の民営借家（専用住宅）と月額家賃（第84・96・113表）",
        "scope": "全国・都道府県・市区（特別区部の合計を含む）。",
        "defaultAreaSource": {key: manifest[key] for key in ("source", "tableNumber", "tableTitle", "viewTableNumber")},
        "areaSources": area_sources,
        "municipalArchiveSources": {
            item["prefectureCode"]: item["archiveSource"] for item in manifest["archives"]
        },
        "archiveManifest": f"data/raw/{DATASET}/{reference['manifest']}", "archiveManifestSha256": reference["manifestSha256"],
        "aggregateArchiveManifest": f"data/raw/{DATASET}/{geography_reference['manifest']}",
        "aggregateArchiveManifestSha256": geography_reference["manifestSha256"],
        "archiveCount": len(archives), "archiveBytes": sum(item["archiveBytes"] for item in archives),
        "geographyCountByAreaTypeCode": dict(Counter(row["areaTypeCode"] for row in records.values())),
        "majorCityComparisonCount": city_comparisons,
        "areaCount": len(records), "meanColumn": "AF", "rentBandCountColumns": "J:AD",
        "cellsPerArea": sum(map(len, COMBINATIONS.values())),
        "publishedValueCount": sum(count for value, count in counts.items() if type(value) is int),
        "zeroValueCount": counts[0], "blankValueCount": counts[None],
        "markerCounts": {marker: counts[marker] for marker in MARKERS},
    }
    return records, verification


def build_release(raw_dir):
    raw = json.loads((raw_dir / "manifest.json").read_text(encoding="utf-8"))
    entries = sorted(raw["sources"], key=lambda entry: entry["year"])
    if raw["dataset"] != DATASET or [entry["year"] for entry in entries] != list(LAYOUTS):
        raise ValueError("Expected exactly one source workbook per supported housing survey year")
    legacy_records, legacy_verification = legacy_edition(raw_dir, raw["legacySource"], raw["legacyGeographySource"])
    annual = defaultdict(list, {code: [row] for code, row in legacy_records.items()})
    verification = [legacy_verification]
    for entry in entries:
        year = entry["year"]
        layout = LAYOUTS[year]
        path = archived_workbook(raw_dir, entry, layout)
        areas, counts = read_table(path, entry, layout)
        for code, (name, kind, values, rent_band_counts) in areas.items():
            annual[code].append({"year": year, "areaName": name, "areaTypeCode": kind, "values": values,
                                 "rentBandCounts": rent_band_counts})
        verification.append({
            **entry, "meanColumn": layout.columns[-1], "cellsPerArea": sum(map(len, COMBINATIONS.values())),
            "rentBandCountColumns": f"{layout.columns[4]}:{layout.columns[-2]}",
            "publishedValueCount": counts["published"], "zeroValueCount": counts["zero"],
            "blankValueCount": counts["blank"], "markerCounts": {marker: counts[marker] for marker in MARKERS},
        })
    return package_release({
        "dataset": DATASET, "unit": UNIT, "years": [edition["year"] for edition in verification], "credit": raw["credit"],
        "publisher": raw["publisher"], "survey": raw["survey"], "terms": raw["terms"],
        "buildingTypes": [{"code": code, "label": label} for code, label in BUILDINGS.items()],
        "floorAreaBands": [{"code": code, "label": label} for code, label in FLOOR_AREAS.items()],
        "rentBandCountsUnit": RENT_BAND_COUNT_UNIT,
        "rentBands": RENT_BANDS,
        "markers": MARKERS, "yearlyVerification": verification,
        "methods": {
            "price": "住宅・土地統計調査の民営借家（専用住宅）の1住戸当たり1か月の平均家賃。各原表の「家賃０円を含まない」平均列の値を使用。",
            "categories": "建て方と延べ面積のコード・表記は原表に従う。「その他」の建て方は延べ面積総数のみ掲載。",
            "geography": "原表の5桁地域コードと調査年ごとの地域名・地域識別コードを保持。",
            "historicalGeography": "2013年は第113表の全国、第96表の47都道府県、第84表の988市区（特別区部の合計を含む）。原表に掲載のない地域には2013年の年次行がない。",
            "coverage": "平均の数値と原表の記号を区別し、空欄は null とする。数値0は原表の表章単位未満の集計値。原表に行がない組み合わせはキーを持たない。",
            "rentBandCounts": "同じ原表の民営借家（専用住宅）の月額家賃階級別戸数を掲載。総数は家賃０円と不詳を含む。標本調査による推計値で、四捨五入により内訳の和と総数は一致しない場合がある。数値０・原表記号・空欄を区別する。2013年の21大都市は市区の収録元である第84表の戸数を掲載する。",
        },
    }, annual)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=DATA / "raw" / DATASET)
    parser.add_argument("--output", type=Path, default=DATA / "published" / DATASET)
    args = parser.parse_args()
    try:
        manifest, payloads = build_release(args.raw)
        write_flat(args.output, manifest, payloads)
    except (OSError, ValueError, KeyError, BadZipFile, ElementTree.ParseError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    print(f"{', '.join(map(str, manifest['years']))}: {len(payloads)} areas (version {manifest['version']})")


if __name__ == "__main__":
    main()
