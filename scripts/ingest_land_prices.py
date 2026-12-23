#!/usr/bin/env python3
"""Verify nationwide MLIT L01 ZIPs and regenerate point and municipal CSVs."""

import argparse
import csv
import hashlib
import json
import re
import shutil
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from statistics import median
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile

from source_update_errors import LocalUpdateError


USE_LABELS = {
    "000": "住宅地",
    "003": "宅地見込地",
    "005": "商業地",
    "007": "準工業地",
    "009": "工業地",
    "010": "市街化調整区域内の現況宅地",
    "013": "林地",
}
POINT_COLUMNS = (
    "year", "municipality_code", "use_code", "use_label", "point_number",
    "price_yen_per_m2", "selection_status_code", "selected_previous_year",
    "previous_municipality_code", "previous_use_code", "previous_point_number",
    "previous_price_yen_per_m2", "official_yoy_pct", "yoy_pct",
)
ANNUAL_COLUMNS = (
    "year", "municipality_code", "use_code", "use_label",
    "point_count", "matched_point_count", "median_yoy_pct",
)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_archive(path, entry):
    if path.stat().st_size != entry["size_bytes"] or sha256(path) != entry["sha256"]:
        raise LocalUpdateError(f"{path} differs from the pinned official ZIP in manifest.json")


def archive_path(raw_dir, entry, offline):
    path = raw_dir / entry["file"]
    if path.exists():
        verify_archive(path, entry)
        return path
    if offline:
        raise FileNotFoundError(f"Missing offline input {path}. Run scripts/land_restore.py --series L01 --install")
    # Verify a download before moving it into the archived inputs.
    with NamedTemporaryFile(dir=raw_dir, prefix=f".{path.name}.") as temp:
        with urlopen(entry["source_url"], timeout=120) as source:
            shutil.copyfileobj(source, temp)
        temp.flush()
        verify_archive(Path(temp.name), entry)
        # Hard-link into place without overwriting a file from a concurrent run.
        try:
            path.hardlink_to(temp.name)
        except FileExistsError:
            verify_archive(path, entry)
    return path


def point_features(zip_path, member):
    """Read the official GeoJSON layout, which has one complete feature per line."""
    with ZipFile(zip_path) as archive, archive.open(member) as stream:
        for line in stream:
            if line.strip() == b'"features": [':
                break
        else:
            raise ValueError(f"Missing features array in {member}")
        for line in stream:
            line = line.strip()
            if line == b"]":
                if stream.read().strip() != b"}":
                    raise ValueError(f"Unexpected content after features array in {member}")
                return
            feature = json.loads(line.removesuffix(b","), parse_float=Decimal)
            if feature["type"] != "Feature" or feature["geometry"]["type"] != "Point":
                raise ValueError(f"Expected a point feature in {member}")
            yield feature
    raise ValueError(f"Missing end of features array in {member}")


def features(zip_path, member):
    for feature in point_features(zip_path, member):
        yield feature["properties"]


def normalize_point(properties, year, legacy):
    def col(number):
        return properties[f"L01_{number:03d}"]

    if legacy:
        municipality, use, number = col(22), col(1), col(2)
        previous_municipality, previous_use, previous_number = None, col(3), col(4)
        source_year, price, official_rate, status, flags = col(5), col(6), col(7), col(8), col(60)
        price_history_offset = 1922
    else:
        municipality, use, number = col(1), col(2), col(3)
        previous_municipality, previous_use, previous_number = col(4), col(5), col(6)
        source_year, price, official_rate, status, flags = col(7), col(8), col(9), col(10), col(61)
        price_history_offset = 1921

    site = (municipality, use, number)
    point_context = f"{year} {'-'.join(site)}"
    historical_price = col(year - price_history_offset)
    previous_price = col(year - price_history_offset - 1)
    if int(source_year) != year or not re.fullmatch(r"\d{5}-\d{3}-\d{3}", "-".join(site)):
        raise ValueError(f"{point_context}: invalid year or standard site number")
    if not isinstance(price, int) or price <= 0 or price != historical_price:
        raise ValueError(f"{point_context}: invalid current price")
    if not re.fullmatch(rf"[01]{{{year - 1982}}}", flags) or flags[-1] != "1":
        raise ValueError(f"{point_context}: invalid selection flags")
    if status not in (1, 2, 4, 5) or (flags[-2] == "1") != (status in (1, 2)):
        raise ValueError(f"{point_context}: inconsistent previous-year selection")
    if (previous_price > 0) != (status in (1, 2)):
        raise ValueError(f"{point_context}: inconsistent previous-year price")

    rate = None
    if status in (1, 2):
        rate = (Decimal(price - previous_price) * 100 / previous_price).quantize(
            Decimal("0.1"), rounding=ROUND_HALF_UP,
        )
        if rate != official_rate:
            raise ValueError(f"{point_context}: calculated {rate} disagrees with official {official_rate}")
        # Normalize a rounded negative zero for CSV consumers.
        if not rate:
            rate = Decimal("0.0")
    else:
        if official_rate not in (None, 0):
            raise ValueError(f"{point_context}: official rate exists without comparable prices")
        previous_municipality, previous_use, previous_number = None, None, None

    return {
        "year": year,
        "municipality_code": municipality,
        "use_code": use,
        "use_label": USE_LABELS[use],
        "point_number": number,
        "price_yen_per_m2": price,
        "selection_status_code": status,
        "selected_previous_year": int(flags[-2]),
        "previous_municipality_code": previous_municipality,
        "previous_use_code": previous_use,
        "previous_point_number": previous_number,
        "previous_price_yen_per_m2": previous_price or None,
        "official_yoy_pct": official_rate if rate is not None else None,
        "yoy_pct": rate,
    }


