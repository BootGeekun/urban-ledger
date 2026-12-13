#!/usr/bin/env python3
"""Publish current-year municipal property tax collections from e-Stat archives."""

import argparse
from collections import defaultdict
import csv
import gzip
from hashlib import sha256
from io import BytesIO, TextIOWrapper
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from time import sleep
from urllib.request import Request, build_opener
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from osaka_city_retail import NoRedirect
from publish_housing_rent import REL_NS, SHEET_PATH, XLSX_NS, cell_value, read_xml
from publish_land_prices import package_release
from publish_retail_rent import verify_flat, write_flat


DATA = Path(__file__).resolve().parents[1] / "data"
DATASET = "property-tax-receipts"
SURVEY = "地方財政状況調査"
ESTAT = "https://www.e-stat.go.jp"
TERMS = f"{ESTAT}/terms-of-use"
TOKYO_SCOPE = "https://www.tax.metro.tokyo.lg.jp/kazei/real_estate/kotei_tosi"
TOKYO_ACCOUNTS = "https://www.tax.metro.tokyo.lg.jp/documents/d/tax/3_01_03_13_02_r06c"
TOKYO_TOTAL_CODE = "13100"
YEARS = range(2015, 2026)
MAX_SOURCE_BYTES = 10 * 1024 * 1024
TOKYO_WARDS = {f"131{number:02d}" for number in range(1, 24)}
MUNICIPALITY_CLASSES = {"1", "2", "3", "4", "5", "8", "9"}
PREFECTURES = {f"{number:02d}" for number in range(1, 48)}
CSV_COLUMNS = {
    0: "決算年度", 1: "業務コード", 2: "団体コード", 4: "団体名", 5: "団体区分",
    6: "表番号", 8: "行番号", 9: "行名称",
    10: "001:調定済額・現年課税分", 15: "006:収入済額・現年課税分",
}
XLSX_COLUMNS = {
    "06": {
        "A": "決算年度", "B": "業務コード", "C": "表番号", "D": "行番号",
        "E": "団体コード", "F": "団体名", "G": "団体区分", "J": "列001", "O": "列006",
    },
    "52": {
        "A": "決算年度", "B": "業務コード", "E": "表番号", "F": "行番号",
        "C": "団体コード", "D": "団体名", None: "団体区分", "H": "列001", "M": "列006",
    },
}
ROW_NAMES = {
    "10": "純固定資産税", "11": "土地", "12": "家屋", "13": "償却資産",
    "29": "都市計画税", "30": "土地", "31": "家屋",
}
PROPERTY_TAX = {"total": "10", "land": "11", "buildings": "12", "depreciableAssets": "13"}
CITY_PLANNING_TAX = {"total": "29", "land": "30", "buildings": "31"}
AMOUNTS = ("leviedThousandYen", "receivedThousandYen")


def source_urls(table_id, xlsx):
    return {
        "source": f"{ESTAT}/stat-search/files?stat_infid={table_id}",
        "archiveSource": f"{ESTAT}/stat-search/file-download?statInfId={table_id}&fileKind={0 if xlsx else 1}",
    }


def source_name(year, table, part, xlsx):
    return f"{year}-table-{table}-{part}" + (".xlsx" if xlsx else ".csv.gz")


def source_entries(raw_dir):
    manifest = json.loads((raw_dir / "manifest.json").read_bytes())
    sources = manifest["sources"]
    if (manifest.get("survey") != SURVEY or manifest.get("terms") != TERMS
            or [source["year"] for source in sources] != list(YEARS)):
        raise ValueError("Unexpected property tax receipts manifest")
    for source in sources:
        year = source["year"]
        parts = source["parts"]
        if [(entry["tableNumber"], entry["part"]) for entry in parts] != [("06", 1), ("06", 2), ("52", 1)]:
            raise ValueError(f"{year}: expected both municipal parts and Tokyo table")
        for entry in parts:
            xlsx = entry.get("format") == "xlsx"
            table_id = entry["statisticalTableId"]
            expected = {
                "archive": source_name(year, entry["tableNumber"], entry["part"], xlsx),
                **source_urls(table_id, xlsx),
            }
            if (entry.get("format") not in ("csv", "xlsx") or xlsx != bool(entry.get("worksheet"))
                    or not re.fullmatch(r"[0-9]{12}", table_id)
                    or not re.fullmatch(r"[0-9a-f]{64}", entry["sourceSha256"])
                    or not 0 < entry["sourceBytes"] <= MAX_SOURCE_BYTES
                    or any(entry.get(field) != value for field, value in expected.items())):
                raise ValueError(f"{year}/{table_id}: unexpected source metadata")
    return sources


