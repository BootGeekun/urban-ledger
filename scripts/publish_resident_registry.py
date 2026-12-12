#!/usr/bin/env python3
"""Publish January 1 population and households and prior-year movements from e-Stat."""

import argparse
import io
import json
import re
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from extract_housing_rent_2013 import XLRD_INSTALL, XLRD_VERSION
from publish_housing_rent import REL_NS, SHEET_PATH, XLSX_NS, cell_value, read_xml
from publish_land_prices import package_release
from publish_retail_rent import json_bytes, write_flat


DATA = Path(__file__).resolve().parents[1] / "data"
DATASET = "resident-registry"
ESTAT = "https://www.e-stat.go.jp/stat-search/"
STOCK_TITLE = re.compile(r"(平成|令和)([0-9]+|元)年1月1日住民基本台帳人口・世帯数")
WARD_NAME = re.compile(r"(.+市).+区(?:（[^（）]+）)?")
MARKER = "***"
NATIONAL = "00000"
TOKYO_WARDS = "13100"
TOKYO_WARD_CODES = {f"131{number:02d}" for number in range(1, 24)}
MOVEMENT_LABELS = (
    "転入者数（国内）", "転入者数（国外）", "転入者数（計）", "出生者数", "その他（計）", "計（Ａ）",
    "転出者数（国内）", "転出者数（国外）", "転出者数（計）", "死亡者数", "その他（計）", "計（Ｂ）",
)
MOVEMENT_COUNTS = (
    "births", "deaths", "naturalChange", "inMoves", "outMoves",
    "otherEntries", "otherRemovals", "socialChange", "totalChange",
)
MOVE_BREAKDOWN_COUNTS = ("inMovesDomestic", "inMovesAbroad", "outMovesDomestic", "outMovesAbroad")


def read_source(raw_dir, entry, year):
    file = entry["file"]
    stat_id = entry["statistical_table_id"]
    url = f"{ESTAT}file-download?statInfId={stat_id}&fileKind=0"
    if (not re.fullmatch(rf"juki{year}\.xlsx?", file) or not re.fullmatch(r"[0-9]{12}", stat_id)
            or entry["source_url"] != url or not entry["catalog_url"].startswith(f"{ESTAT}files?")
            or f"stat_infid={stat_id}" not in entry["catalog_url"]
            or entry["reference_date"] != f"{year}-01-01"):
        raise ValueError(f"{year}: unexpected nationwide stock table source metadata")
    path = raw_dir / file
    if not path.is_file():
        raise ValueError(f"Missing source workbook {path}; restore the pinned original from {url}")
    if path.stat().st_size != entry["size_bytes"]:
        raise ValueError(f"{path}: file size or SHA-256 differs from the source manifest")
    data = path.read_bytes()
    if len(data) != entry["size_bytes"] or sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError(f"{path}: file size or SHA-256 differs from the source manifest")
    return data


def read_pinned_source(raw_dir, year, digest):
    """Read the exact approved edition, including editions moved aside by a correction."""
    if type(year) is not int or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid resident registry edition pin")
    reference = f"{year}-01-01"
    catalog = json.loads((raw_dir / "manifest.json").read_bytes())
    current = [entry for entry in catalog["files"] if entry["reference_date"] == reference]
    if len(current) > 1:
        raise ValueError(f"{year}: ambiguous current resident registry edition")
    if current and current[0]["sha256"] == digest:
        return current[0], read_source(raw_dir, current[0], year)

    revision = raw_dir / "revisions" / str(year) / digest
    revision_manifest = revision / "manifest.json"
    if not revision_manifest.is_file():
        raise ValueError(f"{year}: pinned resident registry edition {digest} is missing")
    entry = json.loads(revision_manifest.read_bytes())
    if entry["sha256"] != digest or entry["reference_date"] != reference:
        raise ValueError(f"{year}: retained revision manifest does not match the resident registry edition pin")
    return entry, read_source(revision, entry, year)


