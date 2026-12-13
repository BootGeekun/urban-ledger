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
from unicodedata import normalize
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
MUNICIPAL_TITLE = "市町村税の徴収実績"
TOKYO_TITLE = MUNICIPAL_TITLE + "(東京都のみ該当)"
FIRST_YEAR = 2015
FIRST_FORM_YEAR = 2026
SOURCE_PARTS = (("06", 1), ("06", 2), ("52", 1))
SOURCE_FORMS = ("06", "52")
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
DRAWING_NS = "{http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing}"
ART_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
FORM_ROW_COLUMNS = tuple("GHIJKLMNO")


def source_urls(table_id, xlsx):
    return {
        "source": f"{ESTAT}/stat-search/files?stat_infid={table_id}",
        "archiveSource": f"{ESTAT}/stat-search/file-download?statInfId={table_id}&fileKind={0 if xlsx else 1}",
    }


def source_name(year, table, part, xlsx):
    return f"{year}-table-{table}-{part}" + (".xlsx" if xlsx else ".csv.gz")


def form_name(year, table):
    return f"{year}-form-{table}.xlsx"


def form_entries(source):
    forms = source.get("forms", [])
    year = source["year"]
    if (year >= FIRST_FORM_YEAR or "forms" in source) and (
            not isinstance(forms, list) or tuple(entry["tableNumber"] for entry in forms) != SOURCE_FORMS):
        raise ValueError(f"{year}: expected the municipal and prefectural survey forms")
    return forms


def validate_entry(year, entry, archive, table_ids):
    fmt = entry["format"]
    table_id = entry["statisticalTableId"]
    if (fmt not in ("csv", "xlsx") or not re.fullmatch(r"[0-9]{12}", table_id) or table_id in table_ids
            or not re.fullmatch(r"[0-9a-f]{64}", entry["sourceSha256"])
            or type(entry["sourceBytes"]) is not int or not 0 < entry["sourceBytes"] <= MAX_SOURCE_BYTES
            or entry.get("archive") != archive
            or any(entry.get(field) != value for field, value in source_urls(table_id, fmt == "xlsx").items())):
        raise ValueError(f"{year}/{table_id}: unexpected source metadata")
    table_ids.add(table_id)


def source_manifest(raw_dir):
    manifest = json.loads((raw_dir / "manifest.json").read_bytes())
    sources = manifest["sources"]
    if not isinstance(sources, list) or not sources:
        raise ValueError("No years in the property tax receipts manifest")
    years = [source["year"] for source in sources]
    if (manifest.get("survey") != SURVEY or manifest.get("terms") != TERMS
            or any(type(year) is not int for year in years)
            or any(year != FIRST_YEAR + offset for offset, year in enumerate(years))):
        raise ValueError("Unexpected property tax receipts manifest")
    table_ids = set()
    for source in sources:
        year = source["year"]
        parts = source["parts"]
        if tuple((entry["tableNumber"], entry["part"]) for entry in parts) != SOURCE_PARTS:
            raise ValueError(f"{year}: expected both municipal parts and Tokyo table")
        for entry in parts:
            xlsx = entry.get("format") == "xlsx"
            if xlsx != bool(entry.get("worksheet")):
                raise ValueError(f"{year}: unexpected worksheet metadata for {entry['archive']}")
            validate_entry(year, entry, source_name(year, entry["tableNumber"], entry["part"], xlsx), table_ids)
        for entry in form_entries(source):
            if entry.get("format") != "xlsx":
                raise ValueError(f"{year}: expected an XLSX survey form")
            validate_entry(year, entry, form_name(year, entry["tableNumber"]), table_ids)
    return manifest


def source_entries(raw_dir):
    return source_manifest(raw_dir)["sources"]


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
        for entry in source["parts"] + form_entries(source):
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


def normalized(value):
    return "".join(normalize("NFKC", value).split())


def relationship(book, member, label):
    links = [link for link in read_xml(book, member) if link.get("Id") == label]
    if len(links) != 1 or links[0].get("TargetMode") is not None:
        raise ValueError(f"Unrecognized form relationship in {member}")
    return links[0].attrib["Target"]


def form_year(value):
    if western := re.fullmatch(r"([0-9]{4})年度", value):
        return int(western[1])
    japanese = re.fullmatch(r"(令和|平成)(元|[0-9]{1,2})年度", value)
    if japanese:
        return {"令和": 2018, "平成": 1988}[japanese[1]] + (1 if japanese[2] == "元" else int(japanese[2]))
    raise ValueError(f"Unrecognized survey form fiscal year {value!r}")


