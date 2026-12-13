#!/usr/bin/env python3
"""Publish the MLIT existing-home sales volume index from its retained XLSX."""

import argparse
from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
from math import isfinite
from pathlib import Path
import re
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from check_urban_redevelopment_sources import normalized
from publish_housing_rent import REL_NS, XLSX_NS, cell_value, read_xml
from publish_retail_rent import json_bytes
from publish_urban_redevelopment import DATA, LICENSE, TERMS


DATASET = "existing-home-sales-volume"
RAW = DATA / "raw" / DATASET
PUBLISHED = DATA / "published" / DATASET
MLIT = "https://www.mlit.go.jp"
SOURCE = MLIT + "/totikensangyo/totikensangyo_tk5_000210.html"
DOCUMENT = re.escape(MLIT) + r"/(?:totikensangyo/content|report/press/content|common)/[0-9]{9}"
ARCHIVE_URL = re.compile(DOCUMENT + r"\.xlsx")
RELEASE_URL = re.compile(DOCUMENT + r"\.pdf")
ARCHIVE_LIMIT = 4 * 1024 * 1024
FIRST_MONTH = "2008-01"
MONTH = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")
DIGEST = re.compile(r"[0-9a-f]{64}")
WORKBOOK_ERRORS = (BadZipFile, ParseError, CompressionError, ArithmeticError, IndexError, RuntimeError)
MONTHLY_COLUMNS = frozenset("ABCDEFGHIJKLMNOP")

# Region definitions from the official release's monthly index table.
REGIONS = {
    "全国": ("1", " ".join(f"{code:02}" for code in range(1, 48))),
    "北海道地方": ("2-1", "01"),
    "東北地方": ("2-2", "02 03 04 05 06 07 15"),
    "関東地方": ("2-3", "08 09 10 11 12 13 14 19"),
    "北陸地方": ("2-4", "16 17 18"),
    "中部地方": ("2-5", "20 21 22 23 24"),
    "近畿地方": ("2-6", "25 26 27 28 29 30"),
    "中国地方": ("2-7", "31 32 33 34 35"),
    "四国地方": ("2-8", "36 37 38 39"),
    "九州・沖縄地方": ("2-9", "40 41 42 43 44 45 46 47"),
    "南関東圏": ("3-1", "11 12 13 14"),
    "名古屋圏": ("3-2", "21 23 24"),
    "京阪神圏": ("3-3", "26 27 28"),
    "東京都": ("4-1", "13"),
    "愛知県": ("4-2", "23"),
    "大阪府": ("4-3", "27"),
}
CATEGORIES = {
    "total": ("BCD", "合計（戸建住宅・マンション）", "合計（①＋②）"),
    "totalExcludingCondosUnder30Sqm": ("EFG", "合計（戸建住宅・30㎡未満除くマンション）",
                                     "合計（①＋③ マンションの30㎡未満除く）"),
    "detached": ("HIJ", "戸建住宅", "①戸建住宅"),
    "condo": ("KLM", "マンション（区分所有）", "②マンション（区分所有）"),
    "condoExcludingUnder30Sqm": ("NOP", "マンション（区分所有、30㎡未満除く）",
                                "③マンション（区分所有) 30㎡未満除く"),
}
INDEX_HEADER = "Number of housing transaction Index (average of 2010=100, seasonal adjusted)"
MOM_HEADER = "対前月比（%）"
SAMPLE_HEADER = "サンプル数（季節調整前）"
EDITION_KEYS = ("through", "releasedOn", "releaseSource", "archiveSource", "archiveSha256")
ARCHIVE_KEYS = (*EDITION_KEYS, "archiveBytes", "file")


def next_month(month):
    year, number = map(int, month.split("-"))
    return f"{year + int(number == 12):04}-{number % 12 + 1:02}"


def identifier(row, strings):
    cell = row.get("A")
    return None if cell is None else cell_value(cell, strings)


def numeric(cell, *, count=False):
    if cell is None or cell.find(f"{XLSX_NS}f") is not None:
        raise ValueError("Expected a workbook value without a formula")
    location = cell.get("r")
    value = cell.findtext(f"{XLSX_NS}v")
    if cell.get("t", "n") != "n" or value is None:
        raise ValueError(f"Expected a number at {location}")
    parsed = Decimal(value)
    if not parsed.is_finite() or (count and (parsed < 0 or parsed % 1)):
        raise ValueError(f"Unexpected value at {location}: {value}")
    if count:
        return int(parsed)
    result = float(parsed)
    if not isfinite(result):
        raise ValueError(f"Unexpected value at {location}: {value}")
    return result