def xls_rows(data, entry):
    try:
        import xlrd
    except ModuleNotFoundError as error:
        if error.name != "xlrd":
            raise
        raise ValueError(f"The archived XLS workbooks require xlrd {XLRD_VERSION}. Install it with {XLRD_INSTALL}") from error
    if xlrd.__version__ != XLRD_VERSION:
        raise ValueError(f"Expected xlrd {XLRD_VERSION}. Install it with {XLRD_INSTALL}")
    try:
        with xlrd.open_workbook(file_contents=data) as book:
            sheet = book.sheet_by_name(entry["worksheet"])
            if (sheet.nrows, sheet.ncols) != (entry["worksheet_max_row"], entry["worksheet_max_column"]):
                raise ValueError("XLS dimensions differ from the source manifest")
            return [tuple(
                None if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK)
                else int(cell.value) if cell.ctype == xlrd.XL_CELL_NUMBER and cell.value.is_integer()
                else cell.value for cell in row
            ) for row in sheet.get_rows()]
    except xlrd.XLRDError as error:
        raise ValueError(f"{entry['file']}: {error}") from error


def registry_cell_value(cell, strings, column):
    if column in "TVX" and cell.get("t", "n") == "n" and cell.find(f"{XLSX_NS}f") is None:
        raw = cell.findtext(f"{XLSX_NS}v")
        if raw and re.fullmatch(r"-[0-9]+", raw):
            return int(raw)
    return cell_value(cell, strings)


def xlsx_rows(data, entry):
    with ZipFile(io.BytesIO(data)) as workbook:
        sheets = read_xml(workbook, "xl/workbook.xml").findall(f".//{XLSX_NS}sheet")
        if len(sheets) != 1 or sheets[0].get("name") != entry["worksheet"]:
            raise ValueError("Unexpected XLSX stock sheet")
        relations = read_xml(workbook, "xl/_rels/workbook.xml.rels")
        targets = [node.get("Target") for node in relations if node.get("Id") == sheets[0].get(f"{REL_NS}id")]
        if targets != ["worksheets/sheet1.xml"] or workbook.getinfo(SHEET_PATH).file_size > 8 * 1024 * 1024:
            raise ValueError("Unexpected XLSX stock sheet path or size")
        # The workbooks store furigana under rPh. Only t and r/t are the displayed cell text.
        strings = ["".join(node.text or "" for node in (
            *item.findall(f"{XLSX_NS}t"), *item.findall(f"{XLSX_NS}r/{XLSX_NS}t"),
        )) for item in read_xml(workbook, "xl/sharedStrings.xml")]
        sheet = ElementTree.fromstring(workbook.read(SHEET_PATH))
    dim = sheet.find(f"{XLSX_NS}dimension")
    length, width = entry["worksheet_max_row"], entry["worksheet_max_column"]
    if dim is None or width != 25 or dim.get("ref") != f"A1:Y{length}":
        raise ValueError("XLSX dimensions differ from the source manifest")
    columns = "ABCDEFGHIJKLMNOPQRSTUVWXY"
    rows = [(None,) * len(columns) for _ in range(length)]
    last_row = 0
    for row in sheet.findall(f"{XLSX_NS}sheetData/{XLSX_NS}row"):
        number = int(row.attrib["r"])
        if not last_row < number <= length:
            raise ValueError("Unexpected XLSX row number")
        last_row = number
        cells = {}
        for cell in row.iterfind(f"{XLSX_NS}c"):
            reference = cell.attrib["r"]
            # The published counts do not use the three percentage columns.
            if reference[1:] == str(number) and reference[0] in columns and (number <= 6 or reference[0] not in "UWY"):
                if reference[0] in cells:
                    raise ValueError(f"Duplicate XLSX cell {reference}")
                cells[reference[0]] = registry_cell_value(cell, strings, reference[0])
        rows[number - 1] = tuple(cells.get(column) for column in columns)
    return rows


