#!/usr/bin/env python3
"""Publish the 2025 Census comparison of population and total households on 2025 boundaries."""

import argparse
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import io
import json
from pathlib import Path
import re
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from publish_housing_rent import REL_NS, SHEET_PATH, XLSX_NS, cell_value, read_xml
from publish_land_prices import package_area_release
from publish_retail_rent import verify_flat, write_flat


DATA = Path(__file__).resolve().parents[1] / "data"
DATASET = "census-boundary-totals"
RAW = DATA / "raw" / DATASET / "2025"
PUBLISHED = DATA / "published" / DATASET
ESTAT = "https://www.e-stat.go.jp/stat-search/"
NATIONAL = "00000"
PREFECTURES = {f"{number:02}000" for number in range(1, 48)}
BOUNDARY = "2025-10-01"
COUNT_COLUMNS = "HKLQTU"
RATE_COLUMNS = "MV"
DATA_COLUMNS = "HKLMQTUV"
SOURCE_COUNTS = {"a": 48, "0": 194, "1": 21, "2": 772, "3": 926, "9": 2121}
RATE_SCALE = 100_000
ROW_FIELDS = [
    "sourceLevel", "areaName", "population2025", "population2020", "populationChange",
    "populationChangePercentScaled", "households2025", "households2020", "householdsChange",
    "householdsChangePercentScaled",
]
SOURCE_FIELDS = (
    "人口", "2020年（令和2年）の人口（組替）", "5年間の人口増減数", "5年間の人口増減率",
    "世帯数", "2020年（令和2年）の世帯数（組替）", "5年間の世帯増減数", "5年間の世帯増減率",
)


def read_source(raw_dir):
    entry = json.loads((raw_dir / "manifest.json").read_bytes())
    table_id = entry["statisticalTableId"]
    if (entry["dataset"] != DATASET or entry["table"] != "1-1" or entry["boundaryAsOf"] != BOUNDARY
            or entry["file"] != "table-1-1.xlsx" or entry["worksheet"] != "b01_01"
            or entry["dimensions"] != "A1:Y4097" or not re.fullmatch(r"[0-9]{12}", table_id)
            or entry["source"] != f"{ESTAT}files?stat_infid={table_id}"
            or entry["archiveSource"] != f"{ESTAT}file-download?statInfId={table_id}&fileKind=0"
            or entry["terms"] != "https://www.e-stat.go.jp/terms-of-use"):
        raise ValueError("Unexpected original 2025 Census table metadata")
    path = raw_dir / entry["file"]
    if not 0 < path.stat().st_size == entry["archiveBytes"] <= 2 * 1024 * 1024:
        raise ValueError("The Census source size differs from the manifest")
    data = path.read_bytes()
    if sha256(data).hexdigest() != entry["archiveSha256"]:
        raise ValueError("The Census source SHA-256 differs from the manifest")
    return entry, data


def census_cell(cell, shared, letter):
    raw = cell.findtext(f"{XLSX_NS}v")
    if letter not in DATA_COLUMNS or cell.get("t", "n") != "n" or raw is None:
        return cell_value(cell, shared)
    if cell.find(f"{XLSX_NS}f") is not None:
        raise ValueError("Unexpected formula in Census table")
    if letter in COUNT_COLUMNS and re.fullmatch(r"-?[0-9]+", raw):
        return int(raw)
    if letter in RATE_COLUMNS and re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]{1,2})?", raw):
        value = Decimal(raw) * RATE_SCALE
        scaled = value.to_integral_value(rounding=ROUND_HALF_UP)
        # Excel can store binary rounding noise on the five published decimal places.
        if abs(value - scaled) < Decimal("0.00001"):
            return int(scaled)
    raise ValueError(f"Unexpected Census numeric cell {cell.get('r')}")


def read_rows(data, entry):
    with ZipFile(io.BytesIO(data)) as workbook:
        entries = workbook.infolist()
        if (len(entries) != len({item.filename for item in entries})
                or sum(item.file_size for item in entries) > 16 * 1024 * 1024
                or workbook.getinfo(SHEET_PATH).file_size > 8 * 1024 * 1024):
            raise ValueError("Unexpected Census XLSX container size or layout")
        sheets = read_xml(workbook, "xl/workbook.xml").findall(f".//{XLSX_NS}sheet")
        relations = read_xml(workbook, "xl/_rels/workbook.xml.rels")
        if len(sheets) != 1 or sheets[0].get("name") != entry["worksheet"]:
            raise ValueError("Unexpected Census worksheet")
        targets = [node.get("Target") for node in relations if node.get("Id") == sheets[0].get(f"{REL_NS}id")]
        if targets != ["worksheets/sheet1.xml"]:
            raise ValueError("Unexpected Census worksheet relationship")
        shared = ["".join(node.text or "" for node in (
            *item.findall(f"{XLSX_NS}t"), *item.findall(f"{XLSX_NS}r/{XLSX_NS}t"),
        )) for item in read_xml(workbook, "xl/sharedStrings.xml")]
        sheet = ElementTree.fromstring(workbook.read(SHEET_PATH))
    dimension = sheet.find(f"{XLSX_NS}dimension")
    if dimension is None or dimension.get("ref") != entry["dimensions"]:
        raise ValueError("Census worksheet dimensions differ from the manifest")

    for number, row in enumerate(sheet.findall(f"{XLSX_NS}sheetData/{XLSX_NS}row"), start=1):
        if str(number) != row.get("r"):
            raise ValueError("Unexpected Census worksheet row order")
        cells = {}
        for cell in row.iterfind(f"{XLSX_NS}c"):
            ref = cell.get("r", "")
            if not ref or ref[1:] != str(number) or ref[0] in cells:
                raise ValueError(f"Invalid Census worksheet cell {ref}")
            if ref[0] in "AFG" + DATA_COLUMNS:
                cells[ref[0]] = census_cell(cell, shared, ref[0])
        yield cells


