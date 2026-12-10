#!/usr/bin/env python3
"""Publish the 2025 Census's original small-area total population and households."""

import argparse
from collections import Counter, defaultdict
import csv
from datetime import date
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
from urllib.request import urlopen

from check_census_small_areas_catalog import check_catalog
from publish_land_prices import DATA, json_bytes, package_area_release
from publish_retail_rent import verify_flat, write_flat
from source_update_errors import ManualReview, TRANSPORT_ERRORS, fail


DATASET = "census-small-areas"
RAW = DATA / "raw" / DATASET / "2025"
PUBLISHED = DATA / "published" / DATASET
AS_OF = "2025-10-01"
FIRST_PUBLISHED = "2026-12-01"
TABLE = "1-2"
TITLE = "男女別人口及び世帯数－町丁・字等"
ESTAT = "https://www.e-stat.go.jp/stat-search/"
PREFECTURES = {f"{n:02}" for n in range(1, 48)}
MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_WORKER_BYTES = 512 * 1024
SOURCE_COLUMNS = (
    "市区町村コード", "町丁字コード", "地域階層レベル", "都道府県名", "政令市・郡・振興局名",
    "市区町村名", "大字・町名", "字・丁目名", "総数", "男", "女", "-",
)
TABLE_HEADING = f"第{TABLE}表\u3000{TITLE}"
REPORT_HEADING = "【原数値】令和７年国勢調査\u3000小地域集計\u3000（総務省統計局）"
SYMBOLS = {"-": "該当数値がないもの"}


def read_manifest(raw_dir):
    manifest = json.loads((raw_dir / "manifest.json").read_text(encoding="utf-8"))
    if (manifest["dataset"], manifest["reference_date"], manifest["table_number"], manifest["table_title"],
        manifest["encoding"]) != (DATASET, AS_OF, TABLE, TITLE, "cp932"):
        raise ValueError("Unexpected census table edition")
    entries = manifest["archives"]
    if Counter(entry["prefecture_code"] for entry in entries) != Counter(PREFECTURES):
        raise ValueError("Expected exactly one Table 1-2 CSV per prefecture")
    if len({entry["statistical_table_id"] for entry in entries}) != len(PREFECTURES):
        raise ValueError("Duplicate e-Stat table ID")
    file_ids = set()
    for entry in entries:
        prefix = entry["prefecture_code"]
        table_id = entry["statistical_table_id"]
        digest = entry["sha256"]
        filename = f"2025-{prefix}.csv"
        published = date.fromisoformat(entry["catalog_release_or_updated_date"])
        if (entry["file"] not in (filename, f"revisions/{prefix}/{digest}/{filename}")
                or not re.fullmatch(r"[0-9]{12}", table_id)
                or entry["source_url"] != f"{ESTAT}file-download?statInfId={table_id}&fileKind=1"
                or entry["catalog_url"] != f"{ESTAT}files?stat_infid={table_id}"
                or published < date.fromisoformat(FIRST_PUBLISHED)
                or not 0 < entry["size_bytes"] <= MAX_SOURCE_BYTES
                or not re.fullmatch(r"[a-f0-9]{64}", digest)):
            raise ValueError(f"{prefix}: invalid source metadata for Table {TABLE}")
        if "catalog_file_id" in entry or "catalog_release_count" in entry:
            file_id = entry.get("catalog_file_id")
            release_count = entry.get("catalog_release_count")
            if (not isinstance(file_id, str) or not re.fullmatch(r"[0-9]{12}", file_id) or file_id in file_ids
                    or type(release_count) is not int or release_count < 1):
                raise ValueError(f"{prefix}: invalid or duplicate e-Stat download revision metadata")
            file_ids.add(file_id)
    return manifest


