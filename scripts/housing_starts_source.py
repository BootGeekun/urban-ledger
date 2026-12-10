#!/usr/bin/env python3
"""Retain existing e-Stat table 18 workbooks as individually compressed originals."""

import argparse
import json
import lzma
import re
from datetime import date
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from publish_retail_rent import json_bytes

DATA = Path(__file__).resolve().parents[1] / "data"
RAW = DATA / "raw" / "housing-starts" / "estat-table18"
FIRST_YEAR = 2012
MAX_WORKBOOK_BYTES = 8 * 1024 * 1024
SURVEY = "建築着工統計調査 住宅着工統計"
TABLE = "第18表　着工新設住宅：利用関係別、構造別、建て方別（戸数、床面積の合計）"
FILE_LIST = "https://www.e-stat.go.jp/stat-search/files?page=1&toukei=00600120&tstat=000001016966&cycle=7&layout=datalist&tclass1val=0"
DOWNLOAD = "https://www.e-stat.go.jp/stat-search/file-download"
TERMS = "https://www.e-stat.go.jp/terms-of-use"


def validate_years(entries):
    years = [entry["year"] for entry in entries]
    if not years or type(years[-1]) is not int or years != list(range(FIRST_YEAR, years[-1] + 1)):
        raise ValueError(f"Expected one retained calendar-year workbook per year beginning in {FIRST_YEAR}")
    return years


def table_id(entry):
    year = entry["year"]
    sources = urlsplit(entry["sourceUrl"])
    query = parse_qs(sources.query)
    stat_id, = query.get("stat_infid", [""])
    if (sources.scheme != "https" or sources.netloc != "www.e-stat.go.jp" or sources.path != "/stat-search/files"
            or not re.fullmatch(r"[0-9]{12}", stat_id) or query.get("year") != [f"{year}0"]
            or query.get("cycle") != ["7"] or query.get("toukei") != ["00600120"]
            or query.get("tstat") != ["000001016966"] or sources.fragment
            or entry["downloadUrl"] != f"{DOWNLOAD}?statInfId={stat_id}&fileKind=0"
            or not re.fullmatch(r"[a-zA-Z0-9_-]+\.xls", entry["originalFilename"])
            or date.fromisoformat(entry["publishedOrUpdated"]).year <= year
            or type(entry["bytes"]) is not int or not 0 < entry["bytes"] <= MAX_WORKBOOK_BYTES
            or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
        raise ValueError(f"{year}: unexpected e-Stat annual table 18 metadata")
    return stat_id


def original_bytes(content, entry, path):
    if len(content) != entry["bytes"] or sha256(content).hexdigest() != entry["sha256"]:
        raise ValueError(f"{path}: original XLS size or SHA-256 differs from the manifest")
    return content


def read_workbook(raw, entry):
    year = entry["year"]
    if entry["file"] != f"{year}.xls.xz" or entry["statisticalTableId"] != table_id(entry):
        raise ValueError(f"{year}: unexpected archive path or e-Stat table ID")
    path = raw / entry["file"]
    if not path.is_file():
        raise ValueError(f"Missing source workbook {path}. Restore the original from {entry['downloadUrl']}")
    if path.stat().st_size != entry["storedBytes"] or not 0 < entry["storedBytes"] <= MAX_WORKBOOK_BYTES:
        raise ValueError(f"{path}: compressed size differs from the manifest")
    packed = path.read_bytes()
    if sha256(packed).hexdigest() != entry["storedSha256"]:
        raise ValueError(f"{path}: compressed SHA-256 differs from the manifest")
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=32 * 1024 * 1024)
    data = decoder.decompress(packed, max_length=entry["bytes"] + 1)
    if not decoder.eof or decoder.unused_data:
        raise ValueError(f"{path}: expected a single complete XZ stream")
    return original_bytes(data, entry, path)


def retain_workbooks(original, target):
    if original.resolve() == target.resolve():
        raise ValueError("Keep the original XLS inputs and XZ archive in separate directories")
    source = json.loads((original / "manifest.json").read_bytes())
    output = target / "manifest.json"
    if output.exists():
        retained = json.loads(output.read_bytes())["files"]
        validate_years(retained)
    else:
        retained = []
    entries = {entry["year"]: entry for entry in retained}
    incoming = source["files"]
    incoming_years = {entry["year"] for entry in incoming}
    if not incoming or len(incoming_years) != len(incoming) or any(type(year) is not int for year in incoming_years):
        raise ValueError("Expected unique calendar years in the incoming XLS manifest")
    validate_years([{"year": year} for year in sorted(entries.keys() | incoming_years)])
    packed_files = {}
    for entry in incoming:
        year = entry["year"]
        stat_id = table_id(entry)
        if entry["file"] != f"{year}.xls":
            raise ValueError(f"{year}: expected a calendar-year XLS workbook")
        path = original / entry["file"]
        if path.stat().st_size != entry["bytes"]:
            raise ValueError(f"{path}: original XLS size differs from the manifest")
        data = original_bytes(path.read_bytes(), entry, path)
        packed = lzma.compress(data, format=lzma.FORMAT_XZ, preset=6, check=lzma.CHECK_CRC64)
        archived = target / f"{year}.xls.xz"
        packed_files[archived] = packed
        entries[year] = {
            **entry, "file": archived.name, "statisticalTableId": stat_id,
            "storedBytes": len(packed), "storedSha256": sha256(packed).hexdigest(),
        }
    files = [entries[year] for year in sorted(entries)]
    manifest = {
        "dataset": "housing-starts", "publisher": "国土交通省", "survey": SURVEY, "table": TABLE,
        "source": FILE_LIST, "terms": TERMS, "calendar": "暦年（1〜12月）", "files": files,
    }
    target.mkdir(parents=True, exist_ok=True)
    for path, data in {**packed_files, output: json_bytes(manifest)}.items():
        if not path.exists() or path.read_bytes() != data:
            path.write_bytes(data)
    return sum(entry["bytes"] for entry in files), sum(entry["storedBytes"] for entry in files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path, help="Local directory containing annual XLS files and the source manifest")
    parser.add_argument("--output", type=Path, default=RAW)
    args = parser.parse_args()
    try:
        original, stored = retain_workbooks(args.original, args.output)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    print(f"Retained {original:,} original XLS bytes in {stored:,} XZ bytes")


if __name__ == "__main__":
    main()
