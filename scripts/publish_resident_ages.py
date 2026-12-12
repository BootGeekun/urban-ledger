#!/usr/bin/env python3
"""Publish January 1 all-residents age bands from retained e-Stat workbooks."""

import argparse
from collections import Counter, defaultdict
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from publish_housing_rent import REL_NS, SHEET_PATH, XLSX_NS, cell_value, read_xml
from publish_land_prices import package_release
from publish_resident_registry import (
    DATA, ESTAT, NATIONAL, TOKYO_WARD_CODES, WARD_NAME, XLRD_VERSION, area_catalog, geography_type, xls_rows,
)
from publish_retail_rent import write_flat


DATASET = "resident-ages"
RAW = Path("data/raw") / DATASET
PUBLISHED = Path("data/published") / DATASET
SHEET = "年齢別人口（市区町村別）【総計】"
TITLE = "【総計】市区町村別年齢階級別人口"
BOOK_TITLE = re.compile(
    r"(平成|令和)([0-9]+|元)年1月1日住民基本台帳年齢階級別人口（市区町村別）（総計）(?:※.+)?"
)
IDENTITY_HEADERS = ("団体コード", "都道府県名", "市区町村名", "性別")
SEXES = {"計", "男", "女"}
ABSENT = (None, "", "-", "***")


def read_source(raw_dir, entry, year):
    path = raw_dir / entry["file"]
    table_id = entry["statistical_table_id"]
    updated = date.fromisoformat(entry["catalog_release_or_updated_date"])
    if (not re.fullmatch(rf"age-{year}\.xlsx?", entry["file"]) or not re.fullmatch(r"[0-9]{12}", table_id)
            or entry["source_url"] != f"{ESTAT}file-download?statInfId={table_id}&fileKind=0"
            or entry["catalog_url"] != f"{ESTAT}files?stat_infid={table_id}"
            or entry["reference_date"] != f"{year}-01-01" or updated < date(year, 1, 1)
            or entry["catalog_table_title"] != TITLE or entry["worksheet"] != SHEET):
        raise ValueError(f"{year}: unexpected official age workbook metadata")
    if not path.is_file():
        raise ValueError(f"Missing age workbook {path}; restore it from {entry['source_url']}")
    data = path.read_bytes()
    if len(data) != entry["size_bytes"] or sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError(f"{path}: file size or SHA-256 differs from the source manifest")
    return data


def check_xlsx_container(workbook):
    entries = workbook.infolist()
    if (len(entries) != len({item.filename for item in entries})
            or sum(item.file_size for item in entries) > 16 * 1024 * 1024
            or workbook.getinfo(SHEET_PATH).file_size > 8 * 1024 * 1024):
        raise ValueError("Unexpected XLSX age workbook structure or size")
    sheets = read_xml(workbook, "xl/workbook.xml").findall(f".//{XLSX_NS}sheet")
    if len(sheets) != 1 or sheets[0].get("name") != SHEET:
        raise ValueError("Expected one official all-residents age worksheet")
    relations = read_xml(workbook, "xl/_rels/workbook.xml.rels")
    targets = [node.get("Target") for node in relations if node.get("Id") == sheets[0].get(f"{REL_NS}id")]
    if targets != ["worksheets/sheet1.xml"]:
        raise ValueError("Unexpected XLSX age worksheet path")


def xlsx_dimensions(dimension):
    match = re.fullmatch(r"A1:([VZ])([0-9]{1,5})", dimension or "")
    if match is None or not 1 <= int(match[2]) <= 10000:
        raise ValueError("Unexpected XLSX age worksheet dimensions")
    return int(match[2]), ord(match[1]) - ord("A") + 1