def verify_form(year, table, data):
    # The data files use numbered columns and rows. The matching survey form names them.
    with ZipFile(BytesIO(data)) as workbook:
        sheet, = [sheet for sheet in read_xml(workbook, "xl/workbook.xml").iter(f"{XLSX_NS}sheet")
                  if sheet.get("name") == table]
        target = relationship(workbook, "xl/_rels/workbook.xml.rels", sheet.attrib[f"{REL_NS}id"])
        if not re.fullmatch(r"worksheets/sheet[0-9]+\.xml", target):
            raise ValueError(f"{year} table {table}: unsupported form worksheet")
        root = read_xml(workbook, f"xl/{target}")
        strings = ["".join(text.text or "" for text in item.iter(f"{XLSX_NS}t"))
                   for item in read_xml(workbook, "xl/sharedStrings.xml")]
        cells = {cell.attrib["r"]: cell for cell in root.iter(f"{XLSX_NS}c")}

        def label(*refs):
            return normalized("".join(str(cell_value(cells[ref], strings) or "")
                                      for ref in refs if ref in cells))

        title = label("V6") if table == "06" else label("U6")
        expected_title = MUNICIPAL_TITLE if table == "06" else TOKYO_TITLE
        if (form_year(label("AF4")) != year or title != expected_title or label("J8") != table
                or label("AG8") != "(単位:千円)"
                or (label("S9"), label("X9"), label("S11"), label("X11")) != ("(1)", "(6)", "現年課税分", "現年課税分")
                or label("T10", "U10", "V10") != "調定済額"
                or label("X10", "Y10", "Z10", "AA10") != "収入済額"):
            raise ValueError(f"{year} table {table}: survey form year, unit or amount columns changed")
        for row_id, name in PROPERTY_TAX.items():
            row_index = int(name) + 13
            columns = FORM_ROW_COLUMNS if row_id == "total" else FORM_ROW_COLUMNS[1:]
            if label(*(f"{column}{row_index}" for column in columns)) != ROW_NAMES[name]:
                raise ValueError(f"{year} table {table}: survey form tax label changed at row {name}")
        for row_id in ROW_NAMES:
            row_index = int(row_id) + 13
            # The tens and units digits occupy separate cells (including a numeric zero).
            digits = [str(cell_value(cells[f"{column}{row_index}"], strings)) for column in ("Q", "R")]
            if "".join(digits) != row_id:
                raise ValueError(f"{year} table {table}: survey form row numbering changed")

        drawing, = root.findall(f"{XLSX_NS}drawing")
        sheet_name = target.split("/")[-1]
        target = relationship(workbook, f"xl/worksheets/_rels/{sheet_name}.rels", drawing.attrib[f"{REL_NS}id"])
        if not re.fullmatch(r"\.\./drawings/drawing[0-9]+\.xml", target):
            raise ValueError(f"{year} table {table}: unsupported form drawing")
        # The city planning tax labels are text boxes anchored at their rows.
        shapes = {}
        for anchor in read_xml(workbook, f"xl/{target.removeprefix('../')}"):
            origin = anchor.find(f"{DRAWING_NS}from")
            text = normalized("".join(node.text or "" for node in anchor.iter(f"{ART_NS}t")))
            if origin is not None and text:
                point = (int(origin.findtext(f"{DRAWING_NS}col")), int(origin.findtext(f"{DRAWING_NS}row")))
                shapes.setdefault(point, []).append(text)
        for row_id, column in (("29", 5), ("30", 6), ("31", 6)):
            if shapes.get((column, int(row_id) + 12)) != [ROW_NAMES[row_id]]:
                raise ValueError(f"{year} table {table}: survey form tax label changed at row {row_id}")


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


def year_data(raw_dir, source, *, originals=None):
    year = source["year"]

    def get_original(entry):
        archive = entry["archive"]
        if originals is None:
            return archived_source(raw_dir / archive, entry)
        return verify_source(originals[archive], entry)

    forms = form_entries(source)
    for form in forms:
        verify_form(year, form["tableNumber"], get_original(form))

    amounts, names = defaultdict(dict), {}
    for entry in source["parts"]:
        read = csv_rows if entry["format"] == "csv" else xlsx_rows
        table = entry["tableNumber"]
        tokyo = table == "52"
        expected_rows = ROW_NAMES.keys()
        if not tokyo:
            group = PROPERTY_TAX if entry["part"] == 1 else CITY_PLANNING_TAX
            expected_rows = set(group.values())
        data = get_original(entry)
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
    rows = {code: observation(year, code, names[code], values) for code, values in amounts.items()}
    if forms and any(value is None for row in rows.values() if row["status"] != "tokyoMetropolitanTax"
                     for group in ("propertyTax", "cityPlanningTax")
                     for record in row[group].values() for value in record.values()):
        raise ValueError(f"{year}: missing amount in a municipal or Tokyo total record")
    return rows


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
        "years": [source["year"] for source in sources],
        "through": sources[-1]["year"],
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
    print(f"{manifest['years'][0]}–{manifest['through']}: {len(payloads)} areas (version {manifest['version']})")


if __name__ == "__main__":
    main()
