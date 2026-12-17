#!/usr/bin/env python3
"""Publish 2021 Economic Census major industries from retained e-Stat files."""

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
from string import ascii_uppercase
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from lxml import etree

from publish_housing_rent import REL_NS, SHEET_PATH, XLSX_NS, cell_value, read_xml
from publish_retail_rent import json_bytes


DATA = Path(__file__).resolve().parents[1] / "data"
DATASET = "economic-census"
SCHEMA_VERSION = 1
REFERENCE_DATE = "2021-06-01"
PUBLISHED = "2023-06-27"
SURVEY = "令和３年経済センサス‐活動調査　事業所に関する集計－産業横断的集計－事業所数、従業者数"
ESTAT = "https://www.e-stat.go.jp/stat-search/"
TERMS = "https://www.e-stat.go.jp/terms-of-use"
CREDIT = "総務省・経済産業省「令和3年経済センサス‐活動調査」（e-Stat）をもとに街模様が加工"
SOURCE_NOTES = "https://www.stat.go.jp/data/e-census/2021/kekka/pdf/k_riyou.pdf"
NATIONAL = "00000"
PREFECTURES = tuple(f"{number:02d}" for number in range(1, 48))
PREFECTURE_AREAS = {f"{code}000" for code in PREFECTURES}
AREA_TYPES = {
    "a": "全国・都道府県", "0": "政令指定都市の行政区・東京都の特別区・境界未定地域",
    "1": "政令指定都市・東京都特別区部", "2": "その他の市", "3": "町村",
}
AREA_COUNTS = {"a": 48, "0": 199, "1": 21, "2": 772, "3": 926}
MARKERS = {
    "-": "該当数値なし、または分母が0のため計算できない",
    "－": "該当数値なし、または分母が0のため計算できない",
    "X": "秘匿（差引きによる判明を防ぐ追加の秘匿を含む）",
    "．．．": "未調査", "…": "未調査",
}
MAJOR_INDUSTRIES = tuple(ascii_uppercase[:19])
TOTAL = "AS"
GEOGRAPHY_HEADER = ("地域識別コード", "地域区分")
IDENTITY = {"dataset": DATASET, "schemaVersion": SCHEMA_VERSION, "referenceDate": REFERENCE_DATE}


@dataclass(frozen=True)
class Table:
    number: str
    stat_id: str
    sheet: str
    title: str
    width: int
    height: int

    @property
    def archive(self):
        return f"table-{self.number}.xlsx"


SUMMARY = Table(
    "1-1", "000040067800", "b1_001_1",
    "第１－１表　経営組織(2区分)別全事業所数、男女別従業者数、1km2当たり事業所数及び従業者数－全国、都道府県、郡・支庁等、市区町村",
    11, 4590,
)
ESTABLISHMENTS = Table(
    "9-1A", "000040067884", "b1_009_1a", "第９－１Ａ表　産業(小分類)別全事業所数－全国、都道府県、市区町村", 771, 1975,
)
EMPLOYEES = Table(
    "9-1B", "000040067885", "b1_009_1b", "第９－１Ｂ表　産業(小分類)別従業者数－全国、都道府県、市区町村", 771, 1975,
)
TABLES = (SUMMARY, ESTABLISHMENTS, EMPLOYEES)


def archived_tables(raw_dir):
    manifest = json.loads((raw_dir / "manifest.json").read_bytes())
    expected = {
        "dataset": DATASET, "referenceDate": REFERENCE_DATE, "published": PUBLISHED,
        "survey": SURVEY, "terms": TERMS, "credit": CREDIT, "sourceNotes": SOURCE_NOTES,
    }
    sources = manifest["sources"]
    if any(manifest.get(key) != value for key, value in expected.items()) or len(sources) != len(TABLES):
        raise ValueError("Unexpected Economic Census manifest")
    for entry, table in zip(sources, TABLES, strict=True):
        original = {
            "tableNumber": table.number, "statisticalTableId": table.stat_id, "archive": table.archive,
            "source": f"{ESTAT}files?stat_infid={table.stat_id}",
            "archiveSource": f"{ESTAT}file-download?statInfId={table.stat_id}&fileKind=0",
        }
        retrieved = datetime.fromisoformat(entry["retrievedAt"])
        if any(entry.get(key) != value for key, value in original.items()) or retrieved.utcoffset() is None:
            raise ValueError(f"Unexpected original metadata for Economic Census table {table.number}")
        path = raw_dir / table.archive
        if path.is_symlink() or not 0 < path.stat().st_size == entry["archiveBytes"] <= 16 * 1024 * 1024:
            raise ValueError(f"Size differs from the archived workbook manifest: {path}")
        with path.open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != entry["archiveSha256"]:
                raise ValueError(f"SHA-256 differs from the archived workbook manifest: {path}")
    return sources


