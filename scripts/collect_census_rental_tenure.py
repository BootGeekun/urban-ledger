#!/usr/bin/env python3
"""Collect all 47 official 2025 Census small-area rental-tenure CSVs."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime
from fcntl import LOCK_EX, flock
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

from check_census_small_areas_catalog import JST
from check_housing_starts_update import FILE_LIST, Listing, normalized, read_page, row_reference
from publish_census_rental_tenure import (
    AS_OF, DATASET, ESTAT, MAX_SOURCE_BYTES, RAW, TABLE, TERMS, TITLE, read_areas, read_manifest, read_source,
)
from publish_census_small_areas import RAW as SMALL_AREAS_RAW, read_manifest as read_small_areas_manifest
from source_update_errors import ManualReview


SOURCE_YEAR = "2025年10月"
FIRST_PUBLISHED = date(2026, 12, 1)
QUERY = {
    "toukei": "00200521", "tstat": "000001230925",
    "tclass1": "000001230928", "tclass2": "000001244578", "tclass3": "000001250617",
}
SOURCE_CATALOG = f"{FILE_LIST}?{urlencode(QUERY)}"
LISTING_QUERY = dict(QUERY, page=1, layout="dataset", metadata=1, data=0, query=f'"{TITLE}"')
LISTING_URL = f"{FILE_LIST}?{urlencode(LISTING_QUERY)}"
CLASSIFICATION = normalized(
    "令和７年国勢調査/参考表：不詳補完値　※原数値の不詳を補完した結果/"
    "令和７年国勢調査に関する不詳補完値/小地域集計（主な内容：基本単位区別、町丁・字別人口など）"
)
MANIFEST_METADATA = {
    "dataset": DATASET,
    "survey": "令和7年国勢調査 小地域集計（不詳補完値）",
    "table_number": TABLE,
    "table_title": TITLE,
    "reference_date": AS_OF,
    "encoding": "cp932",
    "source": "https://www.stat.go.jp/data/kokusei/2025/kekka.html",
    "source_catalog": SOURCE_CATALOG,
    "terms": TERMS,
    "credit": "総務省統計局「令和7年国勢調査 小地域集計（不詳補完値）第7-1表」（e-Stat）をもとに街模様が加工",
}


def parse_catalog(html, prefectures, today):
    listing = Listing(html, file_type="CSV")
    expected = len(prefectures)
    if listing.totals != [str(expected)] or len(listing.articles) != expected or set(listing.pages) - {"1/1ページ"}:
        raise ValueError(f"Expected one complete e-Stat Table {TABLE} listing with {expected} prefectures")
    entries = {}
    for row in listing.articles:
        fields = row["fields"]
        area = re.fullmatch(rf"{re.escape(CLASSIFICATION)}/([0-9]{{2}}):(.+)", fields[1]) if len(fields) == 5 else None
        if not area or area[1] not in prefectures or area[2] != normalized(prefectures[area[1]]) or area[1] in entries:
            raise ValueError(f"Unexpected or duplicate catalogue prefecture: {fields}")
        code = area[1]
        if (fields[0] != "国勢調査" or fields[2] != f"調査年月{SOURCE_YEAR}" or fields[4] != "CSV"
                or row["labels"] != ["人口等基本集計に関する集計", TABLE, normalized(TITLE)]):
            raise ValueError(f"{code}: unexpected catalogue table or survey date")
        released = re.fullmatch(r"公開\(更新\)日(\d{4}-\d{2}-\d{2})", fields[3])
        if not released or not FIRST_PUBLISHED <= date.fromisoformat(released[1]) <= today:
            raise ValueError(f"{code}: invalid catalogue release or update date")
        reference = row_reference(row, QUERY, file_type="CSV")
        detail_query = parse_qs(urlsplit(row["details"][0]["href"]).query)
        if detail_query.get("tclass3") != [QUERY["tclass3"]]:
            raise ValueError(f"{code}: catalogue detail does not identify the small-area classification")
        identifier = reference["statisticalTableId"]
        entries[code] = {
            "prefecture_code": code,
            "prefecture_name": prefectures[code],
            "statistical_table_id": identifier,
            "catalog_release_or_updated_date": released[1],
            "catalog_file_id": reference["fileId"],
            "catalog_release_count": reference["releaseCount"],
            "catalog_url": f"{ESTAT}files?stat_infid={identifier}",
            "source_url": f"{ESTAT}file-download?statInfId={identifier}&fileKind=1",
        }
    for field in ("statistical_table_id", "catalog_file_id"):
        if len({entry[field] for entry in entries.values()}) != expected:
            raise ValueError(f"Duplicate catalogue {field}")
    return [entries[code] for code in sorted(entries)]


def fetch_csv(entry):
    code = entry["prefecture_code"]
    url = entry["source_url"]
    request = Request(url, headers={"Accept-Encoding": "identity", "Cache-Control": "no-cache"})
    with urlopen(request, timeout=30) as response:
        if (response.status != 200 or response.geturl() != url or response.headers.get_content_type() != "text/csv"
                or response.headers.get("Content-Encoding", "identity") != "identity"
                or response.headers.get_filename() != f"wh07_01_{code}.csv"):
            raise ValueError(f"{code}: unexpected e-Stat download response")
        raw = response.read(MAX_SOURCE_BYTES + 1)
        length = response.headers.get("Content-Length")
    if not 0 < len(raw) <= MAX_SOURCE_BYTES or (length is not None and length != str(len(raw))):
        raise ValueError(f"{code}: invalid e-Stat CSV size")
    return raw


def stage_csv(entry, prior, output, stage, today, fetch, *, check_all_bytes=False):
    code = entry["prefecture_code"]
    filename = f"2025-{code}.csv"
    if prior:
        read_source(output, prior)
        if (entry["catalog_release_or_updated_date"] < prior["catalog_release_or_updated_date"]
                or (entry["statistical_table_id"] == prior["statistical_table_id"]
                    and entry["catalog_release_count"] < prior["catalog_release_count"])):
            raise ValueError(f"{code}: catalogue revision reverted")
        if not check_all_bytes and all(prior[key] == value for key, value in entry.items()):
            return prior

    data = fetch(entry)
    read_areas(data, entry)
    digest = sha256(data).hexdigest()
    if prior and digest == prior["sha256"]:
        return dict(entry, **{key: prior[key] for key in ("file", "retrieved_date", "size_bytes", "sha256")})

    target_file = filename if not prior else f"revisions/{code}/{digest}/{filename}"
    target = stage / target_file
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return dict(entry, file=target_file, retrieved_date=today.isoformat(), size_bytes=len(data), sha256=digest)


def collect(output, prefectures, today, *, observe=read_page, fetch=fetch_csv, check_all_bytes=False):
    listing = parse_catalog(observe(1, url=LISTING_URL), prefectures, today)
    existing = output / "manifest.json"
    prior = {}
    if output.exists():
        old = read_manifest(output)
        if any(old[key] != value for key, value in MANIFEST_METADATA.items()):
            raise ValueError("Unexpected retained rental-tenure source manifest")
        prior = {entry["prefecture_code"]: entry for entry in old["archives"]}
        if len(old["archives"]) != len(prefectures) or prior.keys() != prefectures.keys():
            raise ValueError("Expected one retained archive per prefecture")

    with TemporaryDirectory(dir=output.parent) as temporary:
        stage = Path(temporary) / "source"
        stage.mkdir()
        with ThreadPoolExecutor(max_workers=4) as executor:
            tasks = [executor.submit(stage_csv, entry, prior.get(entry["prefecture_code"]), output, stage, today, fetch,
                                     check_all_bytes=check_all_bytes) for entry in listing]
            archives = [task.result() for task in tasks]
        if parse_catalog(observe(1, url=LISTING_URL), prefectures, today) != listing:
            raise ValueError("The e-Stat catalogue changed during collection")
        manifest = dict(MANIFEST_METADATA, archives=archives)
        manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode()
        pending = stage / "manifest.json"
        pending.write_bytes(manifest_bytes)
        if not prior:
            stage.rename(output)
        elif existing.read_bytes() != manifest_bytes:
            # Install immutable source files first so the previous manifest stays readable.
            for entry in archives:
                relative = entry["file"]
                staged = stage / relative
                if not staged.exists():
                    continue
                target = output / relative
                if target.exists():
                    read_source(output, entry)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                staged.rename(target)
            pending.replace(existing)
    return archives


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=RAW, help=f"Archive directory (default: {RAW})")
    parser.add_argument("--check-all-bytes", action="store_true",
                        help="Redownload and compare every CSV, including unchanged catalogue entries")
    args = parser.parse_args()
    output = args.output.resolve()
    try:
        prefectures = {row["prefecture_code"]: row["prefecture_name"] for row in read_small_areas_manifest(SMALL_AREAS_RAW)["archives"]}
        output.parent.mkdir(parents=True, exist_ok=True)
        lock = os.open(output.parent, os.O_RDONLY)
        try:
            flock(lock, LOCK_EX)
            archives = collect(output, prefectures, datetime.now(JST).date(), check_all_bytes=args.check_all_bytes)
        finally:
            os.close(lock)
    except (OSError, KeyError, ValueError, csv.Error, ManualReview) as error:
        parser.exit(1, f"{error}\n")
    print(f"Verified {len(archives)} official CSVs ({sum(entry['size_bytes'] for entry in archives):,} bytes) in {output}")


if __name__ == "__main__":
    main()