def check_headers(rows, entry, year):
    title = rows[0][0]
    match = STOCK_TITLE.match(title or "")
    if not match or title != entry["edition"] or (
        {"平成": 1988, "令和": 2018}[match[1]] + (1 if match[2] == "元" else int(match[2])) != year
    ):
        raise ValueError(f"{year}: unexpected January 1 stock table title")
    legacy = entry["file"].endswith(".xls")
    units = rows[1] if legacy else rows[5]
    headers, details, total_row = (2, 3, 4) if legacy else (3, 4, 6)
    if (units[:3] != ("団体コード", "都道府県名", "市区町村名")
            or rows[headers][3] != "人口" or rows[headers][6] != "世帯数"
            or rows[details][3:6] != ("男", "女", "計") or rows[total_row][1] != "合計"
            or (not legacy and rows[2][3:9] != (f"{year}年",) * 4 + (f"{year - 1}年",) * 2)):
        raise ValueError(f"{year}: unexpected stock or prior-year table headers")
    movement_era_year = rows[1][7]
    prior = re.fullmatch(r"(平成|令和)([0-9]+|元)年", movement_era_year or "")
    movement_period = "平成31年1月1日から令和元年12月31日まで" if year == 2020 else "1月1日から同年12月31日まで"
    change_word = "増加" if year == 2014 else "増減"
    change_labels = (
        "増減数(Ａ)-(Ｂ)", f"{change_word}率", f"自然{change_word}数", f"自然{change_word}率",
        f"社会{change_word}数", f"社会{change_word}率",
    )
    if (not prior or {"平成": 1988, "令和": 2018}[prior[1]] + (1 if prior[2] == "元" else int(prior[2])) != year - 1
            or f"、{movement_era_year}（{movement_period}）人口動態" not in title
            or rows[headers][7] != "住民票記載数" or rows[headers][13] != "住民票消除数"
            or rows[details][7:19] != MOVEMENT_LABELS or rows[headers][19:25] != change_labels
            or (not legacy and (rows[2][7:25] != (f"{year - 1}年",) * 18
                or rows[details][19:25] != change_labels or units[7:25] != ("人",) * 13 + ("％", "人", "％", "人", "％")))):
        raise ValueError(f"{year}: unexpected population movement columns or calendar year")
    return total_row


def counts(population, households, label):
    if not all(type(value) is int and 0 <= value <= 2**53 - 1 for value in (population, households)):
        raise ValueError(f"{label}: unexpected official population or household count")
    return population, households


def movement_counts(row, year, label):
    if row[7:20] + row[21:24:2] == (MARKER,) * 15:
        return None
    in_domestic, in_abroad, in_moves, births, other_entries, additions = row[7:13]
    out_domestic, out_abroad, out_moves, deaths, other_removals, removals = row[13:19]
    total, natural, social = row[19:24:2]
    if (not all(type(value) is int and 0 <= value <= 2**53 - 1 for value in row[7:19])
            or not all(type(value) is int and abs(value) <= 2**53 - 1 for value in (total, natural, social))):
        raise ValueError(f"{label}: unexpected population movement count")
    if (in_moves != in_domestic + in_abroad or out_moves != out_domestic + out_abroad
            or additions != in_moves + births + other_entries or removals != out_moves + deaths + other_removals
            or total != additions - removals or natural != births - deaths
            or social != in_moves - out_moves + other_entries - other_removals or total != natural + social):
        raise ValueError(f"{label}: population movement totals do not reconcile")
    return {
        "year": year - 1,
        **dict(zip(MOVEMENT_COUNTS, (
            births, deaths, natural, in_moves, out_moves, other_entries, other_removals, social, total,
        ))),
        **dict(zip(MOVE_BREAKDOWN_COUNTS, (in_domestic, in_abroad, out_domestic, out_abroad))),
    }


def authority_rows(rows, year):
    source_rows = {}
    prefectures = {}
    for row in rows:
        code, prefecture, name, _, _, population, households = row[:7]
        if (code is None or str(code).startswith("注")) and prefecture is None and name is None:
            continue
        if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
            raise ValueError(f"{year}: invalid authority code {code!r}")
        weighted = sum(int(digit) * weight for digit, weight in zip(code[:5], (6, 5, 4, 3, 2)))
        if int(code[-1]) != (11 - weighted % 11) % 10 or code[:5] in source_rows:
            raise ValueError(f"{year}: invalid check digit or duplicate authority code {code}")
        movement = movement_counts(row, year, f"{year} {code}")
        source_rows[code[:5]] = (code, prefecture, name, population, households, movement)
        if name in (None, "-"):
            if not prefecture or prefecture in prefectures or code[2:5] != "000":
                raise ValueError(f"{year}: unexpected prefecture row {code}")
            prefectures[prefecture] = counts(population, households, prefecture)
    return source_rows, prefectures


def row_payload(year, name, kind, population, households, movement, source_kind="official", **provenance):
    return {
        "year": year, "referenceDate": f"{year}-01-01", "areaName": name, "geographyType": kind,
        "population": population, "households": households, "sourceKind": source_kind, "movement": movement, **provenance,
    }