def column_name(index):
    """Translate a zero-based column index to an XLSX column name."""
    letters = ""
    number = index + 1
    while number:
        number, digit = divmod(number - 1, 26)
        letters = ascii_uppercase[digit] + letters
    return letters


def workbook_strings(book, table):
    members = book.infolist()
    if len({entry.filename for entry in members}) != len(members) or sum(
        entry.file_size for entry in members
    ) > 64 * 1024 * 1024:
        raise ValueError(f"Unexpected XLSX members or size for table {table.number}")
    sheets = read_xml(book, "xl/workbook.xml").findall(f".//{XLSX_NS}sheet")
    if len(sheets) != 1 or sheets[0].get("name") != table.sheet:
        raise ValueError(f"Unexpected worksheet for Economic Census table {table.number}")
    relations = read_xml(book, "xl/_rels/workbook.xml.rels")
    targets = [node.get("Target") for node in relations if node.get("Id") == sheets[0].get(f"{REL_NS}id")]
    if targets != ["worksheets/sheet1.xml"]:
        raise ValueError(f"Unexpected sheet relationship for Economic Census table {table.number}")
    return ["".join(node.text or "" for node in (*item.findall(f"{XLSX_NS}t"), *item.findall(f"{XLSX_NS}r/{XLSX_NS}t")))
            for item in read_xml(book, "xl/sharedStrings.xml")]


def sheet_rows(path, table):
    """Stream one checked worksheet, freeing each row after it is read."""
    row_tag, dimension_tag = f"{XLSX_NS}row", f"{XLSX_NS}dimension"
    dimension = f"A1:{column_name(table.width - 1)}{table.height}"
    with ZipFile(path) as book:
        strings = workbook_strings(book, table)
        with book.open(SHEET_PATH) as stream:
            number = 0
            checked_dimension = False
            for _, node in etree.iterparse(stream, tag=(dimension_tag, row_tag), no_network=True, resolve_entities=False):
                if node.tag == dimension_tag:
                    if checked_dimension or node.get("ref") != dimension:
                        raise ValueError(f"Unexpected worksheet dimensions for table {table.number}")
                    checked_dimension = True
                    continue
                number += 1
                if (not checked_dimension or node.get("r") != str(number)
                        or node.getparent().tag != f"{XLSX_NS}sheetData"):
                    raise ValueError(f"Unexpected worksheet row order for table {table.number}")
                yield number, node, strings
                node.clear()
                while node.getprevious() is not None:
                    del node.getparent()[0]
            if number != table.height:
                raise ValueError(f"Unexpected row count for table {table.number}")


def first_rows(rows, end, table):
    headers = {}
    selected = {1, 2, 6, 7, 8, 9}
    for _ in range(end):
        number, row, strings = next(rows)
        if number in selected:
            headers[number] = {cell.get("r"): cell_value(cell, strings) for cell in row}
    if headers[1].get("A1") != SURVEY or headers[2].get("A2") != table.title:
        raise ValueError(f"Unexpected heading for table {table.number}")
    return headers


def column_positions(indices):
    return tuple((index, column_name(index)) for index in indices)


def read_cells(number, row, strings, positions, width):
    if len(row) != width:
        raise ValueError(f"Unexpected cell count on row {number}")
    fields = []
    for index, column in positions:
        cell = row[index]
        if cell.tag != f"{XLSX_NS}c" or cell.get("r") != f"{column}{number}":
            raise ValueError(f"Unexpected cell location on row {number}: {column}")
        fields.append(cell_value(cell, strings))
    return fields


def count(value):
    if value is None or isinstance(value, str) and value in MARKERS:
        return value
    if type(value) is not int or not 0 <= value < 10**9:
        raise ValueError(f"Unexpected Economic Census count: {value!r}")
    return value


def area_identity(kind, region):
    match = re.fullmatch(r"((?:00|0[1-9]|[1-3][0-9]|4[0-7])[0-9]{3})_(\S(?:.*\S)?)", region or "")
    if not match or kind not in AREA_TYPES and kind != "c":
        raise ValueError(f"Unexpected Economic Census area: {kind!r}, {region!r}")
    code, name = match.groups()
    if (kind == "a") != (code in PREFECTURE_AREAS or code == NATIONAL) or (code.startswith("00") and code != NATIONAL):
        raise ValueError(f"Unexpected Economic Census area type: {code}, {kind}")
    return code, (kind, name)


