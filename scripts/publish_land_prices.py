#!/usr/bin/env python3
"""Build nationwide annual land-price summaries from archived MLIT L01 ZIPs."""

import argparse
import json
import re
import struct
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from statistics import median
from zipfile import ZipFile

from historical_land_links import historical_coordinates, historical_fields, historical_point
from ingest_land_prices import USE_LABELS, verify_archive
from publish_retail_rent import json_bytes, write_flat


DATA = Path(__file__).resolve().parents[1] / "data"
FIRST_YEAR = 2007
# Municipality, land use, site number, survey year and official price.
DBF_FIELDS = {
    2007: (17, 1, 2, 5, 6),
    2018: (21, 1, 2, 5, 6),
    2022: (22, 1, 2, 5, 6),
    2024: (1, 2, 3, 7, 8),
}
DBF_NAME_FIELDS = {2007: 18, 2018: 22, 2022: 23, 2024: 24}
PREFECTURES = {f"{code:02d}" for code in range(1, 48)}


def archived_years(raw_dir, manifests, through):
    archives = {}
    for directory, manifest in manifests:
        for entry in manifest["archives"]:
            year = entry["year"]
            if not FIRST_YEAR <= year <= through:
                continue
            if year in archives:
                raise ValueError(f"Multiple archived inputs for {year}")
            if entry["file"] != f"L01-{year % 100:02d}_GML.zip":
                raise ValueError(f"{year}: expected a nationwide L01 archive")
            archives[year] = (raw_dir / directory / entry["file"], entry)
    years = range(FIRST_YEAR, through + 1)
    missing = sorted(set(years) - archives.keys())
    if missing:
        raise ValueError(f"Missing nationwide archives for {', '.join(map(str, missing))}")
    return [archives[year] for year in years]