def workbook_layout(data, suffix):
    if suffix == "xls":
        import xlrd

        if xlrd.__version__ != XLRD_VERSION:
            raise ValueError(f"Expected xlrd {XLRD_VERSION} for the legacy age workbook")
        try:
            with xlrd.open_workbook(file_contents=data) as workbook:
                if workbook.sheet_names() != [SHEET]:
                    raise ValueError("Expected one official all-residents age worksheet")
                sheet = workbook.sheet_by_index(0)
                return sheet.nrows, sheet.ncols
        except xlrd.XLRDError as error:
            raise ValueError("Unable to read the official legacy age workbook") from error
    if suffix != "xlsx":
        raise ValueError(f"Unknown age workbook format {suffix}")
    with ZipFile(BytesIO(data)) as workbook:
        check_xlsx_container(workbook)
        if workbook.testzip() is not None:
            raise ValueError("Invalid member checksum in the age workbook")
        with workbook.open(SHEET_PATH) as sheet:
            for _, node in ElementTree.iterparse(sheet, events=("start",)):
                if node.tag == f"{XLSX_NS}dimension":
                    return xlsx_dimensions(node.get("ref"))
    raise ValueError("Missing XLSX age worksheet dimensions")


def xlsx_rows(data, entry):
    with ZipFile(BytesIO(data)) as workbook:
        check_xlsx_container(workbook)
        # Ignore phonetic annotations, which are not part of the displayed text.
        strings = ["".join(node.text or "" for node in (
            *item.findall(f"{XLSX_NS}t"), *item.findall(f"{XLSX_NS}r/{XLSX_NS}t"),
        )) for item in read_xml(workbook, "xl/sharedStrings.xml")]
        sheet = ElementTree.fromstring(workbook.read(SHEET_PATH))
    dimension = sheet.find(f"{XLSX_NS}dimension")
    height, width = xlsx_dimensions(dimension.get("ref") if dimension is not None else None)
    if (height, width) != (entry["worksheet_max_row"], entry["worksheet_max_column"]):
        raise ValueError("XLSX dimensions differ from the source manifest")
    rows = [(None,) * width for _ in range(height)]
    last_row = 0
    for row in sheet.findall(f"{XLSX_NS}sheetData/{XLSX_NS}row"):
        number = int(row.attrib["r"])
        if not last_row < number <= height:
            raise ValueError("Unexpected XLSX age row number")
        last_row = number
        cells = [None] * width
        seen = set()
        for cell in row.iterfind(f"{XLSX_NS}c"):
            ref = re.fullmatch(r"([A-Z])([0-9]+)", cell.get("r", ""))
            if not ref or int(ref[2]) != number:
                raise ValueError(f"Unexpected XLSX age cell reference in row {number}")
            column = ord(ref[1]) - ord("A")
            if column >= width or column in seen:
                raise ValueError(f"Unexpected XLSX age cell reference {ref[0]}")
            seen.add(column)
            cells[column] = cell_value(cell, strings)
        rows[number - 1] = tuple(cells)
    return rows


def check_headers(rows, entry, year):
    title = rows[0][0]
    match = BOOK_TITLE.fullmatch(title or "")
    if not match or {"平成": 1988, "令和": 2018}[match[1]] + (1 if match[2] == "元" else int(match[2])) != year:
        raise ValueError(f"{year}: expected the January 1 all-residents age table")
    legacy = entry["file"].endswith(".xls")
    bands = rows[1][5:]
    expected = [f"{start}～{start + 4}" for start in range(0, 80 if year == 2014 else 100, 5)]
    expected.append("80以上" if year == 2014 else "100以上")
    if (rows[1][4] != "総数" or tuple(label.replace("歳", "") for label in bands if isinstance(label, str))
            != tuple(expected) or len(bands) != len(expected)
            or (legacy and rows[1][:4] != IDENTITY_HEADERS)
            or (not legacy and (rows[2][:4] != IDENTITY_HEADERS or rows[2][4:] != ("人",) * (len(bands) + 1)))):
        raise ValueError(f"{year}: unexpected age bands, identity columns or units")
    return 2 if legacy else 3


def published_count(value, label):
    if value in ABSENT:
        return None
    if type(value) is not int or not 0 <= value <= 2**53 - 1:
        raise ValueError(f"{label}: unexpected official population count {value!r}")
    return value