def summary_rows(path):
    rows = sheet_rows(path, SUMMARY)
    headers = first_rows(rows, 8, SUMMARY)
    if (
        tuple(headers[8].get(f"{col}8") for col in "ABC") != (*GEOGRAPHY_HEADER, "経営組織")
        or tuple(headers[6].get(f"{col}6") for col in "DEF") != (
            "事業所数（事業内容等不詳を含む）", "事業所数", "従業者数_男女計",
        )
        or tuple(headers[7].get(f"{col}7") for col in "DEF") != ("事業所", "事業所", "人")
    ):
        raise ValueError("Unexpected Economic Census table 1-1 column titles or units")
    areas, seen = {}, set()
    positions = column_positions(range(6))
    for number, row, strings in rows:
        kind, label, organization, broad, establishments, employees = read_cells(
            number, row, strings, positions, SUMMARY.width,
        )
        code, identity = area_identity(kind, label)
        if organization not in {"0_総数", "1_うち民営"} or (code, organization) in seen:
            raise ValueError(f"Unexpected organization or duplicated total for {code}")
        seen.add((code, organization))
        if organization == "0_総数" and kind != "c":
            areas[code] = identity, tuple(map(count, (broad, establishments, employees)))
    return areas


def industry_columns(headers, table):
    if tuple(headers[9].get(f"{col}9") for col in "AB") != GEOGRAPHY_HEADER:
        raise ValueError(f"Unexpected geography headings for table {table.number}")
    measure, unit = ("事業所数", "事業所") if table == ESTABLISHMENTS else ("従業者数_男女計", "人")
    industries, indices = {}, {}
    selected = {TOTAL, *MAJOR_INDUSTRIES}
    for index in range(2, table.width):
        column = column_name(index)
        label = headers[6].get(f"{column}6")
        if not isinstance(label, str) or not re.fullmatch(r"[A-Z0-9]{1,3}_.+", label):
            raise ValueError(f"Invalid industry heading in table {table.number}: {column}")
        code, name = label.split("_", 1)
        if code in industries or (headers[7].get(f"{column}7"), headers[8].get(f"{column}8")) != (measure, unit):
            raise ValueError(f"Duplicate industry, incorrect measure or unit in table {table.number}: {code}")
        industries[code] = name
        if code in selected:
            indices[code] = index
    if indices.keys() != selected or industries[TOTAL] != "全産業":
        raise ValueError(f"Missing major industries or all-industry total in table {table.number}")
    return {code: industries[code] for code in MAJOR_INDUSTRIES}, column_positions(
        (0, 1, *(indices[code] for code in (TOTAL, *MAJOR_INDUSTRIES))),
    )


def industry_rows(path, table):
    rows = sheet_rows(path, table)
    headings, positions = industry_columns(first_rows(rows, 9, table), table)
    areas = {}
    for number, row, strings in rows:
        kind, region, *values = read_cells(number, row, strings, positions, table.width)
        code, identity = area_identity(kind, region)
        if kind not in AREA_TYPES or code in areas:
            raise ValueError(f"Duplicate or unexpected area for table {table.number}: {code}")
        total, *industry_counts = map(count, values)
        if type(total) is int and sum(value for value in industry_counts if type(value) is int) > total:
            raise ValueError(f"Major industries exceed the all-industry total in table {table.number}: {code}")
        areas[code] = identity, total, industry_counts
    if Counter(identity[0] for identity, _, _ in areas.values()) != AREA_COUNTS:
        raise ValueError(f"Unexpected geography coverage in table {table.number}")
    return headings, areas