def write_year(points_writer, annual_writer, entry, archive, previous_prices):
    year = entry["year"]
    legacy = entry["product_specification_version"] == "3.1"
    points_by_site = {}
    rates_by_group = defaultdict(list)
    verified_rates = 0
    checked_against_previous_zip = 0

    for properties in features(archive, entry["geojson_member"]):
        point = normalize_point(properties, year, legacy)
        group = (point["municipality_code"], point["use_code"])
        site = (*group, point["point_number"])
        if site in points_by_site:
            raise ValueError(f"{year}: duplicate standard site {site}")
        points_by_site[site] = point["price_yen_per_m2"]
        rate = point["yoy_pct"]
        rates_by_group[group].append(rate)

        if rate is not None:
            verified_rates += 1
            if previous_prices is not None:
                # Version 3.1 provides the previous use and serial number only.
                previous_site = (
                    point["municipality_code"] if legacy else point["previous_municipality_code"],
                    point["previous_use_code"],
                    point["previous_point_number"],
                )
                if previous_prices.get(previous_site) != point["previous_price_yen_per_m2"]:
                    raise ValueError(f"{year} {site}: previous ZIP price disagrees for {previous_site}")
                checked_against_previous_zip += 1

        points_writer.writerow(point)

    if len(points_by_site) != entry["point_count"]:
        raise ValueError(f"{year}: expected {entry['point_count']} points, found {len(points_by_site)}")

    for (municipality, use), rates in sorted(rates_by_group.items()):
        matched = [rate for rate in rates if rate is not None]
        annual_writer.writerow((
            year, municipality, use, USE_LABELS[use], len(rates), len(matched),
            median(matched) if matched else None,
        ))

    return points_by_site, {
        "year": year,
        "input_zip": entry["file"],
        "input_zip_sha256": entry["sha256"],
        "point_count": len(points_by_site),
        "municipality_use_group_count": len(rates_by_group),
        "points_checked_against_official_yoy": verified_rates,
        "points_checked_against_previous_zip": checked_against_previous_zip,
    }


def build(raw_dir, derived_dir, offline):
    manifest = json.loads((raw_dir / "manifest.json").read_text(encoding="utf-8"))
    entries = sorted(manifest["archives"], key=lambda entry: entry["year"])
    paths = [archive_path(raw_dir, entry, offline) for entry in entries]
    derived_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=derived_dir) as stage:
        stage = Path(stage)
        points_csv = stage / "points.csv"
        annual_csv = stage / "municipality-annual.csv"
        verifications = []
        previous_prices = None
        previous_year = None
        with points_csv.open("w", encoding="utf-8", newline="") as points, annual_csv.open(
            "w", encoding="utf-8", newline="",
        ) as annual:
            points_writer = csv.DictWriter(points, POINT_COLUMNS, lineterminator="\n")
            annual_writer = csv.writer(annual, lineterminator="\n")
            points_writer.writeheader()
            annual_writer.writerow(ANNUAL_COLUMNS)
            for entry, path in zip(entries, paths):
                if previous_year != entry["year"] - 1:
                    previous_prices = None
                previous_prices, verification = write_year(
                    points_writer, annual_writer, entry, path, previous_prices,
                )
                verifications.append(verification)
                previous_year = entry["year"]
        output_manifest = {
            "attribution": (
                f"「{manifest['dataset']}」（{manifest['publisher']}）"
                f"（{manifest['catalog_url']}）をもとに街模様が作成"
            ),
            "license_url": manifest["license"]["url"],
            "source_manifest_sha256": sha256(raw_dir / "manifest.json"),
            "methods": {
                "point_count": "各年1月1日の公示価格が掲載された当年の標準地の件数。",
                "point_number": "標準地の連番。年・市区町村コード・用途コード・連番で一意。",
                "matched_point_count": (
                    "選定状況コード1（継続）または2（標準地番号変更）で、前年にも価格がある標準地の件数。"
                    "コード4（新設・選定替え）・5（隔年調査）は変動率の集計対象外。"
                ),
                "yoy_pct": (
                    "当年ZIPに収録された同一標準地の前年価格を使い、"
                    "（当年価格－前年価格）×100÷前年価格を小数第2位で四捨五入し、公式値と照合。"
                ),
                "median_yoy_pct": "照合済みの地点別変動率の中央値。該当地点がなければ空欄。",
                "previous_municipality_code": (
                    "製品仕様書3.1版（2022・2023年）は前年の行政区域コードを持たないため空欄。"
                    "2023年版の照合では当年の市区町村コードと公式の前年用途コード・連番を使用。"
                    "2024年以降は公式の前年度標準地番号を使用。"
                ),
                "use_label": "用途コード013（旧版の「市街化調整区域内の現況林地」）を「林地」と表記。",
            },
            "yearly_verification": verifications,
            "outputs": {
                points_csv.name: {"sha256": sha256(points_csv)},
                annual_csv.name: {"sha256": sha256(annual_csv)},
            },
        }
        output_manifest_path = stage / "manifest.json"
        output_manifest_path.write_text(
            json.dumps(output_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        for path in (points_csv, annual_csv, output_manifest_path):
            path.replace(derived_dir / path.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parents[1] / "data")
    parser.add_argument("--output", type=Path, help="Write the rebuilt files here (default: DATA_DIR/derived/land-prices)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--offline", dest="offline", action="store_true", default=True,
                      help="Use only restored ZIPs, with no network (default)")
    mode.add_argument("--fetch-official", dest="offline", action="store_false",
                      help="Fetch missing ZIPs directly from MLIT and check each pinned hash")
    args = parser.parse_args()
    output = args.output if args.output is not None else args.data_dir / "derived/land-prices"
    build(args.data_dir / "raw/land-prices", output, args.offline)


if __name__ == "__main__":
    main()
