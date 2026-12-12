#!/usr/bin/env python3
"""Publish census nighttime and daytime population from retained e-Stat tables."""

import argparse
from collections import Counter, defaultdict
import csv
from decimal import Decimal
from hashlib import file_digest
import json
from pathlib import Path
import re
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from publish_housing_rent import REL_NS, SHEET_PATH, XLSX_NS, cell_value, read_xml
from publish_land_prices import package_release
from publish_retail_rent import write_flat


DATA = Path(__file__).resolve().parents[1] / "data"
DATASET = "census-daytime"
ESTAT = "https://www.e-stat.go.jp/stat-search/"
TERMS = "https://www.e-stat.go.jp/terms-of-use"
CREDIT = "総務省統計局「国勢調査 従業地・通学地による人口・就業状態等集計」（e-Stat）をもとに街模様が加工"
SOURCES = {
    2015: ("2015-table-1.csv", "1", "000031586670", "2017-06-28", 1),
    2020: ("2020-table-1-1.xlsx", "1-1", "000032214141", "2022-07-22", 0),
}
AREA_TYPES = {"a": "全国・都道府県", "0": "行政区・東京都の特別区", "1": "政令指定都市・東京都特別区部",
              "2": "市", "3": "町村"}
COVERAGE = {
    2015: {"a": 48, "0": 198, "1": 21, "2": 770, "3": 928},
    2020: {"a": 48, "0": 198, "1": 21, "2": 772, "3": 926},
}
MARKERS = {"-": "原表の「-」（該当数値なし等）", "X": "秘匿"}
NATIONAL = "00000"
PREFECTURES = {f"{number:02d}000" for number in range(1, 48)}
TOKYO_WARDS = {f"131{number:02d}" for number in range(1, 24)}
FIELDS = ("nighttimePopulation", "daytimePopulation", "outflowPopulation", "inflowPopulation", "daytimeNighttimeRatio")
UNKNOWN_DESTINATION = "unknownDestinationResidents"
SOURCE_COLUMNS = {2015: ("F", "P", "T", "U", "V"), 2020: tuple("FRQXYW")}
UNKNOWN_DESTINATION_HEADERS = {
    "O": "0034_従業・通学市区町村「不詳・外国」",
    "P": "004_従業地・通学地「不詳」",
    "W": "102_うち従業地・通学地「不詳」又は従業・通学市区町村「不詳・外国」で当地に常住している者",
}
CSV_TITLE = "第1表　常住地又は従業地・通学地(27区分)による人口，就業者数及び通学者数(流出人口，流入人口，昼夜間人口比率－特掲) － 全国，都道府県，市区町村"
CSV_NOTE = '3) 従業・通学市区町村「不詳・外国」及び従業地・通学地「不詳」で，当地に常住している者を含む。'
XLSX_TITLE = "第１－１表　男女，年齢（5歳階級），常住地又は従業地・通学地別人口及び昼夜間人口比率－全国，都道府県，市区町村"
XLSX_NOTE = '1) 「従業地・通学地による人口（昼間人口）」には，従業・通学市区町村「不詳・外国」及び従業地・通学地「不詳」で，当地に常住している者を含む。'
XLSX_ROWS = 147_385


def read_archive(raw_dir, entry, year):
    name, table, table_id, published, file_kind = SOURCES[year]
    expected = {
        "year": year, "referenceDate": f"{year}-10-01", "archive": name, "tableNumber": table, "statisticalTableId": table_id,
        "published": published, "source": f"{ESTAT}files?stat_infid={table_id}",
        "archiveSource": f"{ESTAT}file-download?statInfId={table_id}&fileKind={file_kind}",
    }
    if any(entry.get(key) != value for key, value in expected.items()):
        raise ValueError(f"{year}: unexpected original Census table metadata")
    path = raw_dir / name
    if not 0 < path.stat().st_size == entry["archiveBytes"] <= 24 * 1024 * 1024:
        raise ValueError(f"{path}: source size differs from the manifest")
    with path.open("rb") as source:
        if file_digest(source, "sha256").hexdigest() != entry["archiveSha256"]:
            raise ValueError(f"{path}: source SHA-256 differs from the manifest")
    return path


