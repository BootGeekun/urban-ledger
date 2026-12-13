#!/usr/bin/env python3
"""Publish municipal residential-land and building assessments from archived MIC workbooks."""

import argparse
from collections import defaultdict
from hashlib import file_digest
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
DATASET = "property-assessments"
SURVEY = "固定資産の価格等の概要調書"
MIC = "https://www.soumu.go.jp"
TERMS = f"{MIC}/menu_kyotsuu/policy/tyosaku.html"
TABLE = "2"
BUILDING_TABLE = "22"
STRICT_XLSX_NS = "{http://purl.oclc.org/ooxml/spreadsheetml/main}"
STRICT_REL_NS = "{http://purl.oclc.org/ooxml/officeDocument/relationships}"
LAND_TOTAL = "宅地・計"
LAND_USES = {
    "宅地・小規模住宅用地": "smallResidential",
    "宅地・一般住宅用地": "generalResidential",
    "宅地・住宅用地以外の宅地": "nonResidential",
}
LAND_ROWS = {LAND_TOTAL, *LAND_USES}
YEARS = range(2016, 2026)
MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
AREA_COUNT = 1719
TOKYO_SPECIAL_WARDS = "13100"
PREFECTURES = {f"{number:02d}" for number in range(1, 48)}
HEADERS = {
    "A": "団体コード", "B": "都道府県名", "C": "市町村名", "D": "表側",
    "G": "地積・評価総地積（㎡）・（ロ）",
    "H": "地積・法定免税点未満のもの（ロ）－（ニ）・（㎡）・（ハ）",
    "I": "地積・法定免税点以上のもの（㎡）・（ニ）",
    "J": "決定価格・総額（千円）・（ホ）",
    "K": "決定価格・法定免税点未満のもの（ホ）－（ト）・（千円）・（ヘ）",
    "L": "決定価格・法定免税点以上のもの（千円）・（ト）",
    "M": "課税標準額・総額（千円）・（チ）",
    "N": "課税標準額・法定免税点未満のもの（チ）－（ヌ）・（千円）・（リ）",
    "O": "課税標準額・法定免税点以上のもの（千円）・（ヌ）",
}
MEASURES = {"areaM2": "G", "assessedThousandYen": "J", "taxableThousandYen": "M"}
EXEMPTION_GROUPS = {"G": ("H", "I"), "J": ("K", "L"), "M": ("N", "O")}
BUILDING_HEADERS = {
    **{column: HEADERS[column] for column in "ABCD"}, "E": "団体区分（５）",
    "F": "棟数", "G": "床面積（㎡）", "H": "決定価格（千円）",
}
BUILDING_MEASURES = {"count": "F", "floorAreaM2": "G", "assessedThousandYen": "H"}
BUILDING_TYPES = {"total": "計", "wooden": "木造", "nonWooden": "木造以外"}
BUILDING_SUFFIXES = ("総数", "法定免税点未満のもの", "法定免税点以上のもの")
BUILDING_ROWS = {f"{group}・{suffix}" for group in BUILDING_TYPES.values() for suffix in BUILDING_SUFFIXES}


def source_page(year):
    era_year = f"h{year - 1988:02d}" if year < 2019 else f"r{year - 2018:02d}"
    return f"{MIC}/main_sosiki/jichi_zeisei/czaisei/czaisei_seido/ichiran08_{era_year}_00.html"


def validate_source(entry, year, table):
    if (entry.get("year") != year or entry.get("source") != source_page(year)
            or entry.get("tableNumber") != table or entry.get("archive") != f"{year}-table-{table}.xlsx"
            or not re.fullmatch(rf"{re.escape(MIC)}/main_content/[0-9]{{9}}\.xlsx", entry["archiveSource"])
            or not re.fullmatch(r"[0-9a-f]{64}", entry["archiveSha256"])
            or not 0 < entry["archiveBytes"] <= MAX_ARCHIVE_BYTES
            or not entry["worksheet"]):
        raise ValueError(f"{year}: unexpected property assessment source metadata for table {table}")