def reconcile(summaries, establishments, employees):
    if summaries.keys() != establishments.keys() or summaries.keys() != employees.keys():
        raise ValueError("The three Economic Census tables cover different areas")
    areas = {}
    for code, (identity, (broad_count, summary_count, summary_employees)) in summaries.items():
        establishments_identity, establishments_total, industry_establishments = establishments[code]
        employees_identity, employees_total, industry_employees = employees[code]
        if (identity != establishments_identity or identity != employees_identity
                or (summary_count, summary_employees) != (establishments_total, employees_total)):
            raise ValueError(f"Economic Census geography or total differs across tables: {code}")
        if type(broad_count) is int and type(summary_count) is int and broad_count < summary_count:
            raise ValueError(f"All establishments are fewer than the industry table total: {code}")
        area_type, name = identity
        areas[code] = {
            "areaName": name, "areaTypeCode": area_type,
            "establishments": establishments_total, "employees": employees_total,
            "establishmentsIncludingUnknownBusiness": broad_count,
            "industries": {
                industry: {"establishments": establishments_count, "employees": employee_count}
                for industry, establishments_count, employee_count in zip(
                    MAJOR_INDUSTRIES, industry_establishments, industry_employees, strict=True,
                )
            },
        }
    for field in ("establishments", "employees", "establishmentsIncludingUnknownBusiness"):
        prefecture_counts = [areas[code][field] for code in PREFECTURE_AREAS]
        if any(type(value) is not int for value in prefecture_counts) or sum(prefecture_counts) != areas[NATIONAL][field]:
            raise ValueError(f"Economic Census national total differs from the sum of prefectures: {field}")
    return areas


def build_release(raw_dir):
    sources = archived_tables(raw_dir)
    summaries = summary_rows(raw_dir / SUMMARY.archive)
    industries, establishments = industry_rows(raw_dir / ESTABLISHMENTS.archive, ESTABLISHMENTS)
    employee_industries, employees = industry_rows(raw_dir / EMPLOYEES.archive, EMPLOYEES)
    if industries != employee_industries:
        raise ValueError("Major industry labels differ between Economic Census tables")
    areas = reconcile(summaries, establishments, employees)
    shards = {code: {} for code in PREFECTURES}
    for code, area in areas.items():
        if code != NATIONAL:
            shards[code[:2]][code] = area
    files, prefectures = {}, {}
    for code, shard in shards.items():
        path = f"prefectures/{code}.json"
        data = json_bytes({**IDENTITY, "prefectureCode": code, "areas": shard})
        files[path] = data
        prefectures[code] = {"path": path, "sha256": sha256(data).hexdigest(), "bytes": len(data), "areaCount": len(shard)}

    index = {
        **IDENTITY, "published": PUBLISHED, "survey": SURVEY, "credit": CREDIT, "terms": TERMS,
        "sourceNotes": SOURCE_NOTES, "sources": sources, "industries": industries,
        "units": {"establishments": "事業所", "establishmentsIncludingUnknownBusiness": "事業所", "employees": "人"},
        "areaCount": len(areas), "areaTypeCounts": AREA_COUNTS, "areaTypes": AREA_TYPES,
        "markers": MARKERS, "national": areas[NATIONAL], "prefectures": prefectures,
    }
    files["current.json"] = json_bytes({**index, "version": sha256(json_bytes(index)).hexdigest()})
    return files


def verify_release(target, files):
    if target.is_symlink() or (target / "prefectures").is_symlink():
        raise ValueError("Unexpected symlink in the Economic Census publication")
    if {path.name for path in target.iterdir()} != {"current.json", "prefectures"}:
        raise ValueError("Unexpected files in the Economic Census publication")
    paths = {path.relative_to(target).as_posix() for path in (target / "prefectures").iterdir()}
    if paths != files.keys() - {"current.json"}:
        raise ValueError("Published prefecture files differ from the generated Economic Census manifest")
    for name, data in files.items():
        path = target / name
        if path.is_symlink() or path.read_bytes() != data:
            raise ValueError(f"Published file differs from the generated Economic Census release: {path}")


def write_release(target, files):
    directory = target / "prefectures"
    if directory.is_symlink() or target.is_symlink():
        raise ValueError("Unexpected symlink in the Economic Census publication")
    directory.mkdir(parents=True, exist_ok=True)
    for path in directory.iterdir():
        if path.relative_to(target).as_posix() not in files:
            raise ValueError(f"Unexpected Economic Census file: {path}")
    for name, data in files.items():
        path = target / name
        if not path.is_symlink() and path.exists() and path.read_bytes() == data:
            continue
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            staged = Path(stream.name)
            try:
                stream.write(data)
                stream.close()
                staged.replace(path)
            finally:
                staged.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=DATA / "raw" / DATASET / "2021")
    parser.add_argument("--output", type=Path, default=DATA / "published" / DATASET)
    parser.add_argument("--verify", action="store_true", help="Compare the regenerated release without writing")
    args = parser.parse_args()
    try:
        files = build_release(args.raw_dir)
        if not args.verify:
            write_release(args.output, files)
        verify_release(args.output, files)
    except (BadZipFile, ElementTree.ParseError, etree.XMLSyntaxError, KeyError, OSError, TypeError, ValueError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