def count(value):
    if value in (None, ""):
        return None
    if value in MARKERS:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}", value):
        value = int(value)
    if type(value) is not int or not 0 <= value < 10**9:
        raise ValueError(f"Unexpected Census population count {value!r}")
    return value


def ratio(value, year):
    if value in (None, ""):
        return None
    if value in MARKERS:
        return value
    if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,24})?(?:[Ee][+-]?[0-9]{1,2})?", str(value)):
        raise ValueError(f"Unexpected Census daytime/nighttime ratio {value!r}")
    number = Decimal(value)
    published = number.quantize(Decimal("0.0000000001") if year == 2015 else Decimal("0.00001"))
    if abs(number - published) > (0 if year == 2015 else Decimal("0.00000000001")):
        raise ValueError(f"Unexpected Census daytime/nighttime precision {value!r}")
    return published


def area_row(year, code, kind, name, values):
    if (not isinstance(code, str) or not re.fullmatch(r"(?:00|0[1-9]|[1-3][0-9]|4[0-7])[0-9]{3}", code)
            or kind not in AREA_TYPES or not isinstance(name, str) or not name.strip()
            or (kind == "a") != (code in PREFECTURES or code == NATIONAL) or (code.startswith("00") and code != NATIONAL)):
        raise ValueError(f"{year}: invalid Census area {code!r}, {kind!r}, {name!r}")
    night, day, outflow, inflow = map(count, values[:4])
    percent = ratio(values[4], year)
    if (all(type(value) is int for value in (night, day, outflow, inflow)) and night - outflow + inflow != day
            or type(night) is int and type(outflow) is int and outflow > night
            or type(day) is int and type(inflow) is int and inflow > day):
        raise ValueError(f"{year} {code}: Census daytime and flow totals do not reconcile")
    if isinstance(percent, Decimal):
        allowance = Decimal("0.00000000005" if year == 2015 else "0.000005")
        if (type(night) is not int or night <= 0 or type(day) is not int
                or abs(percent - Decimal(day) * 100 / night) > allowance):
            raise ValueError(f"{year} {code}: Census daytime/nighttime ratio does not reconcile")
        percent = float(percent)
    return code, {"year": year, "referenceDate": f"{year}-10-01", "areaName": name, "areaTypeCode": kind,
                  **dict(zip(FIELDS, (night, day, outflow, inflow, percent), strict=True))}


def unknown_destination_residents(code, row, source):
    residents = count(source.get("W"))
    if type(residents) is int:
        parts = [count(source.get(column)) for column in ("O", "P")]
        known = [value for value in parts if type(value) is int]
        if (sum(known) > residents or len(known) == len(parts) and sum(known) != residents
                or any(type(row[key]) is int and residents > row[key] for key in FIELDS[:2])):
            raise ValueError(f"2020 {code}: Census unknown destination population does not reconcile")
    return residents


def csv_rows(path):
    with path.open(encoding="cp932", newline="") as source:
        records = csv.reader(source, strict=True)
        headers = [next(records, []) for _ in range(14)]
        if ([len(row) for row in headers] != [47] * 4 + [46] + [47] * 9
                or headers[0][1] != "平成27年国勢調査従業地・通学地集計　従業地・通学地による人口・就業状態等集計（総務省統計局）"
                or headers[1][5].strip() != CSV_TITLE or headers[7][5] != CSV_NOTE
                or headers[13][2:4] != ["地域コード", "地域識別コード"]
                or (headers[13][5], headers[13][15]) != ("総数（夜間人口） (a)", "総数（昼間人口） 2)3) (k)")
                or headers[12][19:22] != ["（再掲）流出人口 (o)", "（再掲）流入人口 (p)", "（別掲）昼夜間人口比率 (q)"]):
            raise ValueError("Unexpected Census 2015 header or daytime population note")
        for number, row in enumerate(records, 15):
            if len(row) != 47 or row[0] != str(number) or row[1] != "":
                raise ValueError(f"Invalid Census 2015 CSV row {number}")
            yield area_row(2015, *row[2:5], [row[ord(col) - ord("A")] for col in SOURCE_COLUMNS[2015]])