def geography_type(name, prefecture, is_ward, is_designated):
    if name in (None, "-"):
        return "prefecture"
    if name.endswith("郡"):
        return "county"
    if name == "島しょ":
        return "islands"
    if is_ward:
        return "designated_city_ward"
    if is_designated:
        return "designated_city"
    if prefecture == "東京都" and name.endswith("区"):
        return "special_ward"
    if name.endswith(("市", "町", "村")):
        return "municipality"
    raise ValueError(f"Unknown registry area {prefecture} {name}")


def totals(pairs):
    return sum(pair[0] for pair in pairs), sum(pair[1] for pair in pairs)


def sum_movements(items, year):
    if any(row is None for row in items):
        return None
    keys = MOVEMENT_COUNTS + MOVE_BREAKDOWN_COUNTS
    return {"year": year - 1, **{key: sum(row[key] for row in items) for key in keys}}


def summarize(data, entry, year):
    loader = xls_rows if entry["file"].endswith(".xls") else xlsx_rows
    rows = loader(data, entry)
    total_row = check_headers(rows, entry, year)
    national = counts(*rows[total_row][5:7], f"{year} national total")
    national_movement = movement_counts(rows[total_row], year, f"{year} national total")
    source_rows, prefectures = authority_rows(rows[total_row + 1:], year)
    if NATIONAL in source_rows or TOKYO_WARDS in source_rows:
        raise ValueError(f"{year}: unexpected source authority code for the national or Tokyo ward total")
    cities = {(prefecture, name): code for code, (_, prefecture, name, *_stock) in source_rows.items()
              if name and name.endswith("市")}
    ward_parents = {code: cities[prefecture, match[1]]
                    for code, (_, prefecture, name, *_stock) in source_rows.items()
                    if (match := WARD_NAME.fullmatch(name or "")) and (prefecture, match[1]) in cities}
    designated = set(ward_parents.values())
    if len(prefectures) != 47 or len(designated) != 20:
        raise ValueError(f"{year}: expected 47 prefectures and 20 designated cities")

    areas = {NATIONAL: row_payload(year, "全国", "national", *national, national_movement)}
    prefecture_members = defaultdict(list)
    ward_members = defaultdict(list)
    for code, (authority, prefecture, name, population, households, movement) in source_rows.items():
        kind = geography_type(name, prefecture, code in ward_parents, code in designated)
        area_name = prefecture if kind == "prefecture" else name
        provenance = {"prefectureName": prefecture, "authorityCode": authority}
        if (population, households) == (MARKER, MARKER) and kind == "designated_city_ward" and name.endswith("（再編前）"):
            areas[code] = row_payload(year, area_name, kind, None, None, movement, **provenance, sourceMarker=MARKER)
            continue
        values = counts(population, households, f"{year} {prefecture} {area_name}")
        if kind == "designated_city_ward":
            ward_members[ward_parents[code]].append(values)
        elif kind in ("designated_city", "special_ward", "municipality"):
            prefecture_members[prefecture].append(values)
        areas[code] = row_payload(year, area_name, kind, *values, movement, **provenance)

    if {name: totals(members) for name, members in prefecture_members.items()} != prefectures:
        raise ValueError(f"{year}: municipality sums differ from the official prefecture totals")
    if totals(prefectures.values()) != national:
        raise ValueError(f"{year}: prefecture sums differ from the official national total")
    for code in designated:
        if totals(ward_members[code]) != source_rows[code][3:5]:
            raise ValueError(f"{year}: ward sum differs from the official city total for {code}")
    if {code for code, row in areas.items() if row["geographyType"] == "special_ward"} != TOKYO_WARD_CODES:
        raise ValueError(f"{year}: expected exactly the 23 official Tokyo ward rows")
    tokyo = totals([(areas[code]["population"], areas[code]["households"]) for code in TOKYO_WARD_CODES])
    tokyo_movement = sum_movements([areas[code]["movement"] for code in TOKYO_WARD_CODES], year)
    areas[TOKYO_WARDS] = row_payload(year, "東京都特別区部", "special_ward_area", *tokyo, tokyo_movement,
                                  source_kind="sum", prefectureName="東京都")
    return areas