def verify_source(data, entry):
    if (len(data) != entry["sourceBytes"] or sha256(data).hexdigest() != entry["sourceSha256"]):
        raise ValueError(f"{entry['archive']}: file size or original SHA-256 mismatch")
    return data


def archived_source(path, entry):
    if not 0 < path.stat().st_size <= MAX_SOURCE_BYTES:
        raise ValueError(f"{path}: unexpected archive size")
    read = gzip.open if entry["format"] == "csv" else open
    with read(path, "rb") as archive:
        return verify_source(archive.read(entry["sourceBytes"] + 1), entry)


def fetch_archives(raw_dir, sources):
    opener = build_opener(NoRedirect())
    for source in sources:
        for entry in source["parts"]:
            path = raw_dir / entry["archive"]
            if path.exists():
                archived_source(path, entry)
                continue
            request = Request(entry["archiveSource"], headers={"User-Agent": "urban-ledger/property-tax-receipts"})
            with opener.open(request, timeout=45) as response:
                data = verify_source(response.read(entry["sourceBytes"] + 1), entry)
            with NamedTemporaryFile(dir=raw_dir, delete=False) as stream:
                staged = Path(stream.name)
                try:
                    stream.write(gzip.compress(data, mtime=0) if entry["format"] == "csv" else data)
                    stream.close()
                    staged.replace(path)
                finally:
                    staged.unlink(missing_ok=True)
            sleep(0.5)


def csv_rows(data, entry):
    with TextIOWrapper(BytesIO(data), encoding="cp932", newline="") as stream:
        has_header = False
        for row in csv.reader(stream):
            if row and row[0] == "決算年度":
                if len(row) != 20 or any(row[i].strip() != name for i, name in CSV_COLUMNS.items()):
                    raise ValueError(f"{entry['archive']}: unexpected CSV headings")
                has_header = True
                continue
            if not has_header or len(row) != 20:
                raise ValueError(f"{entry['archive']}: unexpected CSV layout")
            if row[8] in ROW_NAMES:
                if row[9] != ROW_NAMES[row[8]]:
                    raise ValueError(f"{entry['archive']}: unexpected label on tax row {row[8]}")
                yield (row[0], row[1], row[6], row[8], row[2], row[4], row[5], row[10], row[15])


def xlsx_rows(data, entry):
    columns = XLSX_COLUMNS[entry["tableNumber"]]
    row_column = next(column for column, label in columns.items() if label == "行番号")
    with ZipFile(BytesIO(data)) as book:
        sheets = read_xml(book, "xl/workbook.xml").findall(f".//{XLSX_NS}sheet")
        if len(sheets) != 1 or sheets[0].get("name") != entry["worksheet"]:
            raise ValueError(f"{entry['archive']}: unexpected worksheet")
        links = read_xml(book, "xl/_rels/workbook.xml.rels")
        targets = [link.get("Target") for link in links if link.get("Id") == sheets[0].get(f"{REL_NS}id")]
        if targets != ["worksheets/sheet1.xml"] or book.getinfo(SHEET_PATH).file_size > 64 * 1024 * 1024:
            raise ValueError(f"{entry['archive']}: unexpected worksheet target or size")
        strings = ["".join(node.text or "" for node in (
            *item.findall(f"{XLSX_NS}t"), *item.findall(f"{XLSX_NS}r/{XLSX_NS}t")
        )) for item in read_xml(book, "xl/sharedStrings.xml")]
        with book.open(SHEET_PATH) as stream:
            sheet_data, has_header = None, False
            for event, element in ElementTree.iterparse(stream, events=("start", "end")):
                if event == "start" and element.tag == f"{XLSX_NS}sheetData":
                    sheet_data = element
                if event != "end" or element.tag != f"{XLSX_NS}row":
                    continue
                number = element.attrib["r"]
                cells = {cell.attrib["r"]: cell for cell in element.findall(f"{XLSX_NS}c")}
                sheet_data.remove(element)

                def value(column):
                    cell = cells.get(f"{column}{number}")
                    return None if cell is None else cell_value(cell, strings)

                if number == "1":
                    if any(value(column) != label for column, label in columns.items() if column is not None):
                        raise ValueError(f"{entry['archive']}: unexpected XLSX headings")
                    has_header = True
                elif value(row_column) in ROW_NAMES:
                    if not has_header:
                        raise ValueError(f"{entry['archive']}: missing XLSX headings")
                    yield tuple(value(column) if column is not None else None for column in columns)