def xlsx_summaries(path):
    with ZipFile(path) as workbook:
        entries = workbook.infolist()
        if (len({item.filename for item in entries}) != len(entries)
                or sum(item.file_size for item in entries) > 145 * 1024 * 1024
                or workbook.getinfo(SHEET_PATH).file_size > 142 * 1024 * 1024):
            raise ValueError("Unexpected Census 2020 workbook layout or size")
        sheets = read_xml(workbook, "xl/workbook.xml").findall(f".//{XLSX_NS}sheet")
        relations = read_xml(workbook, "xl/_rels/workbook.xml.rels")
        if len(sheets) != 1 or sheets[0].get("name") != "e01_01" or [
            node.get("Target") for node in relations if node.get("Id") == sheets[0].get(f"{REL_NS}id")
        ] != ["worksheets/sheet1.xml"]:
            raise ValueError("Unexpected Census 2020 worksheet")
        strings = ["".join(node.text or "" for node in (
            *item.findall(f"{XLSX_NS}t"), *item.findall(f"{XLSX_NS}r/{XLSX_NS}t"),
        )) for item in read_xml(workbook, "xl/sharedStrings.xml")]
        with workbook.open(SHEET_PATH) as stream:
            sheet = None
            number = 0
            dimensions = None
            selected = set("ABCDEOP") | set(SOURCE_COLUMNS[2020])
            row_tag = f"{XLSX_NS}row"
            for event, node in ElementTree.iterparse(stream, events=("start", "end")):
                if event == "start" and node.tag == f"{XLSX_NS}sheetData":
                    sheet = node
                elif event == "end" and node.tag == f"{XLSX_NS}dimension":
                    dimensions = node.get("ref")
                elif event == "end" and node.tag == row_tag:
                    number += 1
                    if sheet is None or node.get("r") != str(number):
                        raise ValueError("Unexpected Census 2020 worksheet row order")
                    # Only the first row of each original 3-sex by 25-age block is needed.
                    if number <= 10 or (number - 11) % 75 == 0:
                        cells = {}
                        for cell in node.iterfind(f"{XLSX_NS}c"):
                            reference = cell.get("r", "")
                            if len(reference) < 2 or reference[1:] != str(number) or reference[0] in cells:
                                raise ValueError(f"Invalid Census 2020 cell {reference!r}")
                            column = reference[0]
                            if column in selected:
                                if column == "Y" and number > 10 and cell.get("t", "n") == "n":
                                    if cell.find(f"{XLSX_NS}f") is not None:
                                        raise ValueError(f"Unexpected formula in Census 2020 cell {reference}")
                                    cells[column] = cell.findtext(f"{XLSX_NS}v")
                                else:
                                    cells[column] = cell_value(cell, strings)
                        yield number, cells
                    sheet.remove(node)
            if number != XLSX_ROWS or dimensions != f"A1:Y{XLSX_ROWS}":
                raise ValueError("Unexpected Census 2020 worksheet dimensions")


def xlsx_rows(path):
    rows = xlsx_summaries(path)
    headers = {number: cells for number, cells in (next(rows) for _ in range(10))}
    fields = SOURCE_COLUMNS[2020]
    if (headers[1].get("A") != "令和２年国勢調査　従業地・通学地による人口・就業状態等集計"
            or headers[2].get("A") != XLSX_TITLE or headers[4].get("A") != XLSX_NOTE
            or tuple(headers[10].get(col) for col in "ABCDE") != ("地域識別コード", "都道府県", "地域名", "男女", "年齢")
            or tuple(headers[8].get(col) for col in fields[:4]) != (
                "0_常住地による人口（夜間人口）", "1_従業地・通学地による人口（昼間人口）",
                "0R1_（再掲）流出人口", "1R1_（再掲）流入人口",
            ) or any(headers[8].get(col) != label for col, label in UNKNOWN_DESTINATION_HEADERS.items())
            or any(headers[9].get(col) != "人" for col in (*fields[:4], *UNKNOWN_DESTINATION_HEADERS))
            or headers[5].get("Y") != "昼夜間人口比率"):
        raise ValueError("Unexpected Census 2020 header, units or daytime population note")
    for number, row in rows:
        area = row.get("C")
        code, _, name = area.partition("_") if isinstance(area, str) else ("", "", "")
        prefecture = row.get("B")
        if ((row.get("D"), row.get("E")) != ("0_総数", "00_総数") or not isinstance(prefecture, str)
                or not prefecture.startswith(f"{code[:2]}_")):
            raise ValueError(f"Unexpected Census 2020 geography, sex or age total at row {number}")
        code, observation = area_row(2020, code, row.get("A"), name, [row.get(column) for column in fields[:-1]])
        observation[UNKNOWN_DESTINATION] = unknown_destination_residents(code, observation, row)
        yield code, observation