def source_entries(raw_dir):
    manifest = json.loads((raw_dir / "manifest.json").read_bytes())
    entries = manifest["sources"]
    if (manifest.get("survey") != SURVEY or manifest.get("terms") != TERMS
            or [entry["year"] for entry in entries] != list(YEARS)):
        raise ValueError("Unexpected property assessment manifest")
    for entry in entries:
        year = entry["year"]
        validate_source(entry, year, TABLE)
        validate_source(entry["buildings"], year, BUILDING_TABLE)
        if entry["archiveSource"] == entry["buildings"]["archiveSource"]:
            raise ValueError(f"{year}: land and building workbooks have the same source")
    return entries


def verify_archive(path, entry):
    if path.stat().st_size != entry["archiveBytes"]:
        raise ValueError(f"{path}: incorrect archive size")
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != entry["archiveSha256"]:
            raise ValueError(f"{path}: archive SHA-256 mismatch")


def fetch_archives(raw_dir):
    opener = build_opener(NoRedirect())
    archives = (entry for year in source_entries(raw_dir) for entry in (year, year["buildings"]))
    for entry in archives:
        path = raw_dir / entry["archive"]
        if path.exists():
            verify_archive(path, entry)
            continue
        request = Request(entry["archiveSource"], headers={"User-Agent": "urban-ledger/property-assessments"})
        with NamedTemporaryFile(dir=raw_dir, delete=False) as stream:
            staged = Path(stream.name)
            try:
                with opener.open(request, timeout=45) as response:
                    # Read no more than the pinned workbook length plus one byte.
                    remaining = entry["archiveBytes"] + 1
                    while remaining and (chunk := response.read(min(64 * 1024, remaining))):
                        stream.write(chunk)
                        remaining -= len(chunk)
                stream.close()
                verify_archive(staged, entry)
                staged.replace(path)
            finally:
                staged.unlink(missing_ok=True)
        sleep(0.5)


def table_rows(path, entry):
    table = entry["tableNumber"]
    headers, selected_rows = HEADERS, LAND_ROWS
    if table == BUILDING_TABLE:
        headers = dict(BUILDING_HEADERS)
        # The 2025 municipal file leaves the floor-area unit off the heading.
        if entry["year"] == 2025:
            headers["G"] = "床面積"
        selected_rows = BUILDING_ROWS
    with ZipFile(path) as book:
        workbook = read_xml(book, "xl/workbook.xml")
        sheet_ns, rel_ns = XLSX_NS, REL_NS
        if workbook.tag == f"{STRICT_XLSX_NS}workbook":
            sheet_ns, rel_ns = STRICT_XLSX_NS, STRICT_REL_NS
        sheets = workbook.findall(f".//{sheet_ns}sheet")
        if len(sheets) != 1 or sheets[0].get("name") != entry["worksheet"]:
            raise ValueError(f"{path}: unexpected worksheet")
        links = read_xml(book, "xl/_rels/workbook.xml.rels")
        targets = [link.get("Target") for link in links if link.get("Id") == sheets[0].get(f"{rel_ns}id")]
        if targets != ["worksheets/sheet1.xml"] or book.getinfo(SHEET_PATH).file_size > 24 * 1024 * 1024:
            raise ValueError(f"{path}: unexpected worksheet target or size")
        # Phonetic annotations are stored separately from the reported headings and names.
        strings = ["".join(node.text or "" for node in (
            *item.findall(f"{sheet_ns}t"), *item.findall(f"{sheet_ns}r/{sheet_ns}t")
        )) for item in read_xml(book, "xl/sharedStrings.xml")]
        with book.open(SHEET_PATH) as stream:
            sheet_data = None
            verified_headers = False
            for event, element in ElementTree.iterparse(stream, events=("start", "end")):
                if event == "start" and element.tag == f"{sheet_ns}sheetData":
                    sheet_data = element
                if event != "end" or element.tag != f"{sheet_ns}row":
                    continue
                number = element.attrib["r"]
                cells = {c.attrib["r"]: c for c in element.findall(f"{sheet_ns}c")}
                sheet_data.remove(element)

                def value(column):
                    cell = cells.get(f"{column}{number}")
                    if cell is None:
                        return None
                    if sheet_ns == STRICT_XLSX_NS:
                        for child in cell:
                            child.tag = child.tag.replace(STRICT_XLSX_NS, XLSX_NS, 1)
                    return cell_value(cell, strings)

                if number == "1" and "".join((value("A") or "").split()) != f"第{table}表総括表":
                    raise ValueError(f"{path}: unexpected table title")
                if number == "3":
                    if {col: value(col) for col in headers} != headers:
                        raise ValueError(f"{path}: unexpected property assessment headings or units")
                    verified_headers = True
                if value("D") in selected_rows:
                    if not verified_headers:
                        raise ValueError(f"{path}: missing property assessment headings")
                    yield {col: value(col) for col in headers}


