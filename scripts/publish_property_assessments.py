#!/usr/bin/env python3
"""Publish municipal residential-land and building assessments from archived MIC workbooks."""

import argparse
from collections import defaultdict
from contextlib import closing
from hashlib import file_digest
from itertools import chain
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
DATASET = "property-assessments"
SURVEY = "固定資産の価格等の概要調書"
MIC = "https://www.soumu.go.jp"
TERMS = f"{MIC}/menu_kyotsuu/policy/tyosaku.html"
TABLE = "2"
BUILDING_TABLE = "22"
NATIONAL_BUILDING_TABLE = "22-national"
STRICT_XLSX_NS = "{http://purl.oclc.org/ooxml/spreadsheetml/main}"
STRICT_REL_NS = "{http://purl.oclc.org/ooxml/officeDocument/relationships}"
LAND_TOTAL = "宅地・計"
LAND_USES = {
    "宅地・小規模住宅用地": "smallResidential",
    "宅地・一般住宅用地": "generalResidential",
    "宅地・住宅用地以外の宅地": "nonResidential",
}
LAND_ROWS = {LAND_TOTAL, *LAND_USES}
FIRST_YEAR = 2016
LAST_SEEDED_YEAR = 2025
UNLABELLED_BUILDING_ARCHIVE_2025 = "a136ccaccd41f957456da339e9f9a2143742942268ce46c7f554be782a502482"
ARCHIVE_URL = re.compile(rf"{re.escape(MIC)}/main_content/[0-9]{{9}}\.xlsx")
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


class MissingFloorAreaUnit(ValueError):
    """A municipal workbook reports floor area without naming its unit."""


def source_page(year):
    era_year = f"h{year - 1988:02d}" if year < 2019 else f"r{year - 2018:02d}"
    return f"{MIC}/main_sosiki/jichi_zeisei/czaisei/czaisei_seido/ichiran08_{era_year}_00.html"


def validate_source(entry, year, table):
    if (entry.get("year") != year or entry.get("source") != source_page(year)
            or entry.get("tableNumber") != table or entry.get("archive") != f"{year}-table-{table}.xlsx"
            or not ARCHIVE_URL.fullmatch(entry["archiveSource"])
            or not re.fullmatch(r"[0-9a-f]{64}", entry["archiveSha256"])
            or type(entry["archiveBytes"]) is not int or not 0 < entry["archiveBytes"] <= MAX_ARCHIVE_BYTES
            or not isinstance(entry["worksheet"], str) or not entry["worksheet"].strip()):
        raise ValueError(f"{year}: unexpected property assessment source metadata for table {table}")


def manifest_entries(manifest):
    entries = manifest["sources"]
    years = [entry["year"] for entry in entries]
    if (manifest.get("survey") != SURVEY or manifest.get("terms") != TERMS
            or not years or any(type(year) is not int for year in years)
            or years[-1] < LAST_SEEDED_YEAR or years != list(range(FIRST_YEAR, FIRST_YEAR + len(years)))):
        raise ValueError("Unexpected property assessment manifest")
    used_urls = set()
    for entry in entries:
        year = entry["year"]
        for archive, table in zip(source_archives(entry), (TABLE, BUILDING_TABLE, NATIONAL_BUILDING_TABLE)):
            validate_source(archive, year, table)
            if archive["archiveSource"] in used_urls:
                raise ValueError(f"{year}: duplicate workbook source {archive['archiveSource']}")
            used_urls.add(archive["archiveSource"])
    return entries


def source_archives(entry):
    building = entry["buildings"]
    if "nationalVerification" in building:
        return entry, building, building["nationalVerification"]
    return entry, building


def source_entries(raw_dir):
    return manifest_entries(json.loads((raw_dir / "manifest.json").read_bytes()))


def verify_archive(path, entry):
    if path.stat().st_size != entry["archiveBytes"]:
        raise ValueError(f"{path}: incorrect archive size")
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != entry["archiveSha256"]:
            raise ValueError(f"{path}: archive SHA-256 mismatch")


def fetch_archives(raw_dir):
    opener = build_opener(NoRedirect())
    archives = (entry for year in source_entries(raw_dir) for entry in source_archives(year))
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


def workbook_sheet(book):
    workbook = read_xml(book, "xl/workbook.xml")
    namespaces = {f"{XLSX_NS}workbook": (XLSX_NS, REL_NS),
                  f"{STRICT_XLSX_NS}workbook": (STRICT_XLSX_NS, STRICT_REL_NS)}
    if workbook.tag not in namespaces:
        raise ValueError("Unexpected property assessment workbook format")
    sheet_ns, rel_ns = namespaces[workbook.tag]
    sheets = workbook.findall(f"{sheet_ns}sheets/{sheet_ns}sheet")
    if len(sheets) != 1 or not sheets[0].get("name"):
        raise ValueError("Expected exactly one named property assessment worksheet")
    return sheets[0], sheet_ns, rel_ns