def build_release(raw_dir):
    manifest = json.loads((raw_dir / "manifest.json").read_bytes())
    entries = manifest["sources"]
    if (manifest["dataset"] != DATASET or manifest["terms"] != TERMS
            or [entry["year"] for entry in entries] != list(SOURCES)):
        raise ValueError("Expected the 2015 and 2020 Census daytime population originals")
    annual = defaultdict(list)
    verification = []
    for entry in entries:
        year = entry["year"]
        path = read_archive(raw_dir, entry, year)
        rows = {}
        for code, row in (csv_rows if year == 2015 else xlsx_rows)(path):
            if code in rows:
                raise ValueError(f"{year}: duplicate Census geography {code}")
            rows[code] = row
        coverage = Counter(row["areaTypeCode"] for row in rows.values())
        if coverage != COVERAGE[year] or not {NATIONAL, "13100", *PREFECTURES, *TOKYO_WARDS}.issubset(rows):
            raise ValueError(f"{year}: unexpected Census geographic coverage")
        for field in FIELDS[:2]:
            values = [rows[code][field] for code in PREFECTURES]
            if not all(type(value) is int for value in values) or sum(values) != rows[NATIONAL][field]:
                raise ValueError(f"{year}: prefecture counts do not reconcile to national {field}")
        for code, row in rows.items():
            annual[code].append(row)
        verification.append({
            **entry, "areaCount": len(rows), "areaTypeCounts": dict(coverage),
            "sourceColumns": dict(zip(FIELDS if year == 2015 else (*FIELDS, UNKNOWN_DESTINATION),
                                      SOURCE_COLUMNS[year], strict=True)),
            "tableTitle": CSV_TITLE if year == 2015 else XLSX_TITLE,
            "sourceNote": CSV_NOTE if year == 2015 else XLSX_NOTE,
        })
    return package_release({
        "dataset": DATASET, "years": list(SOURCES), "credit": CREDIT, "terms": TERMS,
        "units": {**dict.fromkeys((*FIELDS[:4], UNKNOWN_DESTINATION), "人"), FIELDS[4]: "％"},
        "markers": MARKERS, "areaTypeCodes": AREA_TYPES, "yearlyVerification": verification,
        "methods": {
            "population": "国勢調査の男女計・全年齢。常住地の人口と従業地・通学地に基づく昼間人口を各原表から収録。観光や買物等の来訪者数は含めない。",
            "flow": "原表の流出・流入人口（再掲）を収録。昼間人口には原表注記にある勤め先・通学先の不詳等の常住者を含む。",
            "unknownDestinationResidents": "2020年のみ、昼間人口のうち、従業・通学市区町村が「不詳・外国」または従業地・通学地が「不詳」で当地に常住している者を原表W列から収録する。2015年の原表にこの定義での合計欄はなく、算出しない。",
            "ratio": "原表の昼夜間人口比率（％）を使用。夜間人口と昼間人口の両方が公表された場合に、原表の桁数で比率を検算。",
            "geography": "各調査時点の地域コード、名称、地域識別コードを保持。境域の組替えは行わない。政令指定都市・東京都特別区部の計と各区は重複する。",
            "coverage": "原表の記号・空欄・数値0を区別する。原表の空欄は null。原表に掲載のない地域・年は年次行を作らない。",
        },
    }, annual)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=DATA / "raw" / DATASET)
    parser.add_argument("--output", type=Path, default=DATA / "published" / DATASET)
    args = parser.parse_args()
    try:
        write_flat(args.output, *build_release(args.raw_dir))
    except (BadZipFile, ElementTree.ParseError, csv.Error, KeyError, OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