def municipality_code(value):
    if type(value) is int:
        value = f"{value:06d}"
    if (not isinstance(value, str) or not re.fullmatch(r"[0-9]{6}", value)
            or value[:2] not in PREFECTURES):
        raise ValueError(f"Invalid municipality code {value!r}")
    code = value[:5]
    check = 11 - sum(int(digit) * weight for digit, weight in zip(code, (6, 5, 4, 3, 2))) % 11
    if int(value[-1]) != check % 10:
        raise ValueError(f"Invalid municipality check digit in {value}")
    return code


def observation(year, row):
    code, name = municipality_code(row["A"]), row["C"]
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{year}/{code}: missing municipality name")
    measures = {key: row[column] for key, column in MEASURES.items()}
    for total, (under, above) in EXEMPTION_GROUPS.items():
        values = [row[column] for column in (total, under, above)]
        if any(value is not None and (type(value) is not int or value < 0) for value in values):
            raise ValueError(f"{year}/{code}: expected nonnegative whole units or blank cells")
        # A land-use row can differ by 1 m² from its separately rounded exemption subtotals.
        rounding = 1 if total == "G" and row.get("D") in LAND_USES else 0
        if None not in values and abs(values[0] - sum(values[1:])) > rounding:
            raise ValueError(f"{year}/{code}: column {total} differs from exemption group totals")
    return code, {"year": year, "areaName": name, **measures}


def collect_year(year, records):
    land_by_area = defaultdict(dict)
    for record in records:
        code, row = observation(year, record)
        label = record["D"]
        if label in land_by_area[code]:
            raise ValueError(f"{year}/{code}: duplicate land-use row {label}")
        land_by_area[code][label] = row
    rows = {}
    for code, land in land_by_area.items():
        if land.keys() != LAND_ROWS:
            raise ValueError(f"{year}/{code}: incomplete land-use breakdown")
        total = land[LAND_TOTAL]
        if any(row["areaName"] != total["areaName"] for row in land.values()):
            raise ValueError(f"{year}/{code}: inconsistent names across land uses")
        by_use = {key: {measure: land[label][measure] for measure in MEASURES}
                  for label, key in LAND_USES.items()}
        for measure in MEASURES:
            values = [total[measure], *(row[measure] for row in by_use.values())]
            tolerance = 1 if measure == "areaM2" else 0
            if None not in values and abs(values[0] - sum(values[1:])) > tolerance:
                raise ValueError(f"{year}/{code}: {measure} differs from the land-use breakdown")
        rows[code] = {**total, "byUse": by_use}
    if (len(rows) != AREA_COUNT or {code[:2] for code in rows} != PREFECTURES
            or rows.get(TOKYO_SPECIAL_WARDS, {}).get("areaName") != "特別区"
            or any(code != TOKYO_SPECIAL_WARDS and row["areaName"].endswith("区") for code, row in rows.items())):
        raise ValueError(f"{year}: unexpected municipality coverage")
    return rows


def collect_building_year(year, records, land):
    groups = defaultdict(dict)
    for row in records:
        code = municipality_code(row["A"])
        label = row["D"]
        if code not in land or row["C"] != land[code]["areaName"]:
            raise ValueError(f"{year}/{code}: building municipality differs from the land workbook")
        if label in groups[code]:
            raise ValueError(f"{year}/{code}: duplicate building row {label}")
        values = {key: row[column] for key, column in BUILDING_MEASURES.items()}
        if any(type(value) is not int or value < 0 for value in values.values()):
            raise ValueError(f"{year}/{code}: expected nonnegative whole units for buildings in {label}")
        groups[code][label] = values
    if groups.keys() != land.keys():
        raise ValueError(f"{year}: building municipality coverage differs from the land workbook")
    totals = {}
    for code, group in groups.items():
        if group.keys() != BUILDING_ROWS:
            raise ValueError(f"{year}/{code}: incomplete building breakdown")
        totals[code] = {key: group[f"{name}・総数"] for key, name in BUILDING_TYPES.items()}
        for name in BUILDING_TYPES.values():
            total, under, above = (group[f"{name}・{suffix}"] for suffix in BUILDING_SUFFIXES)
            if any(total[key] != under[key] + above[key] for key in BUILDING_MEASURES):
                raise ValueError(f"{year}/{code}: building exemption totals differ for {name}")
        for suffix in BUILDING_SUFFIXES:
            total, wooden, non_wooden = (group[f"{name}・{suffix}"] for name in BUILDING_TYPES.values())
            if any(total[key] != wooden[key] + non_wooden[key] for key in BUILDING_MEASURES):
                raise ValueError(f"{year}/{code}: building construction totals differ for {suffix}")
    return totals