def verify_worksheet_year(name, year, table):
    if year == 2016 and table == TABLE and name == "Sheet1":
        return  # This archived workbook has no year in its worksheet name.
    name = normalize("NFKC", name).upper()
    years = {int(value) for value in re.findall(r"(?<![0-9])((?:19|20)[0-9]{2})(?![0-9])", name)}
    for era, value in re.findall(r"(?<![A-Z0-9])(令和|平成|[RH])\s*(元|[0-9]{1,2})(?![0-9])", name):
        years.add((2018 if era in ("R", "令和") else 1988) + (1 if value == "元" else int(value)))
    if years != {year}:
        raise ValueError(f"{year} table {table}: unexpected fiscal year in worksheet {name!r}")


def workbook_target(book, sheet, rel_ns, label):
    links = read_xml(book, "xl/_rels/workbook.xml.rels")
    relation = sheet.get(f"{rel_ns}id")
    targets = [(link.get("Target"), link.get("TargetMode", "Internal"))
               for link in links if relation and link.get("Id") == relation]
    if targets != [("worksheets/sheet1.xml", "Internal")]:
        raise ValueError(f"{label}: unexpected worksheet target")


def workbook_strings(book, sheet_ns):
    # Phonetic annotations are stored separately from the reported headings and names.
    return ["".join(node.text or "" for node in (
        *item.findall(f"{sheet_ns}t"), *item.findall(f"{sheet_ns}r/{sheet_ns}t")
    )) for item in read_xml(book, "xl/sharedStrings.xml")]


def workbook_value(cell, sheet_ns, strings):
    if cell is None:
        return None
    if sheet_ns == STRICT_XLSX_NS:
        for child in cell:
            child.tag = child.tag.replace(STRICT_XLSX_NS, XLSX_NS, 1)
    return cell_value(cell, strings)


def heading_text(value):
    return "".join(normalize("NFKC", value).split()) if isinstance(value, str) else None


def table_rows(path, entry, *, confirmed_floor_area_unit=False):
    table = entry["tableNumber"]
    headers, selected_rows = (BUILDING_HEADERS, BUILDING_ROWS) if table == BUILDING_TABLE else (HEADERS, LAND_ROWS)
    label = entry["archive"]
    with ZipFile(path) as book:
        sheet, sheet_ns, rel_ns = workbook_sheet(book)
        if sheet.get("name") != entry["worksheet"]:
            raise ValueError(f"{label}: unexpected worksheet")
        verify_worksheet_year(entry["worksheet"], entry["year"], table)
        workbook_target(book, sheet, rel_ns, label)
        if book.getinfo(SHEET_PATH).file_size > 24 * 1024 * 1024:
            raise ValueError(f"{label}: unexpected worksheet size")
        strings = workbook_strings(book, sheet_ns)
        with book.open(SHEET_PATH) as stream:
            sheet_data = None
            verified_title = verified_headers = False
            for event, element in ElementTree.iterparse(stream, events=("start", "end")):
                if event == "start" and element.tag == f"{sheet_ns}sheetData":
                    sheet_data = element
                if event != "end" or element.tag != f"{sheet_ns}row":
                    continue
                if sheet_data is None:
                    raise ValueError(f"{label}: missing worksheet data section")
                number = element.attrib["r"]
                cells = {c.attrib["r"]: c for c in element.findall(f"{sheet_ns}c")}
                sheet_data.remove(element)

                def value(column):
                    return workbook_value(cells.get(f"{column}{number}"), sheet_ns, strings)

                if number == "1":
                    title = value("A")
                    if not isinstance(title, str) or "".join(title.split()) != f"第{table}表総括表":
                        raise ValueError(f"{label}: unexpected table title")
                    verified_title = True
                if number == "3":
                    actual_headers = {col: value(col) for col in headers}
                    if table == BUILDING_TABLE:
                        heading = heading_text(actual_headers["G"])
                        if heading == "床面積":
                            # Only the known original has already been checked against the national table.
                            seeded = entry["year"] == 2025 and entry["archiveSha256"] == UNLABELLED_BUILDING_ARCHIVE_2025
                            if not (seeded or confirmed_floor_area_unit):
                                raise MissingFloorAreaUnit(f"{label}: floor area unit is missing")
                            actual_headers["G"] = BUILDING_HEADERS["G"]
                        elif heading in ("床面積(m2)", "床面積(平方メートル)"):
                            actual_headers["G"] = BUILDING_HEADERS["G"]
                    if actual_headers != headers:
                        raise ValueError(f"{label}: unexpected property assessment headings or units")
                    verified_headers = True
                if value("D") in selected_rows:
                    if not (verified_title and verified_headers):
                        raise ValueError(f"{label}: missing property assessment title or headings")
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


