#!/usr/bin/env python3
"""Publish MLIT condominium transaction counts and areas from the retained XLSX."""

import argparse
from datetime import date, timedelta
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from xml.etree import ElementTree
from zipfile import ZipFile

from check_urban_redevelopment_sources import normalized
from market_region_files import verify_files, write_release
from publish_existing_home_sales_volume import (
    ARCHIVE_KEYS, ARCHIVE_LIMIT, ARCHIVE_URL, DIGEST, EDITION_KEYS, MONTH, REGIONS, RELEASE_URL,
    WORKBOOK_ERRORS, next_month, numeric,
)
from publish_housing_rent import REL_NS, XLSX_NS, cell_value, read_xml
from publish_retail_rent import json_bytes
from publish_urban_redevelopment import DATA, LICENSE, TERMS


DATASET = "condo-transactions"
RAW = DATA / "raw" / DATASET
PUBLISHED = DATA / "published" / DATASET
SOURCE = "https://www.mlit.go.jp/totikensangyo/totikensangyo_tk5_000085.html"
METHODOLOGY = "https://www.mlit.go.jp/common/001360418.pdf"
CREDIT = "国土交通省「不動産取引件数・面積」を街模様が加工（マンションの取引件数・取引面積を抽出）"
FIRST_MONTH = "2008-04"
EXCEL_EPOCH = date(1899, 12, 30)
SHEET_LIMIT = 4 * 1024 * 1024
CELL = re.compile(r"([A-Z]+)([1-9][0-9]*)")
HEADERS = {"P5": "マンション（区分所有）", "P6": "Condominiums", "P9": "取引件数", "W9": "取引面積（㎡）"}
METADATA_CELLS = {*HEADERS, "CR1", "CS1"}
FOOTNOTE = ("※当取引件数は、不動産価格指数を作成する際に用いられる、建物の移転登記と土地の移転登記との"
            "突合が可能であったものの件数であり")


def read_region(title, sheet, strings):
    metadata = {}
    rows = []
    expected_month = FIRST_MONTH
    previous_number = 0
    found_footnote = False
    code, prefectures = REGIONS[title]
    for node in sheet.findall(f"{XLSX_NS}sheetData/{XLSX_NS}row"):
        number = int(node.attrib["r"])
        if number <= previous_number:
            raise ValueError(f"{title}: repeated or out-of-order worksheet row {number}")
        previous_number = number
        cells = {}
        populated = False
        for cell in node.findall(f"{XLSX_NS}c"):
            coordinate = cell.get("r", "")
            ref = CELL.fullmatch(coordinate)
            if ref is None or int(ref[2]) != number or ref[1] in cells:
                raise ValueError(f"{title}: invalid or repeated worksheet coordinate {coordinate}")
            cells[ref[1]] = cell
            if number < 11 and coordinate in METADATA_CELLS:
                metadata[coordinate] = cell_value(cell, strings)
            if not populated:
                populated = any(cell.find(f"{XLSX_NS}{tag}") is not None for tag in ("v", "f", "is"))
        if number < 11 or not populated:
            continue
        month_cell = cells.get("A")
        if month_cell is None:
            raise ValueError(f"{title}: missing transaction month in row {number}")
        serial = cell_value(month_cell, strings)
        if isinstance(serial, str) and normalized(serial).startswith(normalized(FOOTNOTE)) and not found_footnote:
            found_footnote = True
            continue
        if found_footnote or type(serial) is not int:
            raise ValueError(f"{title}: unexpected transaction month in A{number}")
        timestamp = EXCEL_EPOCH + timedelta(days=serial)
        if timestamp.isoformat() != expected_month + "-01":
            raise ValueError(f"{title}: expected transaction month {expected_month}, found {timestamp}")
        count = numeric(cells.get("P"), count=True)
        area = numeric(cells.get("W"))
        # Excel stores binary numbers, so the XML may add digits beyond the published hundredths.
        area_sqm = round(area, 2)
        if area < 0 or abs(area - area_sqm) > 1e-8:
            raise ValueError(f"{title} {expected_month}: invalid transaction area in W{number}")
        rows.append({"month": expected_month, "count": count, "areaSqm": area_sqm})
        expected_month = next_month(expected_month)
    if str(metadata.get("CR1")) != code or metadata.get("CS1") != title:
        raise ValueError(f"{title}: worksheet region code or title changed")
    for coordinate, heading in HEADERS.items():
        if normalized(str(metadata.get(coordinate, ""))) != normalized(heading):
            raise ValueError(f"{title}: unexpected condominium classification or unit in {coordinate}")
    if not rows or not found_footnote:
        raise ValueError(f"{title}: missing transaction data or source footnote")
    return {"code": code, "name": title, "prefectureCodes": prefectures.split(), "rows": rows}