def read_source(raw_dir, entry):
    path = raw_dir / entry["file"]
    with path.open("rb") as file:
        data = file.read(MAX_SOURCE_BYTES + 1)
    if len(data) != entry["size_bytes"] or sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError(f"{path}: size or SHA-256 differs from the source manifest")
    return data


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
    if (any(len(row) != 13 for row in header) or
            tuple(row[0] for row in header) != ("1", "2", "3", "4") or
            header[0][1] != REPORT_HEADING or header[1][1] != TABLE_HEADING or
            header[2][9:] != ["人口", "人口", "人口", "世帯数"] or
            tuple(header[3][1:]) != SOURCE_COLUMNS):
        raise ValueError(f"{prefix}: unexpected original Table {TABLE} headings")

    areas = {}
    keys = defaultdict(dict)
    for line, record in enumerate(records, start=5):
        if len(record) != 13 or record[0] != str(line):
            raise ValueError(f"{prefix}: unexpected CSV row at {line}")
        _, area, town_code, level, prefecture, _, name, town, aza, population, _, _, households = record
        label = f"{prefix}:{line} ({area}/{town_code})"
        if (not re.fullmatch(f"{prefix}[0-9]{{3}}", area) or prefecture != entry["prefecture_name"] or not name.strip()
                or any(re.search(r"[\x00-\x1f\x7f]", value) for value in (name, town, aza))):
            raise ValueError(f"{label}: invalid municipality or source name")
        width = {"2": 4, "3": 4, "4": 6}.get(level)
        if not ((level == "1" and town_code == "-") or (width and re.fullmatch(rf"[0-9]{{{width}}}", town_code))):
            raise ValueError(f"{label}: invalid source town code or level")
        if town_code in keys[area] or (not keys[area]) != (level == "1"):
            raise ValueError(f"{label}: town code duplicated or missing first municipality row")
        keys[area][town_code] = int(level)
        result = areas.setdefault(area, {
            "areaCode": area, "areaName": name, "asOf": AS_OF,
            "source": entry["catalog_url"], "statisticalTableId": entry["statistical_table_id"], "rows": [],
        })
        if result["areaName"] != name:
            raise ValueError(f"{label}: municipality has more than one source name")
        result["rows"].append({
            "townCode": town_code, "level": int(level), "townName": town, "azaName": aza,
            "population": published_count(population, f"{label} population"),
            "households": published_count(households, f"{label} households"),
        })

    if not areas:
        raise ValueError(f"{prefix}: empty CSV")
    for area, records in keys.items():
        for code, level in records.items():
            if level == 4 and records.get(code[:4]) != 3:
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
        levels.update(str(row["level"]) for row in rows)
        symbols.update(cell for row in rows for cell in (row["population"], row["households"]) if isinstance(cell, str))
        archives[entry["prefecture_code"]] = {
            "prefectureName": entry["prefecture_name"], "statisticalTableId": entry["statistical_table_id"],
            "publishedOrUpdated": entry["catalog_release_or_updated_date"], "source": entry["catalog_url"],
            "archiveSource": entry["source_url"], "archiveSha256": entry["sha256"], "archiveBytes": entry["size_bytes"],
            "municipalityCount": len(edition), "rowCount": len(rows),
        }

    manifest = {
        "dataset": DATASET, "schemaVersion": 1, "year": 2025, "asOf": AS_OF, "tableNumber": TABLE,
        "source": raw["source"], "terms": raw["terms"], "credit": raw["credit"],
        "units": {"population": "人", "households": "世帯"},
        "archives": archives, "rowCount": sum(levels.values()), "municipalityCount": len(areas),
        "levels": dict(levels), "sourceSymbols": dict(symbols), "symbolDefinitions": SYMBOLS,
        "symbolSource": "https://www.stat.go.jp/data/kokusei/2025/kekka/pdf/ug_02.pdf",
        "methods": {
            "counts": "第1-2表の人口「総数」と世帯数の公表欄を採用。原表の記号はそのまま保持。",
            "geography": "原表の市区町村コード、町丁字コードと地域階層レベル（1 市区町村、2 末端の大字・町、3 字・丁目を含む大字・町、4 字・丁目）。集計行も原表の公表値。",
            "coverage": "2025年10月1日の原数値。47都道府県の第1-2表だけを使い、欠測値の補完・差し引き・別表の組合せを行わない。",
        },
    }
    return package_area_release(manifest, areas)


def download_source(entry):
    with urlopen(entry["source_url"], timeout=30) as response:
        url = urlsplit(response.geturl())
        if (response.status != 200 or url.scheme != "https" or url.hostname != "www.e-stat.go.jp"):
            raise ValueError(f"Unexpected remote response for {entry['statistical_table_id']}")
        latest = response.read(MAX_SOURCE_BYTES + 1)
    if not 0 < len(latest) <= MAX_SOURCE_BYTES:
        raise ValueError(f"Invalid remote CSV size for {entry['statistical_table_id']}")
    return latest


def check_sources(raw_dir, scope):
    """Manually compare the retained bytes with the same official IDs today."""
    manifest = read_manifest(raw_dir)
    selected = [row for row in manifest["archives"] if scope in ("all", row["prefecture_code"])]
    changes = []
    for index, entry in enumerate(selected):
        if index:
            time.sleep(0.6)
        read_source(raw_dir, entry)
        latest = download_source(entry)
        read_areas(latest, entry)
        digest = sha256(latest).hexdigest()
        if digest != entry["sha256"] or len(latest) != entry["size_bytes"]:
            changes.append((entry["prefecture_code"], entry["statistical_table_id"], entry["sha256"], digest, len(latest)))
    if changes:
        raise ValueError("Official CSV bytes changed; review outside the retained directory: " + json.dumps(changes))
    return len(selected)


def verify_worker_sizes(manifest, payloads):
    sizes = {code: len(content) for code, content in payloads.items()}
    largest = max(sizes, key=sizes.get)
    manifest_size = len(json_bytes(manifest))
    if manifest_size > MAX_WORKER_BYTES or sizes[largest] > MAX_WORKER_BYTES:
        raise ValueError(f"Worker 512 KiB limit exceeded (manifest {manifest_size} B, largest area {largest} {sizes[largest]} B)")
    return manifest_size, largest, sizes[largest]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--output", type=Path, default=PUBLISHED)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--verify", action="store_true", help="Check the published files without rewriting them")
    action.add_argument("--check-source", choices=["all", *sorted(PREFECTURES)],
                        help="Explicitly compare the retained CSV bytes with e-Stat; never overwrite them")
    action.add_argument("--check-catalog", nargs="?", const="all", choices=["all", *sorted(PREFECTURES)],
                        help="Compare official e-Stat listing table/file IDs, dates, and revision counts without downloading CSVs")
    args = parser.parse_args()
    try:
        if args.check_catalog:
            report = check_catalog(read_manifest(args.raw)["archives"], args.check_catalog)
            print(json.dumps(report, ensure_ascii=False))
            if report["needsReview"]:
                return ManualReview.exit_status
            return int(report["changed"])
        if args.check_source:
            print(f"Official bytes match for {check_sources(args.raw, args.check_source)} CSV file(s)")
            return
        manifest, payloads = build_release(args.raw)
        manifest_size, largest, largest_size = verify_worker_sizes(manifest, payloads)
        if args.verify:
            verify_flat(args.output, manifest, payloads)
        else:
            write_flat(args.output, manifest, payloads)
        print(f"{manifest['asOf']}: {manifest['rowCount']} rows in {len(payloads)} areas; "
              f"manifest {manifest_size} B, largest area {largest} {largest_size} B (version {manifest['version']})")
    except (OSError, ValueError, KeyError, csv.Error, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


if __name__ == "__main__":
    raise SystemExit(main())