def area_catalog(annual):
    entries = []
    for code, rows in sorted(annual.items()):
        last = rows[-1]
        entry = {key: last[key] for key in ("areaName", "prefectureName", "geographyType") if key in last}
        entries.append({"areaCode": code, "firstYear": rows[0]["year"], "lastYear": last["year"], **entry})
    return json_bytes({"areas": entries})


def build_release(raw_dir):
    raw = json.loads((raw_dir / "manifest.json").read_bytes())
    entries = sorted(raw["files"], key=lambda entry: entry["reference_date"])
    years = list(range(raw["from"], raw["through"] + 1))
    if (raw["dataset"] != DATASET or not years or years[0] != 2014
            or [entry["reference_date"] for entry in entries] != [f"{year}-01-01" for year in years]):
        raise ValueError("Expected one consecutive January 1 stock workbook per year beginning in 2014")
    annual = defaultdict(list)
    verification = []
    for year, entry in zip(years, entries):
        areas = summarize(read_source(raw_dir, entry, year), entry, year)
        for code, row in areas.items():
            annual[code].append(row)
        edition = {
            "year": year, "referenceDate": entry["reference_date"], "source": entry["catalog_url"],
            "archiveSource": entry["source_url"], "archive": entry["file"], "archiveSha256": entry["sha256"],
            "archiveBytes": entry["size_bytes"], "statisticalTableId": entry["statistical_table_id"],
            "areaCount": len(areas), "geographyCounts": dict(Counter(row["geographyType"] for row in areas.values())),
            "officialAreaCount": sum(row["sourceKind"] == "official" for row in areas.values()),
            "unpublishedAreaCount": sum("sourceMarker" in row for row in areas.values()),
            "movementYear": year - 1, "movementAreaCount": sum(row["movement"] is not None for row in areas.values()),
            "unpublishedMovementAreaCount": sum(row["movement"] is None for row in areas.values()),
        }
        if "retrieved_at" in entry:
            edition["retrievedAt"] = entry["retrieved_at"]
        verification.append(edition)
    catalog = area_catalog(annual)
    index = {
        "dataset": DATASET, "years": years, "units": {"population": "人", "households": "世帯"},
        "source": raw["source"], "credit": raw["credit"], "survey": raw["survey"],
        "terms": raw["e_stat_terms"]["url"], "license": raw["e_stat_terms"]["license_url"],
        "catalog": {"path": "catalog.json", "sha256": sha256(catalog).hexdigest()},
        "markers": {MARKER: "公表値なし"}, "yearlyVerification": verification,
        "methods": {
            "stock": "各年1月1日の総計（日本人住民・外国人住民）の人口と世帯数。人口は原表の「計」、世帯数は原表の当年欄を使用。数値0は住民基本台帳上の登録数。",
            "movement": "各基準日の前年1月1日から12月31日までの総計。転入・転出は国内・国外の内訳と計を収録。国内・国外は移動元・移動先の区分で、住民の国籍を示さない。自然増減は出生－死亡、社会増減は転入－転出＋その他記載－その他消除。行政区域変更等により人口の基準日間の差と一致しない場合がある。",
            "geography": "団体コードのチェック数字を除いた5桁コードと各年の原表名称を保持。全国は00000。行政区域再編前後の異なるコードは別系列。",
            "coverage": "公表値のない原表行の数値は null。原表に行のない地域・年には年次行がない。",
            "aggregation": "全国・都道府県・市区町村・郡・島しょは原表値。東京都特別区部（13100）は23特別区の原表値を合算。合算した転入・転出は区相互の移動を含むため、特別区部の内外をまたいだ移動の件数とは異なる。",
        },
    }
    return (*package_release(index, annual), catalog)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=DATA / "raw" / DATASET)
    parser.add_argument("--output", type=Path, default=DATA / "published" / DATASET)
    args = parser.parse_args()
    try:
        manifest, payloads, catalog = build_release(args.raw)
        write_flat(args.output, manifest, payloads, catalog=catalog)
    except (OSError, ValueError, KeyError, BadZipFile, ElementTree.ParseError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    years = manifest["years"]
    print(f"{years[0]}–{years[-1]}: {len(payloads)} areas (version {manifest['version']})")


if __name__ == "__main__":
    main()