def check_comparison(code, current, previous, change, rate):
    if not (type(current) is int and current >= 0 and type(change) is int
            and (previous == "-" or (type(previous) is int and previous >= 0))):
        raise ValueError(f"{code}: invalid Census counts")
    if previous == "-":
        if rate != "-":
            raise ValueError(f"{code}: unexpected rate without a published base count")
    elif change != current - previous or (previous == 0 and rate != "-"):
        raise ValueError(f"{code}: inconsistent Census changes")
    elif previous > 0:
        expected = (Decimal(change) * 100 * RATE_SCALE / previous).to_integral_value(rounding=ROUND_HALF_UP)
        if type(rate) is not int or rate != expected:
            raise ValueError(f"{code}: inconsistent Census change rate")


def build_release(raw_dir):
    entry, data = read_source(raw_dir)
    rows = list(read_rows(data, entry))
    if (rows[0]["A"] != "【原数値】令和７年国勢調査　人口等基本集計" or not rows[1]["A"].startswith("第１－１表　")
            or "令和７年10月１日現在の市区町村の境域" not in rows[3]["A"] or not rows[4]["A"].startswith("2) ")
            or tuple(rows[9][col] for col in DATA_COLUMNS) != SOURCE_FIELDS
            or rows[11]["H"] != "0_総数" or rows[11]["Q"] != "0_総数" or rows[14]["F"] != "2025年_地域コード"):
        raise ValueError("Unexpected original Census table headings or boundary notes")

    areas = {code: {"areaCode": code, "rows": {}} for code in sorted(PREFECTURES | {NATIONAL})}
    found = Counter()
    seen = set()
    for row in rows[15:]:
        level = row["A"]
        if level not in SOURCE_COUNTS:
            raise ValueError(f"Unexpected Census geographic level {level!r}")
        found[level] += 1
        if level == "9":
            continue  # Original table note 4 identifies these as 2000-boundary rows.
        code = row["F"]
        name = re.fullmatch(r"[0-9]{4}_(.+)", row["G"])
        if not re.fullmatch(r"[0-9]{5}", code) or not name or code in seen:
            raise ValueError(f"Invalid or duplicate current Census area code {code!r}")
        seen.add(code)
        if (level == "a") != (code in areas):
            raise ValueError(f"{code}: Census geography does not match its source level")
        values = [row[col] for col in DATA_COLUMNS]
        check_comparison(code, *values[:4])
        check_comparison(code, *values[4:])
        areas[code[:2] + "000"]["rows"][code] = [level, name[1], *values]
    if found != SOURCE_COUNTS or any(code not in shard["rows"] for code, shard in areas.items()):
        raise ValueError("Unexpected geographic coverage in the original Census table")

    index = {
        "dataset": DATASET, "schemaVersion": 1, "boundaryAsOf": BOUNDARY,
        "years": [2020, 2025], "referenceDates": ["2020-10-01", BOUNDARY],
        **{key: entry[key] for key in ("source", "archiveSource", "archiveSha256", "archiveBytes", "table",
                                     "published", "worksheet", "statisticalTableId", "terms", "credit")},
        "counts": {"allRegions": len(seen), "municipalAndWards": len(seen) - len(areas),
                   "prefectures": len(PREFECTURES), "national": 1},
        "rowFields": ROW_FIELDS, "changePercentScale": RATE_SCALE,
        "units": {"population": "人", "households": "世帯", "changePercent": "％"},
        "markers": {"-": "当該数値がないもの（e-Stat表1-1-3凡例）。"},
        "sourceNotes": {"1": rows[3]["A"][3:], "2": rows[4]["A"][3:]},
        "geographies": {"a": "全国・都道府県", "0": "行政区・東京都の特別区", "1": "政令指定都市・東京都特別区部の計",
                        "2": "市", "3": "町村"},
        "geographyNote": "市・特別区部の計と各区は重複する。世帯数は一般世帯と施設等の世帯を含む総数。",
    }
    return package_area_release(index, areas)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--output", type=Path, default=PUBLISHED)
    parser.add_argument("--verify", action="store_true", help="Verify the retained publication without overwriting it")
    args = parser.parse_args()
    try:
        release = build_release(args.raw)
        (verify_flat if args.verify else write_flat)(args.output, *release)
    except (BadZipFile, ElementTree.ParseError, KeyError, OSError, ValueError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    index, payloads = release
    print(f"{index['boundaryAsOf']}: {index['counts']['allRegions']} regions in {len(payloads)} shards (version {index['version']})")


if __name__ == "__main__":
    main()
