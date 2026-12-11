#!/usr/bin/env python3
"""Publish nationwide 2025 Census small-area housing tenure from retained e-Stat CSVs."""

import argparse
from collections import Counter
import csv
from datetime import date
import io
import json
from pathlib import Path
import re

from publish_census_small_areas import ESTAT, MAX_SOURCE_BYTES, PREFECTURES, read_source, verify_worker_sizes
from publish_land_prices import DATA, package_area_release
from publish_retail_rent import verify_flat, write_flat


DATASET = "census-rental-tenure"
RAW = DATA / "raw" / DATASET / "2025"
PUBLISHED = DATA / "published" / DATASET
AS_OF = "2025-10-01"
TABLE = "7-1"
EDITION = "不詳補完値"
TITLE = "住宅の所有の関係別一般世帯数－町丁・字等"
TERMS = "https://www.e-stat.go.jp/terms-of-use"
REPORT_HEADING = f"【{EDITION}】令和７年国勢調査\u3000小地域集計\u3000（総務省統計局）"
TABLE_HEADING = f"第{TABLE}表\u3000{TITLE}"
SOURCE_COLUMNS = (
    "市区町村コード", "町丁字コード", "地域階層レベル", "秘匿処理", "秘匿先情報", "合算地域",
    "都道府県名", "政令市・郡・振興局名", "市区町村名", "大字・町名", "字・丁目名",
    "総数", "住宅に住む一般世帯", "主世帯", "持ち家", "公営・都市再生機構・公社の借家", "民営の借家",
    "給与住宅", "間借り", "住宅以外に住む一般世帯", "住居の種類「不詳」",
)
ROW_FIELDS = (
    "townCode", "level", "townName", "azaName", "housedHouseholds", "privateRenterHouseholds",
    "confidentiality", "mergedInto", "includes",
)
LEVEL_WIDTHS = {"2": 4, "3": 4, "4": 6}
SYMBOLS = {"-": "該当数値がないもの", "X": "秘匿された数値"}
TOWN_CODE = r"[0-9]{4}(?:[0-9]{2})?"


def read_manifest(raw_dir):
    manifest = json.loads((raw_dir / "manifest.json").read_text(encoding="utf-8"))
    if (manifest["dataset"], manifest["reference_date"], manifest["table_number"], manifest["table_title"],
        manifest["encoding"], manifest["terms"]) != (DATASET, AS_OF, TABLE, TITLE, "cp932", TERMS):
        raise ValueError("Unexpected census Table 7-1 source metadata")
    entries = manifest["archives"]
    if Counter(entry["prefecture_code"] for entry in entries) != Counter(PREFECTURES):
        raise ValueError("Expected exactly one Table 7-1 CSV per prefecture")
    if len({entry["statistical_table_id"] for entry in entries}) != len(PREFECTURES):
        raise ValueError("Duplicate e-Stat table ID")
    file_ids = set()
    for entry in entries:
        prefix = entry["prefecture_code"]
        table_id = entry["statistical_table_id"]
        filename = f"2025-{prefix}.csv"
        digest = entry["sha256"]
        if (entry["file"] not in (filename, f"revisions/{prefix}/{digest}/{filename}")
                or not re.fullmatch(r"[0-9]{12}", table_id)
                or entry["catalog_url"] != f"{ESTAT}files?stat_infid={table_id}"
                or entry["source_url"] != f"{ESTAT}file-download?statInfId={table_id}&fileKind=1"
                or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or type(entry["size_bytes"]) is not int or not 0 < entry["size_bytes"] <= MAX_SOURCE_BYTES
                or date.fromisoformat(entry["catalog_release_or_updated_date"]) < date.fromisoformat(AS_OF)):
            raise ValueError(f"{prefix}: invalid archive metadata for Table {TABLE}")
        if "catalog_file_id" in entry or "catalog_release_count" in entry:
            file_id = entry.get("catalog_file_id")
            release_count = entry.get("catalog_release_count")
            if (not isinstance(file_id, str) or not re.fullmatch(r"[0-9]{12}", file_id) or file_id in file_ids
                    or type(release_count) is not int or release_count < 1):
                raise ValueError(f"{prefix}: invalid or duplicate e-Stat download revision metadata")
            file_ids.add(file_id)
    return manifest


def published_count(value, label):
    if value in SYMBOLS:
        return value
    if re.fullmatch(r"[0-9]{1,8}", value):
        return int(value)
    raise ValueError(f"{label}: unrecognized count or source symbol {value!r}")