def age_counts(row, label):
    population = published_count(row[4], label)
    ages = [published_count(value, label) for value in row[5:]]
    age0_to4, age5_to9, age10_to14 = ages[:3]
    groups = [[value for value in values if value is not None] for values in (ages[:3], ages[3:13], ages[13:])]
    age0_to14, age15_to64, age65_plus = (sum(group) if group else None for group in groups)
    subtotal = sum(sum(group) for group in groups)
    if population is not None and subtotal > population:
        raise ValueError(f"{label}: age bands exceed the official total")
    return {
        "population": population, "age0To4": age0_to4, "age5To9": age5_to9, "age10To14": age10_to14,
        "age0To14": age0_to14, "age15To64": age15_to64, "age65Plus": age65_plus,
        "unallocatedPopulation": population - subtotal if population is not None and any(groups) else None,
        "missingAgeBandCount": ages.count(None),
    }


def total_rows(rows, year):
    sources = {}
    identity = {}
    labels_by_sex = defaultdict(set)
    for row in rows:
        authority, prefecture, name, sex = row[:4]
        if (authority is None or (isinstance(authority, str) and authority.startswith("注"))) and all(
            value is None for value in row[1:]
        ):
            continue
        if authority in (None, "-") and prefecture == "合計" and name in (None, "-"):
            code = NATIONAL
        else:
            if not isinstance(authority, str) or not re.fullmatch(r"[0-9]{6}", authority):
                raise ValueError(f"{year}: invalid age authority code {authority!r}")
            code = authority[:5]
            check = sum(int(digit) * weight for digit, weight in zip(code, (6, 5, 4, 3, 2)))
            if code == NATIONAL or int(authority[-1]) != (11 - check % 11) % 10:
                raise ValueError(f"{year}: invalid age authority check digit {authority}")
            if not isinstance(prefecture, str) or not prefecture or (name is not None and not isinstance(name, str)):
                raise ValueError(f"{year} {authority}: invalid age authority name")
        if (sex not in SEXES or sex in labels_by_sex[code]
                or identity.setdefault(code, row[:3]) != row[:3]):
            raise ValueError(f"{year} {code}: inconsistent or duplicate sex row")
        labels_by_sex[code].add(sex)
        if sex == "計":
            sources[code] = row
    if NATIONAL not in sources or any(sexes != SEXES for sexes in labels_by_sex.values()):
        raise ValueError(f"{year}: incomplete national or authority sex rows")
    return sources


def summarize(data, entry, year):
    legacy = entry["file"].endswith(".xls")
    rows = (xls_rows if legacy else xlsx_rows)(data, entry)
    first_data_row = check_headers(rows, entry, year)
    sources = total_rows(rows[first_data_row:], year)
    names = {
        code: (prefecture.removesuffix("*"), name.removesuffix("*") if name else name)
        for code, (_, prefecture, name, *_) in sources.items()
    }
    cities = {(prefecture, name): code for code, (prefecture, name) in names.items() if name and name.endswith("市")}
    ward_parents = {code: cities[prefecture, match[1]]
                    for code, (prefecture, name) in names.items()
                    if (match := WARD_NAME.fullmatch(name or "")) and (prefecture, match[1]) in cities}
    designated = set(ward_parents.values())
    areas = {
        NATIONAL: {"year": year, "referenceDate": f"{year}-01-01", "areaName": "全国",
                   "geographyType": "national", **age_counts(sources[NATIONAL], f"{year} 全国")},
    }
    for code, (prefecture, name) in names.items():
        if code == NATIONAL:
            continue
        row = sources[code]
        kind = geography_type(name, prefecture, code in ward_parents, code in designated)
        if kind == "prefecture" and code[2:] != "000":
            raise ValueError(f"{year}: unexpected prefecture code {code}")
        provenance = {"authorityCode": row[0], "prefectureName": prefecture}
        if (row[1], row[2]) != (prefecture, name):
            provenance["sourceLabelMarker"] = "*"
        areas[code] = {
            "year": year, "referenceDate": f"{year}-01-01",
            "areaName": prefecture if kind == "prefecture" else name, "geographyType": kind,
            **provenance, **age_counts(row, f"{year} {code}"),
        }
    if (len(designated) != 20 or sum(row["geographyType"] == "prefecture" for row in areas.values()) != 47
            or {code for code, row in areas.items() if row["geographyType"] == "special_ward"} != TOKYO_WARD_CODES):
        raise ValueError(f"{year}: unexpected national age geography coverage")
    return areas