def national_building_totals(workbook, entry):
    label = entry["archive"]
    header = {"A1": "2総括表", "F3": "全国計", "C6": "棟数", "D6": "床面積", "E6": "決定価格",
              "D8": "(m2)", "E8": "(千円)", "A15": "計", "B15": "総数"}
    columns = dict(zip(BUILDING_MEASURES, ("C15", "D15", "E15"), strict=True))
    with ZipFile(workbook) as book:
        sheet, sheet_ns, rel_ns = workbook_sheet(book)
        if sheet.get("name") != entry["worksheet"]:
            raise ValueError(f"{label}: unexpected national worksheet")
        workbook_target(book, sheet, rel_ns, label)
        strings = workbook_strings(book, sheet_ns)
        sheet_data = read_xml(book, SHEET_PATH)
        cells = {}
        for cell in sheet_data.findall(f"{sheet_ns}sheetData/{sheet_ns}row/{sheet_ns}c"):
            address = cell.get("r")
            if address in header or address in columns.values():
                if address in cells:
                    raise ValueError(f"{label}: duplicate national worksheet cell {address}")
                cells[address] = workbook_value(cell, sheet_ns, strings)
    if {address: heading_text(cells.get(address)) for address in header} != header:
        raise ValueError(f"{label}: national table does not confirm the expected floor area and price units")
    totals = {f"buildings.{measure}": cells.get(col) for measure, col in columns.items()}
    if any(type(value) is not int or value <= 0 for value in totals.values()):
        raise ValueError(f"{label}: missing or invalid national building totals")
    return totals


def read_year(entry, land_workbook, building_workbook, national_workbook=None):
    year = entry["year"]
    building = entry["buildings"]
    official_totals = (national_building_totals(national_workbook, building["nationalVerification"])
                       if national_workbook is not None else None)
    # Prime the building workbook to check its header before reading municipal rows from both workbooks.
    building_rows = table_rows(building_workbook, building, confirmed_floor_area_unit=official_totals is not None)
    with closing(building_rows):
        first_building = next(building_rows, None)
        rows = collect_year(year, table_rows(land_workbook, entry))
        records = chain((first_building,), building_rows) if first_building is not None else ()
        buildings = collect_building_year(year, records, rows)
    if official_totals is not None:
        totals = nationwide_totals(rows, buildings)
        if any(totals[measure] != value for measure, value in official_totals.items()):
            raise ValueError(f"{year}: municipal building totals differ from the official national table")
    return rows, buildings


def nationwide_totals(land, buildings):
    return {
        **{f"land.{measure}": sum(row[measure] or 0 for row in land.values()) for measure in MEASURES},
        **{f"buildings.{measure}": sum(row["total"][measure] for row in buildings.values())
           for measure in BUILDING_MEASURES},
    }


def verify_nationwide_totals(year, totals, previous):
    for measure, total in totals.items():
        if total <= 0:
            raise ValueError(f"{year}: {measure} has no positive nationwide total")
        # A change of this size across all municipalities can indicate a scale or series mismatch.
        if previous is not None and (total * 5 <= previous[measure] or total >= 5 * previous[measure]):
            raise ValueError(f"{year}: {measure} nationwide total differs by at least a factor of 5 from the previous year")


def missing_land_counts(rows):
    """Count each municipality once per measure, across the total and all published uses."""
    return {
        key: sum(row[key] is None or any(row["byUse"][use][key] is None for use in LAND_USES.values())
                 for row in rows.values())
        for key in MEASURES
    }


def build_release(raw_dir):
    annual = defaultdict(list)
    verification = []
    entries = source_entries(raw_dir)
    previous_totals = None
    for entry in entries:
        path = raw_dir / entry["archive"]
        verify_archive(path, entry)
        building_entry = entry["buildings"]
        building_path = raw_dir / building_entry["archive"]
        verify_archive(building_path, building_entry)
        evidence = building_entry.get("nationalVerification")
        national_path = raw_dir / evidence["archive"] if evidence is not None else None
        if national_path is not None:
            verify_archive(national_path, evidence)
        rows, building_rows = read_year(entry, path, building_path, national_path)
        totals = nationwide_totals(rows, building_rows)
        verify_nationwide_totals(entry["year"], totals, previous_totals)
        previous_totals = totals
        for code, row in rows.items():
            annual[code].append({**row, "buildings": building_rows[code]})
        verification.append({
            **entry,
            "buildings": {**building_entry, "areaCount": len(building_rows)},
            "areaCount": len(rows),
            "missingCount": missing_land_counts(rows),
            "zeroAreaCount": sum(row["areaM2"] == 0 for row in rows.values()),
        })
    return package_release({
        "dataset": DATASET,
        "years": [entry["year"] for entry in entries],
        "through": entries[-1]["year"],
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
    print(f"{manifest['years'][0]}–{manifest['through']}: {len(payloads)} areas (version {manifest['version']})")


if __name__ == "__main__":
    main()