def build_release(raw_dir):
    annual = defaultdict(list)
    verification = []
    for entry in source_entries(raw_dir):
        year = entry["year"]
        path = raw_dir / entry["archive"]
        verify_archive(path, entry)
        rows = collect_year(year, table_rows(path, entry))
        building_entry = entry["buildings"]
        building_path = raw_dir / building_entry["archive"]
        verify_archive(building_path, building_entry)
        building_rows = collect_building_year(year, table_rows(building_path, building_entry), rows)
        for code, row in rows.items():
            annual[code].append({**row, "buildings": building_rows[code]})
        verification.append({
            **entry,
            "buildings": {**building_entry, "areaCount": len(building_rows)},
            "areaCount": len(rows),
            "missingCount": {key: sum(row[key] is None for row in rows.values()) for key in MEASURES},
            "zeroAreaCount": sum(row["areaM2"] == 0 for row in rows.values()),
        })
    return package_release({
        "dataset": DATASET,
        "years": list(YEARS),
        "through": YEARS[-1],
        "terms": TERMS,
        "credit": f"出典：総務省「{SURVEY}」土地 第2表・家屋 第22表 総括表（市町村別内訳）。街模様が抽出・加工。",
        "yearlyVerification": verification,
        "methods": {
            "areaM2": "市町村別内訳・土地 第2表の「宅地・計」、G列の評価総地積（㎡）。法定免税点の上下を含み、非課税地積は別欄。",
            "assessedThousandYen": "同じ行のJ列、決定価格の総額（千円）。",
            "taxableThousandYen": "同じ行のM列、課税標準額の総額（千円）。法定免税点未満の記載分を含む。",
            "byUse": "smallResidentialは小規模住宅用地、generalResidentialは一般住宅用地、nonResidentialは住宅用地以外の宅地。それぞれ同じ表のG、J、M列を使用し、四捨五入等で合計と内訳に差がある場合も原表の値を保持する。",
            "buildings": "家屋 第22表の計・総数（total）、木造・総数（wooden）、木造以外・総数（nonWooden）の棟数、床面積（㎡）、決定価格（千円）。法定免税点未満を含み、別掲の非課税家屋を除く。住宅以外の家屋を含む。",
            "perM2": "宅地の平均評価額は決定価格の総額（千円）×1,000÷評価総地積（㎡）。地積が空欄または0、または決定価格が空欄なら算出しない。自治体内の評価対象宅地の面積加重平均。",
            "geography": "各年度の団体コードから末尾の検査数字を除いた5桁と原表の名称を使用。東京都の特別区は23区計（13100）。政令指定都市は市全体。",
            "scope": "固定資産税の評価・課税に関する宅地・家屋の自治体集計。家屋は店舗・事務所等を含み、増減には評価対象や台帳の変更も影響する。個別の評価額や税額、取引価格、自治体の税収を表す指標と区別する。",
        },
    }, annual)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=DATA / "raw" / DATASET)
    parser.add_argument("--output", type=Path, default=DATA / "published" / DATASET)
    parser.add_argument("--fetch", action="store_true", help="Download missing workbooks pinned in the raw manifest")
    parser.add_argument("--check", action="store_true", help="Verify published files without writing")
    args = parser.parse_args()
    try:
        if args.fetch:
            fetch_archives(args.raw_dir)
        publish = verify_flat if args.check else write_flat
        manifest, payloads = build_release(args.raw_dir)
        publish(args.output, manifest, payloads)
    except (BadZipFile, ElementTree.ParseError, KeyError, OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"{YEARS[0]}–{YEARS[-1]}: {len(payloads)} areas (version {manifest['version']})")


if __name__ == "__main__":
    main()