def read_workbook(archive):
    result = {}
    with ZipFile(BytesIO(archive)) as workbook:
        root = read_xml(workbook, "xl/workbook.xml")
        properties = root.find(f"{XLSX_NS}workbookPr")
        if properties is not None and properties.get("date1904", "0") not in {"0", "false"}:
            raise ValueError("Unexpected calendar in the official transaction workbook")
        paths = {node.get("Id"): node.get("Target") for node in read_xml(workbook, "xl/_rels/workbook.xml.rels")}
        strings = ["".join(node.text or "" for node in item.iter(f"{XLSX_NS}t"))
                   for item in read_xml(workbook, "xl/sharedStrings.xml")]
        used_paths = set()
        for sheet in root.findall(f"{XLSX_NS}sheets/{XLSX_NS}sheet"):
            name = sheet.attrib["name"]
            title = next((region for region in REGIONS if name.startswith(region)), None)
            target = paths[sheet.attrib[f"{REL_NS}id"]]
            if title is None or title in result or target in used_paths or not re.fullmatch(r"worksheets/sheet[0-9]+\.xml", target):
                raise ValueError(f"Unexpected or repeated transaction worksheet: {name!r}")
            used_paths.add(target)
            member = f"xl/{target}"
            if workbook.getinfo(member).file_size > SHEET_LIMIT:
                raise ValueError(f"{title}: transaction worksheet is larger than expected")
            result[title] = read_region(title, ElementTree.fromstring(workbook.read(member)), strings)
    if result.keys() != REGIONS.keys() or len({series["rows"][-1]["month"] for series in result.values()}) != 1:
        raise ValueError("The 16 official transaction regions are incomplete or have different latest months")
    blocks = [region["rows"] for region in result.values() if region["code"].startswith("2-")]
    for national, *block_rows in zip(result["全国"]["rows"], *blocks, strict=True):
        if national["count"] != sum(row["count"] for row in block_rows):
            raise ValueError(f"{national['month']}: national transaction count differs from the nine regions")
        if round(national["areaSqm"] * 100) != sum(round(row["areaSqm"] * 100) for row in block_rows):
            raise ValueError(f"{national['month']}: national transaction area differs from the nine regions")
    return [result[title] for title in REGIONS]


def archive_filename(entry):
    return f"transactions-{entry['through']}-{entry['archiveSha256'][:12]}.xlsx"


def validate_edition(entry):
    through, released = entry["through"], entry["releasedOn"]
    if (not MONTH.fullmatch(through) or through < FIRST_MONTH or not DIGEST.fullmatch(entry["archiveSha256"])
            or date.fromisoformat(released).isoformat() != released or released < through + "-01"
            or not ARCHIVE_URL.fullmatch(entry["archiveSource"]) or not RELEASE_URL.fullmatch(entry["releaseSource"])):
        raise ValueError("Unexpected condominium transaction edition")


def read_manifest(raw_dir):
    manifest = json.loads((raw_dir / "manifest.json").read_bytes())
    if (manifest["schemaVersion"] != 1 or manifest["dataset"] != DATASET or manifest["source"] != SOURCE
            or manifest["methodologySource"] != METHODOLOGY or manifest["credit"] != CREDIT
            or manifest["license"] != LICENSE or manifest["terms"] != TERMS or not isinstance(manifest["history"], list)):
        raise ValueError("Unexpected condominium transaction manifest")
    digests = set()
    previous = None
    for entry in [*manifest["history"], manifest]:
        validate_edition(entry)
        digest, size = entry["archiveSha256"], entry["archiveBytes"]
        if (entry["file"] != archive_filename(entry) or type(size) is not int or not 0 < size <= ARCHIVE_LIMIT
                or digest in digests or (previous and (entry["through"] < previous["through"]
                                                       or entry["releasedOn"] < previous["releasedOn"]))):
            raise ValueError("Invalid, duplicate or out-of-order workbook in the transaction manifest")
        digests.add(digest)
        previous = entry
    return manifest


def read_archive(raw_dir, entry):
    path = raw_dir / entry["file"]
    if path.stat().st_size != entry["archiveBytes"]:
        raise ValueError(f"{path.name}: size differs from the manifest")
    body = path.read_bytes()
    if sha256(body).hexdigest() != entry["archiveSha256"]:
        raise ValueError(f"{path.name}: SHA-256 differs from the manifest")
    return body


def build_release(manifest, archive):
    series = read_workbook(archive)
    if series[0]["rows"][-1]["month"] != manifest["through"]:
        raise ValueError("The transaction workbook's latest month differs from the official release month")
    release = {key: manifest[key] for key in (*ARCHIVE_KEYS, "dataset", "schemaVersion", "source", "methodologySource",
                                              "license", "terms", "credit")}
    release.update(firstMonth=FIRST_MONTH, frequency="monthly", propertyType="マンション（区分所有）",
                   population="土地と建物の所有権移転登記を突合できた取引。主に中古を対象。",
                   countUnit="transactions", areaUnit="m²", releaseLagMonthsApprox=3, revisionWindowMonths=3,
                   series=series)
    return {**release, "version": sha256(json_bytes(release)).hexdigest()}


def load_release(raw_dir):
    manifest = read_manifest(raw_dir)
    files = {"manifest.json", manifest["file"], *(entry["file"] for entry in manifest["history"])}
    if {str(path.relative_to(raw_dir)) for path in raw_dir.rglob("*") if path.is_file()} != files:
        raise ValueError("Unexpected or missing retained transaction workbooks")
    for entry in manifest["history"]:
        read_archive(raw_dir, entry)
    return manifest, build_release(manifest, read_archive(raw_dir, manifest))


def verify_release(raw_dir, output_dir):
    manifest, release = load_release(raw_dir)
    verify_files(output_dir, release)
    return manifest, release


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--output", type=Path, default=PUBLISHED, help="Directory containing current.json")
    parser.add_argument("--verify", action="store_true", help="Verify retained workbooks and published JSON")
    args = parser.parse_args()
    try:
        if args.verify:
            verify_release(args.raw, args.output)
        else:
            _, release = load_release(args.raw)
            write_release(args.output, release)
    except (OSError, KeyError, TypeError, ValueError, *WORKBOOK_ERRORS) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
