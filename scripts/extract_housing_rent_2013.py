#!/usr/bin/env python3
"""Normalize official 2013 table 84 rents from pinned prefecture workbooks."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import sys


DOWNLOAD = "https://www.e-stat.go.jp/stat-search/file-download"
TABLE_TITLE = "住宅の建て方(5区分)，延べ面積(6区分)，１か月当たり家賃(19区分)別民営借家(専用住宅)数―市区"
PREFECTURES = tuple(f"{index:02d}" for index in range(1, 48))
XLRD_VERSION = "2.0.2"
XLRD_INSTALL = "python3 -m pip install --require-hashes --only-binary=:all: -r requirements-housing-rent.txt"
AREA_TYPES = {"36": "1", "46": "2", "56": "0"}
BUILDINGS = (
    ("民営借家(専用住宅)総数", "52-Q"),
    ("一戸建", "7-A"),
    ("長屋建", "7-B"),
    ("共同住宅(木造)", "7-C1"),
    ("共同住宅(非木造)", "7-C2"),
    ("その他", "Others"),
)
FLOOR_AREAS = (
    ("29㎡以下", "and under"), ("30～49㎡", ""), ("50～69", ""),
    ("70～99", ""), ("100～149", ""), ("150㎡以上", "and over"),
)
RENT_BAND_EDGES = (0, 1, 5000, 10000, 15000, 20000, 25000, 30000, 40000, 50000, 60000,
                   70000, 80000, 90000, 100000, 110000, 120000, 150000, 200000)


def rent_band_label(lower, upper):
    if lower == 0:
        return "0円"
    if upper is None:
        return f"{lower:,}円以上"
    return f"{lower:,}～{upper:,}円未満"


RENT_BANDS = (
    {"code": "00", "label": "総数", "lowerYen": None, "upperYenExclusive": None},
    *({"code": f"{index:02d}", "label": rent_band_label(lower, upper),
       "lowerYen": lower, "upperYenExclusive": upper}
      for index, (lower, upper) in enumerate(zip(RENT_BAND_EDGES, (*RENT_BAND_EDGES[1:], None), strict=True), 1)),
    {"code": "99", "label": "不詳", "lowerYen": None, "upperYenExclusive": None},
)
LEGACY_BAND_LABELS = (
    "0円", "1～5,000円未満", *(band["label"].removesuffix("円未満") for band in RENT_BANDS[3:19]),
    "200,000円以上", "不詳",
)


def read_rent_band_counts(values):
    if len(values) != len(RENT_BANDS):
        raise ValueError("Unexpected number of rent band count cells")
    counts = []
    for value in values:
        if value is None or value == "":
            counts.append(None)
        elif value == "-":
            counts.append(value)
        elif (type(value) is int or type(value) is float and value.is_integer()) and 0 <= value <= 2**53 - 1:
            counts.append(int(value))
        else:
            raise ValueError(f"Unexpected rent band count {value!r}")
    total = counts[0]
    if type(total) is int and any(type(count) is int and count > total for count in counts[1:]):
        raise ValueError("Rent band count exceeds the published total")
    return counts


def check_legacy_band_headers(sheet, offset=0):
    total, measure = ("".join(str(sheet.cell_value(7 + offset, column)).split()) for column in (9, 10))
    labels = tuple("".join(str(value).split()) for value in sheet.row_values(9 + offset)[10:30])
    if (total, measure, labels) != ("総数", "１か月当たり家賃", LEGACY_BAND_LABELS):
        raise ValueError("Unexpected 2013 rent band count headers")


def read_mean(value):
    if value == "-":
        return value
    if value == "":
        return None
    if isinstance(value, float) and value.is_integer() and 0 <= value <= 2**53 - 1:
        return int(value)
    raise ValueError(f"unexpected nonzero-rent mean {value!r}")


def read_region(sheet, heading, prefecture):
    # B has the official five-digit geographic code plus the original survey
    # classification. H has the source caption with an abbreviated numeric prefix.
    source_id = sheet.cell_value(heading + 1, 1).strip()
    name_heading = sheet.cell_value(heading, 7)
    match = re.fullmatch(r"([0-9]{5})(36|46|56)", source_id)
    name = re.fullmatch(r"([0-9]{3})\s+(\S.*)", name_heading.strip())
    if not match or not name or match[1] != prefecture + name[1]:
        raise ValueError(f"row {heading + 1}: inconsistent geographic code or caption")

    # The source prints administrative ward names on their own. Retain that
    # label and the source code rather than assigning a modern parent/caption.
    return match[1], {
        "year": 2013,
        "areaName": "".join(name[2].split()),
        "areaTypeCode": AREA_TYPES[match[2]],
        "sourceAreaIdentifier": source_id,
        **read_values(sheet, heading, source_id),
    }


def read_values(sheet, heading, source_id):
    def check_row(position, label, short_label):
        row = sheet.row_values(heading + position)
        if (row[0].strip(), row[1].strip(), row[5], "".join(row[7].split()), row[8]) != (
            "203", source_id, position, label, short_label,
        ):
            raise ValueError(f"row {heading + position + 1}: unexpected building or floor-area code")
        return row

    def read_rent_row(position, label, short_label):
        row = check_row(position, label, short_label)
        try:
            return read_mean(row[31]), read_rent_band_counts(row[9:30])
        except ValueError as error:
            raise ValueError(f"row {heading + position + 1}: {error}") from error

    values = {}
    rent_band_counts = {}
    for index, (label, short_label) in enumerate(BUILDINGS):
        position = 1 + index * 8
        mean, counts = read_rent_row(position, label, short_label)
        floors = {"0": mean}
        count_floors = {"0": counts}
        if label != "その他":
            for code, (floor_label, floor_short_label) in enumerate(FLOOR_AREAS, 1):
                floors[str(code)], count_floors[str(code)] = read_rent_row(position + code, floor_label, floor_short_label)
            if check_row(position + 7, "１住宅当たり延べ面積(㎡)", "AV-2")[31] != "-":
                raise ValueError(f"row {heading + position + 8}: unexpected rent on average-area row")
        values[str(index)] = floors
        rent_band_counts[str(index)] = count_floors
    return {"values": values, "rentBandCounts": rent_band_counts}


def extract_sheet(sheet, prefecture):
    if (sheet.name != "B203" or sheet.ncols != 32 or sheet.nrows <= 17 or (sheet.nrows - 17) % 42
            or sheet.cell_value(3, 8).strip() != "第84表"
            or sheet.cell_value(3, 9) != TABLE_TITLE
            or sheet.cell_value(7, 30) != "１か月当たり家賃(円)"
            or "".join(sheet.cell_value(9, 31).split()) != "家賃0円を含まない"):
        raise ValueError("unexpected Table 84 worksheet layout or rent definition")
    check_legacy_band_headers(sheet)
    for heading in range(17, sheet.nrows, 42):
        yield read_region(sheet, heading, prefecture)


def read_archive(archive_dir, entry):
    prefecture, stat_id = entry["prefectureCode"], entry["statInfId"]
    name = f"table-84-{prefecture}-{stat_id}.xls"
    source = f"{DOWNLOAD}?statInfId={stat_id}&fileKind=0"
    if (prefecture not in PREFECTURES or not re.fullmatch(r"[0-9]{12}", stat_id)
            or entry["archive"] != name or entry["archiveSource"] != source):
        raise ValueError(f"{prefecture}: invalid official source metadata")
    path = archive_dir / name
    workbook = open_pinned_workbook(path, entry)
    try:
        if workbook.sheet_names() != ["B203"]:
            raise ValueError("expected only worksheet B203")
        records = list(extract_sheet(workbook.sheet_by_name("B203"), prefecture))
        if len(records) != entry["areaCount"]:
            raise ValueError("worksheet coverage differs from the archive manifest")
        return records
    except ValueError as error:
        raise ValueError(f"{path}: {error}") from error
    finally:
        workbook.release_resources()


def open_pinned_workbook(path, entry):
    try:
        data = path.read_bytes()
    except FileNotFoundError as error:
        raise ValueError(f"Missing source workbook {path}; restore the pinned original from {entry['archiveSource']}") from error
    if len(data) != entry["archiveBytes"] or sha256(data).hexdigest() != entry["archiveSha256"]:
        raise ValueError(f"{path}: size or SHA-256 differs from the archive manifest")

    try:
        import xlrd
    except ModuleNotFoundError as error:
        if error.name != "xlrd":
            raise
        raise ValueError(f"The 2013 workbooks require xlrd {XLRD_VERSION}. Install it with {XLRD_INSTALL}") from error
    if xlrd.__version__ != XLRD_VERSION:
        raise ValueError(f"Expected xlrd {XLRD_VERSION} for 2013 workbooks. Install it with {XLRD_INSTALL}")

    try:
        return xlrd.open_workbook(file_contents=data, on_demand=True)
    except xlrd.XLRDError as error:
        raise ValueError(f"{path}: {error}") from error


def extract_table84(archive_dir, manifest):
    entries = manifest["archives"]
    if (tuple(sorted(entry["prefectureCode"] for entry in entries)) != PREFECTURES
            or manifest["surveyDate"] != "2013-10-01" or manifest["tableNumber"] != "84"):
        raise ValueError("expected exactly one 2013 Table 84 archive per prefecture")
    result = {}
    for entry in entries:
        for code, annual in read_archive(archive_dir, entry):
            if code in result:
                raise ValueError(f"duplicate source area code {code}")
            result[code] = annual
    if Counter(record["areaTypeCode"] for record in result.values()) != manifest["geographyCountByAreaTypeCode"]:
        raise ValueError("nationwide geographic coverage differs from the archive manifest")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive_dir", type=Path, help="Directory containing the 47 pinned original XLS files")
    args = parser.parse_args()
    try:
        manifest = json.loads((args.archive_dir / "manifest.json").read_bytes())
        records = extract_table84(args.archive_dir, manifest)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")
    json.dump(records, sys.stdout, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    print()


if __name__ == "__main__":
    main()