def authority_code(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{5,6}", value):
        raise ValueError(f"Invalid municipality code {value!r}")
    value = value.zfill(6)
    if value[:2] not in PREFECTURES:
        raise ValueError(f"Invalid municipality code {value!r}")
    weighted = sum(int(digit) * weight for digit, weight in zip(value[:5], (6, 5, 4, 3, 2)))
    if int(value[-1]) != (11 - weighted % 11) % 10:
        raise ValueError(f"Invalid municipality check digit in {value}")
    return value[:5]


def amount(value):
    if value in (None, ""):
        return None
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
        return int(value)
    if type(value) is int and value >= 0:
        return value
    raise ValueError(f"Unexpected property tax amount {value!r}")


def year_data(raw_dir, source):
    year = source["year"]
    amounts, names = defaultdict(dict), {}
    for entry in source["parts"]:
        read = csv_rows if entry["format"] == "csv" else xlsx_rows
        table = entry["tableNumber"]
        tokyo = table == "52"
        expected_rows = ROW_NAMES.keys()
        if not tokyo:
            group = PROPERTY_TAX if entry["part"] == 1 else CITY_PLANNING_TAX
            expected_rows = set(group.values())
        data = archived_source(raw_dir / entry["archive"], entry)
        for row_year, kind, row_table, row_id, code, name, category, levied, received in read(data, entry):
            if (row_year != str(year) or kind != ("62" if tokyo else "61")
                    or row_table not in (table, table.lstrip("0")) or row_id not in expected_rows):
                raise ValueError(f"{entry['archive']}: unexpected selected year, table or row {row_id}")
            if tokyo:
                if code != "130001":
                    continue
                if name != "東京都":
                    raise ValueError(f"{entry['archive']}: missing Tokyo prefecture label")
                area, name = TOKYO_TOTAL_CODE, "東京都課税分（主に23区）"
            elif category in MUNICIPALITY_CLASSES:
                area = authority_code(code)
                if (category == "2") != (area in TOKYO_WARDS):
                    raise ValueError(f"{entry['archive']}: unexpected municipality class for {code}")
            else:
                continue
            if not name or names.setdefault(area, name) != name or row_id in amounts[area]:
                raise ValueError(f"{entry['archive']}: inconsistent area for {area} row {row_id}")
            amounts[area][row_id] = dict(zip(AMOUNTS, (amount(levied), amount(received)), strict=True))
    municipal = amounts.keys() - TOKYO_WARDS - {TOKYO_TOTAL_CODE}
    if (len(municipal) != 1718 or {code[:2] for code in municipal} != PREFECTURES
            or not (TOKYO_WARDS | {TOKYO_TOTAL_CODE}) <= amounts.keys()):
        raise ValueError(f"{year}: incomplete fiscal area coverage")
    return {code: observation(year, code, names[code], values) for code, values in amounts.items()}


def tax_group(values, rows, label):
    group = {name: values[row] for name, row in rows.items()}
    for field in AMOUNTS:
        total = group["total"][field]
        components = [record[field] for name, record in group.items() if name != "total"]
        if total is not None and None not in components and total != sum(components):
            raise ValueError(f"{label}: {field} differs from its breakdown")
    return group


def observation(year, code, name, values):
    if values.keys() != ROW_NAMES.keys():
        raise ValueError(f"{year}/{code}: incomplete property tax breakdown")
    if code in TOKYO_WARDS:
        if any(value not in (0, None) for pair in values.values() for value in pair.values()):
            raise ValueError(f"{year}/{code}: unexpected tax reported by a Tokyo special ward")
        return {
            "year": year, "areaName": name, "status": "tokyoMetropolitanTax",
            "propertyTax": None, "cityPlanningTax": None,
        }
    return {
        "year": year, "areaName": name,
        "status": "tokyoMetropolitanTaxTotal" if code == TOKYO_TOTAL_CODE else "municipal",
        "propertyTax": tax_group(values, PROPERTY_TAX, f"{year}/{code} propertyTax"),
        "cityPlanningTax": tax_group(values, CITY_PLANNING_TAX, f"{year}/{code} cityPlanningTax"),
    }


def build_release(raw_dir, sources=None):
    if sources is None:
        sources = source_entries(raw_dir)
    annual, verification = defaultdict(list), []
    for source in sources:
        rows = year_data(raw_dir, source)
        for code, row in rows.items():
            annual[code].append(row)
        verification.append({
            **source, "areaCount": len(rows),
            "municipalityCount": sum(row["status"] == "municipal" for row in rows.values()),
            "nonApplicableWardCount": sum(row["status"] == "tokyoMetropolitanTax" for row in rows.values()),
        })
    return package_release({
        "dataset": DATASET,
        "years": list(YEARS),
        "through": YEARS[-1],
        "unit": "千円",
        "terms": TERMS,
        "credit": f"出典：総務省「{SURVEY}」（e-Stat）市町村分 第06表、都道府県分 第52表。街模様が抽出・加工。",
        "referenceTables": {
            "municipal": f"{ESTAT}/dbview?sid=0003172903",
            "tokyo": f"{ESTAT}/dbview?sid=0003173140",
            "2025MunicipalForm": source_urls("000040531838", True)["source"],
            "2025MunicipalGuide": f"{ESTAT}/stat-search/files?stat_infid=000040531837",
            "2025PrefecturalForm": source_urls("000040531972", True)["source"],
            "2024TokyoAccounts": TOKYO_ACCOUNTS,
        },
        "yearlyVerification": verification,
        "methods": {
            "propertyTax": "第10行の純固定資産税と第11～13行の土地・家屋・償却資産。交付金は除外。",
            "cityPlanningTax": "第29行の都市計画税と第30～31行の土地・家屋。",
            "leviedThousandYen": "列001の現年課税分の調定済額（千円）。現年課税分は現年度分と過年度分の合計で、滞納繰越分は別集計。",
            "receivedThousandYen": "列006の現年課税分の収入済額（千円）。土地・家屋・償却資産を直接区分できない場合、調査票には調定済額の割合による按分値が入る。",
            "geography": "市町村分は各年度の団体コードから末尾の検査数字を除いた5桁を使用。都道府県分の東京都（130001）は専用集計として13100に収録。",
            "tokyo": "都道府県分の東京都課税分（主に23区）は課税・徴収主体による集計で、都税事務所の多摩などの計上も含む。個別の特別区は両税目をnullとする。",
            "tokyoSource": TOKYO_SCOPE,
            "scope": "各年度の自治体決算における税目別徴収額。納税者や物件の単位より広い自治体単位の集計。",
        },
    }, annual)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=DATA / "raw" / DATASET)
    parser.add_argument("--output", type=Path, default=DATA / "published" / DATASET)
    parser.add_argument("--fetch", action="store_true", help="Download missing files pinned in the raw manifest")
    parser.add_argument("--check", action="store_true", help="Verify published files without writing")
    args = parser.parse_args()
    try:
        sources = source_entries(args.raw_dir)
        if args.fetch:
            fetch_archives(args.raw_dir, sources)
        publish = verify_flat if args.check else write_flat
        manifest, payloads = build_release(args.raw_dir, sources)
        publish(args.output, manifest, payloads)
    except (BadZipFile, EOFError, ElementTree.ParseError, KeyError, OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"{YEARS[0]}–{YEARS[-1]}: {len(payloads)} areas (version {manifest['version']})")


if __name__ == "__main__":
    main()
