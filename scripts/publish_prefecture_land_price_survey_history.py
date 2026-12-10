#!/usr/bin/env python3
"""Publish annual municipal use medians from the retained national L02 DBF tables."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
from struct import unpack_from
from zipfile import BadZipFile, ZipFile

from ingest_land_prices import sha256
from publish_land_prices import package_area_release
from publish_prefecture_land_price_survey import DATA, LICENSE, SOURCE, TERMS, USE_LABELS, median_value
from publish_retail_rent import verify_flat, write_flat


DATASET = "prefecture-land-price-survey-history"
RAW = DATA / "raw" / "prefecture-land-price-survey"
PUBLISHED = DATA / "published" / DATASET
PREFECTURES = {f"{number:02}000" for number in range(1, 48)}
LEGACY_TERMS = SOURCE + "/ksj/other/agreement_02.html"
DBF_MEMBER_LIMIT = 64 * 1024 * 1024
ARCHIVE_LIMIT = 50 * 1024 * 1024


def read_edition(raw_dir, entry):
    year = entry["year"]
    as_of = f"{year}-07-01"
    name = f"L02-{year % 100:02}"
    digest = entry["archiveSha256"]
    terms = LEGACY_TERMS if year == 2017 else TERMS
    licensing = (LEGACY_TERMS, "商用可") if year == 2017 else (LICENSE, "CC BY 4.0")
    member = entry["dbf"]
    if (entry["asOf"] != as_of or entry["source"] != f"{SOURCE}/ksj/gml/datalist/KsjTmplt-L02-{year}.html"
            or entry["archiveSource"] != f"{SOURCE}/ksj/gml/data/L02/{name}/{name}_GML.zip"
            or entry["terms"] != terms or (entry["license"], entry["licenseLabel"]) != licensing
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or entry["file"] != f"{name}_GML-{digest[:12]}.zip"
            or not re.fullmatch(rf"(?:{name}_GML/)?L02[-_]{year % 100:02}\.dbf", member)
            or not entry["credit"].strip() or type(entry["archiveBytes"]) is not int
            or not 0 < entry["archiveBytes"] <= ARCHIVE_LIMIT
            or type(entry["sourcePointCount"]) is not int or entry["sourcePointCount"] <= 0):
        raise ValueError(f"{year}: invalid historical L02 source manifest")
    path = raw_dir / as_of / entry["file"]
    if path.stat().st_size != entry["archiveBytes"] or sha256(path) != digest:
        raise ValueError(f"{year}: L02 archive size or SHA-256 differs from the approved source")
    with ZipFile(path) as archive:
        info = archive.getinfo(member)
        if info.file_size > DBF_MEMBER_LIMIT:
            raise ValueError(f"{year}: unexpected expanded DBF size")
        with archive.open(info) as stream:
            return summarize_dbf(stream, info.file_size, year, entry["sourcePointCount"])


def dbf_columns(stream, byte_count, year, expected_rows):
    header = stream.read(32)
    if len(header) != 32 or header[0] != 0x03:
        raise ValueError(f"{year}: expected a dBASE III DBF")
    row_count, header_length, row_length = unpack_from("<IHH", header, 4)
    data_end = header_length + row_count * row_length
    if (row_count != expected_rows or header_length < 33 or (header_length - 33) % 32
            or row_length < 1 or byte_count not in (data_end, data_end + 1)):
        raise ValueError(f"{year}: unexpected DBF header, row count or length")
    city_column = b"L02_021" if year <= 2020 else b"L02_020"
    required = {city_column: (b"C", 5), b"L02_001": (b"C", 3), b"L02_002": (b"C", 3),
                b"L02_005": (b"CN", 4), b"L02_006": (b"N", None)}
    fields = {}
    offset = 1
    for _ in range((header_length - 33) // 32):
        descriptor = stream.read(32)
        if len(descriptor) != 32:
            raise ValueError(f"{year}: truncated DBF column table")
        name = descriptor[:11].split(b"\0", 1)[0]
        width = descriptor[16]
        if name in required:
            types, expected_width = required[name]
            if (name in fields or descriptor[11] not in types or descriptor[17]
                    or not width or (expected_width is not None and expected_width != width)):
                raise ValueError(f"{year}: unexpected DBF field definition for {name!r}")
            fields[name] = slice(offset, offset + width)
        offset += width
    if fields.keys() != required.keys() or offset != row_length or stream.read(1) != b"\r":
        raise ValueError(f"{year}: missing DBF column or invalid row layout")
    ordered = (fields[city_column], fields[b"L02_001"], fields[b"L02_002"], fields[b"L02_005"], fields[b"L02_006"])
    return ordered, row_count, row_length


def summarize_dbf(stream, byte_count, year, expected_rows):
    fields, row_count, row_length = dbf_columns(stream, byte_count, year, expected_rows)
    prices = defaultdict(lambda: defaultdict(list))
    seen = set()
    forest = 0
    year_text = str(year).encode("ascii")
    for row_number in range(1, row_count + 1):
        record = stream.read(row_length)
        if len(record) != row_length or record[:1] != b" ":
            raise ValueError(f"{year}: deleted or malformed DBF record {row_number}")
        code, use, serial, surveyed, price = (record[field].strip() for field in fields)
        key = code, use, serial
        if (not all(value.isdigit() for value in (code, use, serial, price))
                or len(code) != 5 or len(use) != 3 or len(serial) != 3 or serial == b"000"
                or surveyed != year_text or int(price) <= 0 or key in seen):
            raise ValueError(f"{year}: invalid or duplicate DBF survey point in record {row_number}")
        seen.add(key)
        code = code.decode("ascii")
        use = use.decode("ascii")
        if code[:2] + "000" not in PREFECTURES:
            raise ValueError(f"{year}: unexpected prefecture in DBF record {row_number}")
        if use == "020" and code.endswith("900"):
            forest += 1
        elif use in USE_LABELS and not code.endswith(("000", "900")):
            prices[code][use].append(int(price))
        else:
            raise ValueError(f"{year}: unexpected L02 region or use in DBF record {row_number}")
    if stream.read() not in (b"", b"\x1a"):
        raise ValueError(f"{year}: unexpected DBF end marker")
    rows = {code: {use: {"pointCount": len(values), "medianYenPerM2": median_value(values)}
                   for use, values in uses.items()} for code, uses in prices.items()}
    return rows, {"sourcePointCount": row_count, "forestPointCount": forest, "pointCount": row_count - forest,
                  "publishedAreaCount": len(rows)}


def build_release(raw_dir=RAW):
    source = json.loads((raw_dir / "history-manifest.json").read_bytes())
    entries = source["sources"]
    years = [entry["year"] for entry in entries]
    if (source["dataset"] != DATASET or source["schemaVersion"] != 1 or not years
            or any(type(year) is not int or not 2017 <= year < 2100 for year in years)
            or years != list(range(years[0], years[-1] + 1))):
        raise ValueError("Expected sequential approved L02 history editions")
    grouped = {code: {"areaCode": code, "rows": {}} for code in sorted(PREFECTURES)}
    source_metadata = []
    for entry in entries:
        rows, counts = read_edition(raw_dir, entry)
        year = entry["year"]
        for code, uses in rows.items():
            grouped[code[:2] + "000"]["rows"].setdefault(code, {})[str(year)] = uses
        metadata = {key: entry[key] for key in (
            "year", "asOf", "source", "archiveSource", "archiveSha256", "archiveBytes", "terms", "license",
            "licenseLabel", "credit")}
        if "correctionNotice" in entry:
            metadata["correctionNotice"] = entry["correctionNotice"]
        source_metadata.append({**metadata, "counts": counts})
    index = {
        "dataset": DATASET, "schemaVersion": 1, "fromYear": years[0], "throughYear": years[-1],
        "unit": "円/㎡", "useLabels": USE_LABELS, "sources": source_metadata,
        "methods": {
            "price": "各年7月1日現在の全国L02原本の正の調査価格を市区町村・用途ごとに集計し、地点数と中央値を掲載します。",
            "geography": "各年の資料に記載された市区町村コードを保持します。区域や調査地点の変更により、同じコードでも各年の範囲は異なることがあります。",
            "forest": "林地は円/10aのため、公開する価格集計から除き、原本と原本件数の確認に含めます。",
        },
    }
    return package_area_release(index, grouped)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--output", type=Path, default=PUBLISHED)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    try:
        index, payloads = build_release(args.raw)
        (verify_flat if args.verify else write_flat)(args.output, index, payloads)
    except (BadZipFile, KeyError, OSError, TypeError, ValueError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
    print(f"{index['fromYear']}–{index['throughYear']}: {len(payloads)} prefecture history files")


if __name__ == "__main__":
    main()