def build_release(raw_dir):
    raw = json.loads((raw_dir / "manifest.json").read_bytes())
    entries = sorted(raw["files"], key=lambda entry: entry["reference_date"])
    years = list(range(raw["from"], raw["through"] + 1))
    if (raw["dataset"] != DATASET or not years or years[0] != 2014
            or [entry["reference_date"] for entry in entries] != [f"{year}-01-01" for year in years]):
        raise ValueError("Expected one consecutive January 1 age workbook per year beginning in 2014")
    annual = defaultdict(list)
    verification = []
    for year, entry in zip(years, entries):
        areas = summarize(read_source(raw_dir, entry, year), entry, year)
        for code, row in areas.items():
            annual[code].append(row)
        verification.append({
            "year": year, "referenceDate": entry["reference_date"],
            "source": entry["catalog_url"], "archiveSource": entry["source_url"],
            "archive": entry["file"], "archiveSha256": entry["sha256"], "archiveBytes": entry["size_bytes"],
            "statisticalTableId": entry["statistical_table_id"],
            "publishedOrUpdated": entry["catalog_release_or_updated_date"],
            "areaCount": len(areas), "geographyCounts": dict(Counter(row["geographyType"] for row in areas.values())),
            "missingPopulationAreaCount": sum(row["population"] is None for row in areas.values()),
            "missingAgeBandAreaCount": sum(row["missingAgeBandCount"] > 0 for row in areas.values()),
            "positiveUnallocatedAreaCount": sum((row["unallocatedPopulation"] or 0) > 0 for row in areas.values()),
        })
    catalog = area_catalog(annual)
    index = {
        "dataset": DATASET, "schemaVersion": 1, "years": years, "unit": "人",
        "source": raw["source"], "credit": raw["credit"], "survey": raw["survey"],
        "terms": raw["e_stat_terms"]["url"], "license": raw["e_stat_terms"]["license_url"],
        "catalog": {"path": "catalog.json", "sha256": sha256(catalog).hexdigest()},
        "yearlyVerification": verification,
        "methods": {
            "population": "各年1月1日の住民基本台帳年齢階級別人口の総計（日本人住民・外国人住民）の男女計行。男女別の値から合算しない。",
            "ageBands": "原表の公表階級を0〜14歳、15〜64歳、65歳以上に集計。非公表や欠測の階級は数値を補わず、公表階級がない年齢区分はnull。",
            "childAgeBands": "0〜4歳、5〜9歳、10〜14歳は原表の各公表値を収録。欠測はnull。数値のある階級を合計すると0〜14歳の公表内訳になる。",
            "unallocated": "総数と公表年齢階級合計の差。総数または全階級が欠測ならnull。差を非公表・不詳に分解せず、年齢区分への配分もしない。",
            "geography": "団体コードのチェック数字を除いた5桁コードと各年の名称を使用。全国は00000。名称に付く原表の注記記号はsourceLabelMarkerに記録。",
            "coverage": "原表にない地域・年は収録しない。東京都特別区は各区を個別収録。行政区再編前後の異なるコードは別系列。",
        },
    }
    return (*package_release(index, annual), catalog)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=DATA.parent / RAW)
    parser.add_argument("--output", type=Path, default=DATA.parent / PUBLISHED)
    args = parser.parse_args()
    try:
        manifest, payloads, catalog = build_release(args.raw)
        write_flat(args.output, manifest, payloads, catalog=catalog)
        print(f"{manifest['years'][0]}–{manifest['years'][-1]}: {len(payloads)} areas (version {manifest['version']})")
    except (OSError, ValueError, KeyError, BadZipFile, ElementTree.ParseError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