def read_series(title, sheet, strings):
    cells = {}
    for node in sheet.findall(f"{XLSX_NS}sheetData/{XLSX_NS}row"):
        number = node.get("r")
        row = {}
        for cell in node.findall(f"{XLSX_NS}c"):
            ref = re.fullmatch(r"([A-Z]+)([1-9][0-9]*)", cell.get("r", ""))
            if ref is None or ref[2] != number or ref[1] in row:
                raise ValueError(f"{title}: invalid or repeated workbook coordinate")
            row[ref[1]] = cell
        if int(number) in cells:
            raise ValueError(f"{title}: repeated worksheet row")
        cells[int(number)] = row

    def label(column, number):
        return normalized(cell_value(cells[number][column], strings) or "")

    code, prefectures = REGIONS[title]
    if title == "全国":
        valid_region = label("N", 1) == code and label("O", 1) == title
    else:
        valid_region = label("N", 1).startswith(code + title)
    if not valid_region or not label("P", 3).startswith("各数値は確報値である"):
        raise ValueError(f"{title}: workbook region or publication status changed")
    for (index, mom, sample), _, header in CATEGORIES.values():
        if (not label(index, 4).startswith(normalized(header))
                or not label(index, 7).startswith(normalized("指数（季節調整値）"))
                or label(index, 8) != normalized(INDEX_HEADER) or label(mom, 7) != normalized(MOM_HEADER)
                or not label(sample, 7).startswith(normalized(SAMPLE_HEADER))):
            raise ValueError(f"{title}: unexpected housing type, index base, or measure in {index}4:{sample}8")

    rows = []
    expected = FIRST_MONTH
    annual_table = False
    for number, row in sorted(cells.items()):
        if number < 9:
            continue
        value = identifier(row, strings)
        if isinstance(value, str) and normalized(value).startswith("年次"):
            annual_table = True
            continue
        if annual_table:
            # Keep the workbook's separately labeled annual table in the archive.
            if isinstance(value, int) and 100000 <= value <= 999999:
                raise ValueError(f"{title}: monthly data appears in the annual table")
            continue
        populated = {column for column, cell in row.items() if cell.find(f"{XLSX_NS}v") is not None
                     or cell.find(f"{XLSX_NS}f") is not None or cell.find(f"{XLSX_NS}is") is not None}
        if not populated:
            continue
        if populated - MONTHLY_COLUMNS:
            raise ValueError(f"{title}: unexpected monthly columns")
        if value != int(expected.replace("-", "")):
            raise ValueError(f"{title}: expected month {expected}, observed {value!r}")
        values = {}
        for key, ((index, mom, sample), _, _) in CATEGORIES.items():
            adjusted = numeric(row.get(index))
            if adjusted <= 0:
                raise ValueError(f"{title} {expected}: expected a positive sales volume index")
            change = None
            if rows:
                change = numeric(row.get(mom))
                previous = rows[-1]["values"][key]["seasonallyAdjustedIndex"]
                calculated = 100 * (adjusted / previous - 1)
                # The workbook rounds the change to two decimal places.
                if abs(change - calculated) > 0.005000001:
                    raise ValueError(f"{title} {expected} {key}: month-over-month percent differs from the index")
            elif mom in row and cell_value(row[mom], strings) not in (None, ""):
                raise ValueError(f"{title}: the first monthly row unexpectedly has a prior-month comparison")
            values[key] = {"seasonallyAdjustedIndex": adjusted, "monthOverMonthPercent": change,
                           "sampleCount": numeric(row.get(sample), count=True)}
        for combined, condos in (("total", "condo"),
                                 ("totalExcludingCondosUnder30Sqm", "condoExcludingUnder30Sqm")):
            if values[combined]["sampleCount"] != values["detached"]["sampleCount"] + values[condos]["sampleCount"]:
                raise ValueError(f"{title} {expected}: inconsistent component sample counts")
        if values["condoExcludingUnder30Sqm"]["sampleCount"] > values["condo"]["sampleCount"]:
            raise ValueError(f"{title} {expected}: size-filtered sample exceeds all condominiums")
        rows.append({"month": expected, "values": values})
        expected = next_month(expected)
    if not rows or not annual_table:
        raise ValueError(f"{title}: expected monthly data followed by an annual table")
    return {"code": code, "name": title, "prefectureCodes": prefectures.split(), "rows": rows}


def read_workbook(archive):
    result = {}
    with ZipFile(BytesIO(archive)) as workbook:
        root = read_xml(workbook, "xl/workbook.xml")
        paths = {node.get("Id"): node.get("Target") for node in read_xml(workbook, "xl/_rels/workbook.xml.rels")}
        strings = ["".join(node.text or "" for node in item.iter(f"{XLSX_NS}t"))
                   for item in read_xml(workbook, "xl/sharedStrings.xml")]
        for sheet in root.findall(f"{XLSX_NS}sheets/{XLSX_NS}sheet"):
            title = sheet.get("name")
            target = paths[sheet.get(f"{REL_NS}id")]
            if title not in REGIONS or title in result or not re.fullmatch(r"worksheets/sheet[0-9]+\.xml", target):
                raise ValueError(f"Unexpected or duplicate official worksheet: {title!r}")
            result[title] = read_series(title, read_xml(workbook, f"xl/{target}"), strings)
    if result.keys() != REGIONS.keys() or len({series["rows"][-1]["month"] for series in result.values()}) != 1:
        raise ValueError("The 16 official region sheets are incomplete or cover different periods")
    blocks = [series["rows"] for series in result.values() if series["code"].startswith("2-")]
    for national, *block_rows in zip(result["全国"]["rows"], *blocks, strict=True):
        for key, values in national["values"].items():
            if values["sampleCount"] != sum(row["values"][key]["sampleCount"] for row in block_rows):
                raise ValueError(f"{national['month']} {key}: national sample count differs from the nine blocks")
    return [result[title] for title in REGIONS]