def dbf_points(path, entry, *, area_names=None, historical_points=None):
    verify_archive(path, entry)
    year = entry["year"]
    edition = max(start for start in DBF_FIELDS if start <= year)
    fields = DBF_FIELDS[edition]
    with ZipFile(path) as archive:
        member = entry.get("dbf_member")
        if member is None:
            members = [name for name in archive.namelist() if name.endswith(".dbf")]
            if len(members) != 1:
                raise ValueError(f"{path}: expected a single DBF member")
            member = members[0]
        with archive.open(member) as records:
            header = records.read(32)
            if len(header) != 32:
                raise ValueError(f"{path}: incomplete DBF header")
            count, header_size, record_size = struct.unpack_from("<IHH", header, 4)
            if count != entry["point_count"]:
                raise ValueError(f"{year}: DBF has {count} records, expected {entry['point_count']}")
            if header_size < 33 or (header_size - 33) % 32:
                raise ValueError(f"{path}: invalid DBF header size")
            offsets = {}
            offset = 1
            for _ in range((header_size - 33) // 32):
                descriptor = records.read(32)
                if len(descriptor) != 32:
                    raise ValueError(f"{path}: incomplete DBF field descriptor")
                name = descriptor[:11].rstrip(b"\0").decode("ascii")
                width = descriptor[16]
                if name in offsets or not width:
                    raise ValueError(f"{path}: invalid DBF field {name}")
                offsets[name] = slice(offset, offset + width)
                offset += width
            if records.read(1) != b"\r" or offset != record_size:
                raise ValueError(f"{path}: invalid DBF record layout")
            columns = tuple(offsets[f"L01_{field:03d}"] for field in fields)
            name_column = offsets[f"L01_{DBF_NAME_FIELDS[edition]:03d}"] if area_names is not None else None
            if historical_points is not None:
                history_columns = historical_fields(offsets, year)
                coordinates = historical_coordinates(archive, count)
            for row_number in range(1, count + 1):
                row = records.read(record_size)
                if len(row) != record_size or row[:1] != b" ":
                    raise ValueError(f"{path}: invalid DBF record {row_number}")
                area, use, number, source_year, price = (
                    row[column].strip().decode("cp932") for column in columns
                )
                if (not re.fullmatch(r"[0-9]{5}", area) or area[:2] not in PREFECTURES
                        or use not in USE_LABELS or not re.fullmatch(r"[0-9]{3}", number)
                        or source_year not in (str(year), f"西暦 {year}")
                        or not re.fullmatch(r"[0-9]+", price)):
                    raise ValueError(f"{path}: unexpected area, land use, site, year or price at record {row_number}")
                if name_column is not None:
                    name = row[name_column].decode("cp932").strip()
                    if not name or area_names.setdefault(area, name) != name:
                        raise ValueError(f"{year}: empty or inconsistent source area label for {area}")
                site, price = (area, use, number), int(price)
                if historical_points is not None:
                    historical_points[site] = historical_point(site, row, history_columns, next(coordinates), price)
                yield site, price
            if records.read() not in (b"", b"\x1a"):
                raise ValueError(f"{path}: unexpected data after the declared DBF records")


def dbf_prices(path, entry, *, area_names=None, historical_points=None):
    year = entry["year"]
    points = {}
    for site, price in dbf_points(path, entry, area_names=area_names, historical_points=historical_points):
        if site in points:
            raise ValueError(f"{year}: duplicate standard site {site}")
        points[site] = price
    if {area[:2] for (area, _, _), price in points.items() if price} != PREFECTURES:
        raise ValueError(f"{year}: expected published prices in all 47 prefectures")
    return points


def archive_verification(entry, points, groups):
    zero_prices = sum(price == 0 for price in points.values())
    return {
        "year": entry["year"], "source": entry["source_url"], "archive": entry["file"],
        "archiveSha256": entry["sha256"], "archiveBytes": entry["size_bytes"],
        "sourceRows": len(points), "zeroPriceRows": zero_prices,
        "pointCount": len(points) - zero_prices,
        "areaCount": len({area for area, _ in groups}),
        "areaUseCount": len(groups),
    }


def summarize_year(path, entry, annual):
    points = dbf_prices(path, entry)
    prices = defaultdict(list)
    for site, price in points.items():
        if price:
            prices[site[:2]].append(price)
    for (area, use), values in sorted(prices.items()):
        value = median(values)
        annual[area].append({
            "year": entry["year"], "useCode": use, "pointCount": len(values),
            "medianYenPerM2": int(value) if value == int(value) else value,
        })
    return archive_verification(entry, points, prices)


def archived_sources(raw_dir, through):
    if not FIRST_YEAR <= through <= 9999:
        raise ValueError(f"Expected a four-digit year from {FIRST_YEAR} onward")
    manifests = [
        (directory, json.loads((raw_dir / directory / "manifest.json").read_text(encoding="utf-8")))
        for directory in ("historical", "")
    ]
    historical, recent = (manifest for _, manifest in manifests)
    return archived_years(raw_dir, manifests, through), historical, recent


def release_index(historical, recent, through):
    index = {
        "source": recent["catalog_url"],
        "credit": f"国土交通省「{recent['dataset']}」をもとに街模様が集計",
        "licenses": [
            {"from": "2007", "through": str(min(2018, through)), **{
                key: historical["licenses"][0][key] for key in ("terms", "url")
            }},
        ],
        "from": str(FIRST_YEAR),
        "through": str(through),
        "unit": "円/㎡",
        "useLabels": USE_LABELS,
    }
    if through >= 2019:
        index["licenses"].append({
            "from": "2019", "through": str(through),
            "terms": recent["license"]["name"], "url": recent["license"]["url"],
        })
    return index


def package_release(index, annual):
    return package_area_release(index, {code: {"areaCode": code, "annual": rows} for code, rows in annual.items()})


def package_area_release(index, areas):
    payloads = {code: json_bytes(area) for code, area in areas.items()}
    index = {**index, "sha256": {code: sha256(data).hexdigest() for code, data in payloads.items()}}
    version = sha256(json_bytes(index)).hexdigest()
    manifest = {**index, "version": version,
                "areas": {code: f"versions/{version}/{code}.json" for code in payloads}}
    return manifest, payloads


def build_release(raw_dir, through):
    archives, historical, recent = archived_sources(raw_dir, through)
    annual = defaultdict(list)
    verification = [summarize_year(path, entry, annual) for path, entry in archives]
    index = {
        **release_index(historical, recent, through),
        "dataset": "land-prices",
        "methods": {
            "price": "各年1月1日現在の標準地の公示価格。市区町村・用途ごとに、正の価格が掲載された地点の件数と中央値を集計。",
            "coverage": "当年の公示価格欄を使用。価格0の地点と価格掲載地点がない区分は集計に含めない。過年度の価格欄による補完は行わない。",
            "geography": "各年の原本の5桁の市区町村・区コードを採用。合併・分区前のコードの履歴を保持し、現在の行政区域への組み替えは行わない。",
            "comparability": "標準地の選定、行政区域、用途区分は年によって異なる。価格の中央値は各年の掲載地点の分布を示す。",
        },
        "yearlyVerification": verification,
    }
    return package_release(index, annual)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--through", type=int, required=True, help="Last year to include")
    parser.add_argument("--output", type=Path, default=DATA / "published/land-prices")
    args = parser.parse_args()
    manifest, payloads = build_release(DATA / "raw/land-prices", args.through)
    write_flat(args.output, manifest, payloads)
    print(f"{manifest['through']}: {len(payloads)} areas (version {manifest['version']})")


if __name__ == "__main__":
    main()