def read_areas(data, entry):
    prefix = entry["prefecture_code"]
    records = csv.reader(io.StringIO(data.decode("cp932"), newline=""), strict=True)
    header = [next(records, []) for _ in range(4)]
    if (any(len(row) != len(SOURCE_COLUMNS) + 1 for row in header)
            or tuple(row[0] for row in header) != ("1", "2", "3", "4")
            or header[0][1] != REPORT_HEADING or header[1][1] != TABLE_HEADING
            or header[2][12:] != ["一般世帯数"] * 10 or tuple(header[3][1:]) != SOURCE_COLUMNS):
        raise ValueError(f"{prefix}: unexpected Table {TABLE} headings")

    areas = {}
    levels_by_area = {}
    for line, record in enumerate(records, start=5):
        if len(record) != len(SOURCE_COLUMNS) + 1 or record[0] != str(line):
            raise ValueError(f"{prefix}: unexpected CSV row at {line}")
        _, area, code, level, flag, merged_into, includes, prefecture, _, name, town, aza = record[:12]
        label = f"{prefix}:{line} ({area}/{code})"
        if (not re.fullmatch(rf"{prefix}[0-9]{{3}}", area) or prefecture != entry["prefecture_name"]
                or not name.strip() or any(re.search(r"[\x00-\x1f\x7f]", value) for value in (name, town, aza, flag))):
            raise ValueError(f"{label}: invalid municipality or text")
        width = LEVEL_WIDTHS.get(level)
        if not ((level == "1" and code == "-") or (width and re.fullmatch(rf"[0-9]{{{width}}}", code))):
            raise ValueError(f"{label}: invalid source town code or level")
        if ((merged_into and not re.fullmatch(TOWN_CODE, merged_into))
                or (includes and not re.fullmatch(rf"{TOWN_CODE}(?:;{TOWN_CODE})*", includes))):
            raise ValueError(f"{label}: invalid merge metadata")

        levels = levels_by_area.setdefault(area, {})
        if code in levels or (not levels) != (level == "1"):
            raise ValueError(f"{label}: duplicate source town code or missing first municipality row")
        levels[code] = int(level)
        payload = areas.setdefault(area, {
            "areaCode": area, "areaName": name, "statisticalTableId": entry["statistical_table_id"], "rows": [],
        })
        if payload["areaName"] != name:
            raise ValueError(f"{label}: municipality has more than one source name")
        housed = published_count(record[13], label)
        renters = published_count(record[17], label)
        if type(housed) is int and type(renters) is int and renters > housed:
            raise ValueError(f"{label}: private renter households exceed households living in housing")
        payload["rows"].append([code, int(level), town, aza, housed, renters, flag, merged_into, includes])

    if not areas:
        raise ValueError(f"{prefix}: empty CSV")
    for area, levels in levels_by_area.items():
        for code, level in levels.items():
            if level == 4 and levels.get(code[:4]) != 3:
                raise ValueError(f"{area}/{code}: level 4 has no level 3 source parent")
    return areas


def build_release(raw_dir):
    raw = read_manifest(raw_dir)
    areas = {}
    archives = {}
    levels = Counter()
    symbols = Counter()
    for entry in sorted(raw["archives"], key=lambda entry: entry["prefecture_code"]):
        edition = read_areas(read_source(raw_dir, entry), entry)
        if areas.keys() & edition.keys():
            raise ValueError("A municipality appears in more than one CSV")
        areas.update(edition)
        rows = [row for area in edition.values() for row in area["rows"]]
        levels.update(str(row[1]) for row in rows)
        symbols.update(cell for row in rows for cell in row[4:6] if isinstance(cell, str))
        archives[entry["prefecture_code"]] = {
            "prefectureName": entry["prefecture_name"], "statisticalTableId": entry["statistical_table_id"],
            "publishedOrUpdated": entry["catalog_release_or_updated_date"], "source": entry["catalog_url"],
            "archiveSource": entry["source_url"], "archiveSha256": entry["sha256"], "archiveBytes": entry["size_bytes"],
            "municipalityCount": len(edition), "rowCount": len(rows),
        }

    manifest = {
        "dataset": DATASET, "schemaVersion": 1, "year": 2025, "asOf": AS_OF, "tableNumber": TABLE,
        "edition": EDITION, "source": raw["source"], "sourceCatalog": raw["source_catalog"],
        "terms": TERMS, "credit": raw["credit"], "rowFields": ROW_FIELDS, "unit": "世帯",
        "archives": archives, "rowCount": sum(levels.values()), "municipalityCount": len(areas),
        "levels": dict(levels), "sourceSymbols": dict(symbols), "symbolDefinitions": SYMBOLS,
        "methods": {
            "counts": "第7-1表の「住宅に住む一般世帯」と「民営の借家」を使用。原表の秘匿処理・秘匿先情報・合算地域・記号を保持。",
            "geography": "原表の市区町村コード、町丁字コードと地域階層レベル（1 市区町村、2 末端の大字・町、3 字・丁目を含む大字・町、4 字・丁目）。集計行も原表の公表値。",
        },
    }
    return package_area_release(manifest, areas)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--output", type=Path, default=PUBLISHED)
    parser.add_argument("--verify", action="store_true", help="Check the published files without rewriting them")
    args = parser.parse_args()
    try:
        manifest, payloads = build_release(args.raw)
        manifest_size, largest, largest_size = verify_worker_sizes(manifest, payloads)
        if args.verify:
            verify_flat(args.output, manifest, payloads)
        else:
            write_flat(args.output, manifest, payloads)
        print(f"{manifest['asOf']}: {manifest['rowCount']} rows in {len(payloads)} areas; "
              f"manifest {manifest_size} B, largest area {largest} {largest_size} B (version {manifest['version']})")
    except (OSError, ValueError, KeyError, csv.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