def archive_filename(entry):
    return f"volume-{entry['through']}-{entry['archiveSha256'][:12]}.xlsx"


def validate_edition(entry):
    through, released = entry["through"], entry["releasedOn"]
    if (not MONTH.fullmatch(through) or through < FIRST_MONTH or not DIGEST.fullmatch(entry["archiveSha256"])
            or date.fromisoformat(released).isoformat() != released or released < through + "-01"
            or not ARCHIVE_URL.fullmatch(entry["archiveSource"]) or not RELEASE_URL.fullmatch(entry["releaseSource"])):
        raise ValueError("Unexpected existing-home sales volume edition")


def read_archive(raw_dir, entry):
    validate_edition(entry)
    size = entry["archiveBytes"]
    if entry["file"] != archive_filename(entry) or type(size) is not int or not 0 < size <= ARCHIVE_LIMIT:
        raise ValueError("Unexpected immutable filename or archive size")
    path = raw_dir / entry["file"]
    if path.stat().st_size != size:
        raise ValueError(f"{path.name}: size differs from the manifest")
    body = path.read_bytes()
    if sha256(body).hexdigest() != entry["archiveSha256"]:
        raise ValueError(f"{path.name}: SHA-256 differs from the manifest")
    return body


def read_manifest(raw_dir):
    manifest = json.loads((raw_dir / "manifest.json").read_bytes())
    if (manifest["dataset"] != DATASET or manifest["schemaVersion"] != 1 or manifest["source"] != SOURCE
            or manifest["license"] != LICENSE or manifest["terms"] != TERMS or not manifest["credit"].strip()
            or not isinstance(manifest["history"], list)):
        raise ValueError("Unexpected existing-home sales volume source manifest")
    files = set()
    previous = None
    for entry in [*manifest["history"], manifest]:
        validate_edition(entry)
        if (entry["file"] in files or (previous is not None and
                (entry["through"] < previous["through"] or entry["releasedOn"] < previous["releasedOn"]))):
            raise ValueError("Duplicate or out-of-order workbook in the retained volume history")
        files.add(entry["file"])
        previous = entry
    return manifest


def build_release(manifest, archive):
    series = read_workbook(archive)
    if series[0]["rows"][-1]["month"] != manifest["through"]:
        raise ValueError("The workbook's latest month differs from the official release month")
    release = {key: manifest[key] for key in (*ARCHIVE_KEYS, "dataset", "schemaVersion", "source",
                                              "license", "terms", "credit")}
    release.update(firstMonth=FIRST_MONTH, frequency="monthly", baseYear=2010, baseIndex=100,
                   seasonalAdjustment="seasonally-adjusted", publicationStatus="試験運用（確報値）",
                   population=("建物の売買を原因とする所有権移転登記のうち、個人が購入した既存住宅。"
                               "別荘、セカンドハウス、投資用物件等を含む。"),
                   sampleCountUnit="observations",
                   sampleCountSeasonalAdjustment="original", housingTypes={key: name for key, (_, name, _) in
                                                                           CATEGORIES.items()}, series=series)
    return {**release, "version": sha256(json_bytes(release)).hexdigest()}


def load_release(raw_dir):
    manifest = read_manifest(raw_dir)
    files = {"manifest.json", manifest["file"], *(item["file"] for item in manifest["history"])}
    if {str(p.relative_to(raw_dir)) for p in raw_dir.rglob("*") if p.is_file()} != files:
        raise ValueError("Unexpected or missing retained sales volume workbooks")
    for entry in manifest["history"]:
        read_archive(raw_dir, entry)
    return manifest, build_release(manifest, read_archive(raw_dir, manifest))


def verify_release(raw_dir, output_dir):
    manifest, release = load_release(raw_dir)
    if (output_dir / "current.json").read_bytes() != json_bytes(release):
        raise ValueError("Published volume index differs from the retained workbook")
    return manifest, release


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--output", type=Path, default=PUBLISHED, help="Directory containing current.json")
    parser.add_argument("--verify", action="store_true", help="Verify the retained workbook history and published JSON")
    args = parser.parse_args()
    try:
        if args.verify:
            verify_release(args.raw, args.output)
        else:
            _, release = load_release(args.raw)
            args.output.mkdir(parents=True, exist_ok=True)
            (args.output / "current.json").write_bytes(json_bytes(release))
    except (OSError, KeyError, TypeError, ValueError, *WORKBOOK_ERRORS) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
