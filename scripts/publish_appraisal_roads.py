#!/usr/bin/env python3
"""Combine the retained XCT001 extracts and official L01 predecessor prices."""

import argparse
import csv
import gzip
from collections import Counter, defaultdict
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import NamedTuple
from unicodedata import normalize

from publish_land_prices import DATA, PREFECTURES, package_area_release
from publish_retail_rent import verify_flat, write_flat

DATASET = "appraisal-roads"
RAW = DATA / "raw" / DATASET
LAND = DATA / "derived" / "land-prices" / "points.csv"
FIRST_YEAR = 2022
INITIAL_THROUGH = 2026
SOURCE = "https://www.reinfolib.mlit.go.jp/"
LAND_MANIFEST = DATA / "raw" / "land-prices" / "manifest.json"
USES = {"000": "住宅地", "003": "宅地見込地", "005": "商業地", "009": "工業地", "013": "現況林地"}
CREDIT = "出典：国土交通省 不動産情報ライブラリ「地価公示 鑑定評価書」及び国土数値情報「地価公示データ」をもとに街模様が抽出・加工"
NOTICE = "このサービスは、国土交通省の不動産情報ライブラリのAPI機能を使用していますが、提供情報の最新性、正確性、完全性等が保証されたものではありません。"


class Record(NamedTuple):
    # An allowlist of factual fields. Do not archive full reports or free text.
    area: str
    use: str
    number: str
    label: str
    parcel: str
    temporary: str
    area_m2: str
    direction: str
    road_type: str
    width_m: str
    zone: str
    road_year: str
    road_price: str
    multiplier: str
    qualifier: str

    @property
    def point(self):
        return self.area, self.use, self.number

    def validate(self, prefecture, year):
        if (any(not isinstance(v, str) or len(v) > 180 or re.search(r"[\x00-\x1f\x7f]", v) for v in self)
                or not self.area.startswith(prefecture) or not re.fullmatch(r"[0-9]{5}", self.area)
                or self.use not in USES or not re.fullmatch(r"[0-9]{3}", self.number)
                or self.number == "000" or not self.label.strip() or not (self.parcel.strip() or self.temporary.strip())
                or not re.fullmatch(r"[1-9][0-9]{0,9}", self.area_m2)
                or self.road_year not in ("0", str(year - 1))
                or not re.fullmatch(r"[0-9]{1,10}", self.road_price)
                or any(not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,6})?", v) for v in (self.width_m, self.multiplier))):
            raise ValueError(f"{year}/{prefecture}: unexpected appraisal fields for {self.point}")


def reference_points(year, path=LAND):
    """Build the request inventory and look up the *previous* L01 price, if linked."""
    reference = defaultdict(dict)
    claimed = set()
    with path.open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["year"] != str(year):
                continue
            key = (row["municipality_code"], row["use_code"], row["point_number"])
            points = reference[key[0][:2]]
            status = row["selection_status_code"]
            selected = status in ("1", "2")
            previous = row["previous_price_yen_per_m2"]
            # Version 3.1 (through 2023) stored the use and number but no predecessor city.
            previous_city = row["previous_municipality_code"] or (key[0] if year <= 2023 else "")
            predecessor = (previous_city, row["previous_use_code"], row["previous_point_number"])
            if (key in points or key[1] not in USES or status not in ("1", "2", "4", "5")
                    or (status == "1" and predecessor != key) or bool(previous) != selected
                    or (selected and (predecessor in claimed or not all(predecessor)))
                    or row["selected_previous_year"] != str(int(selected)) or (selected and int(previous) <= 0)):
                raise ValueError(f"{year}: inconsistent L01 reference site {key}")
            if selected:
                claimed.add(predecessor)
            points[key] = (predecessor, int(previous)) if selected else (None, None)
    if reference.keys() != PREFECTURES:
        raise ValueError(f"{year}: expected nationwide L01 coverage before collecting reports")
    return reference


def read_extract(path, entry, prefecture, year, expected):
    if (entry["file"] != prefecture + ".json.gz" or path.stat().st_size != entry["bytes"]
            or not 0 < entry["bytes"] < 4_000_000 or sha256(path.read_bytes()).hexdigest() != entry["sha256"]):
        raise ValueError(f"{path}: extract size or digest mismatch")
    with gzip.open(path) as stream:
        data = stream.read(8_000_001)
    if len(data) > 8_000_000:
        raise ValueError(f"{path}: oversized extract")
    rows = defaultdict(list)
    for values in json.loads(data):
        if not isinstance(values, list) or len(values) != len(Record._fields):
            raise ValueError(f"{path}: unexpected columns")
        record = Record(*values)
        record.validate(prefecture, year)
        rows[record.point].append(record)
    if rows.keys() != expected.keys() or any(len(pair) != 2 for pair in rows.values()):
        raise ValueError(f"{path}: expected two reports per L01 site")
    counts = Counter(use[1:] for _, use, _ in expected)
    if entry["requests"].keys() != counts.keys():
        raise ValueError(f"{path}: unexpected request inventory")
    for division, request in entry["requests"].items():
        cached = date.fromisoformat(request["cachedOn"])
        if (cached.isoformat() != request["cachedOn"] or cached.year < year
                or request["reportCount"] != counts[division] * 2 or not 0 < request["responseBytes"] <= 64_000_000
                or not re.fullmatch(r"[a-f0-9]{64}", request["responseSha256"])):
            raise ValueError(f"{path}: invalid source metadata")
    return rows


def clean(value):
    return normalize("NFKC", value).strip()


def road_observation(pair, report_year, previous):
    a, b = pair
    # Never coerce missing prices or multipliers to a road price, or average disagreements.
    if a != b:
        return "conflict", None
    if not int(a.road_price):
        return ("multiplier" if float(a.multiplier) > 0 else "unlisted"), None
    if not int(a.road_year) or float(a.multiplier) or a.qualifier.strip():
        return "conflict", None
    if int(a.road_year) != report_year - 1:
        raise ValueError(f"{report_year}/{a.point}: review an unexpected tax year")
    return "priced", {"year": int(a.road_year), "reportYear": report_year,
                      "pointNumber": a.number,
                      "roadYenPerM2": int(a.road_price), "landYenPerM2": previous}


def site_info(row):
    return {
        "useCode": row.use, "pointNumber": row.number, "siteName": clean(row.label),
        "address": clean(row.parcel) or clean(row.temporary),
        "temporaryLot": clean(row.temporary) or None, "siteAreaM2": int(row.area_m2),
        "direction": clean(row.direction) or None, "roadType": clean(row.road_type) or None,
        "widthM": float(row.width_m) or None,
        "zoning": None if clean(row.zone) in ("", "記載無し") else clean(row.zone),
    }


def append_price(area, row, value, predecessor, prior_sites):
    # Follow only an explicit L01 link within the same jurisdiction and use.
    # A number can be reassigned to a different parcel or frontage.
    details = site_info(row)
    previous = prior_sites.get(predecessor) if predecessor and predecessor[:2] == row.point[:2] else None
    if (not previous or previous["annual"][-1]["year"] + 1 != value["year"]
            or any(previous[k] != v for k, v in details.items() if k != "pointNumber")):
        previous = {**details, "annual": []}
        area.append(previous)
    previous["pointNumber"] = row.number
    previous["annual"].append(value)
    return previous


def coverage(year, counts):
    return {"reportYear": year, "siteCount": sum(counts.values()),
            **{key: counts[key] for key in ("priced", "multiplier", "unlisted", "conflict")}}


def report_years(raw_dir):
    retained = sorted(int(path.name) for path in raw_dir.iterdir() if path.is_dir()
                      and re.fullmatch(r"[0-9]{4}", path.name))
    if (not retained or retained[-1] < INITIAL_THROUGH or retained[-1] > 2100
            or retained != list(range(FIRST_YEAR, retained[-1] + 1))):
        raise ValueError("Expected all archived appraisal editions from 2022 without gaps")
    return retained


def land_dictionary_url(year):
    edition = "v3_1" if year <= 2023 else str(year)
    return f"https://nlftp.mlit.go.jp/ksj/gml/datalist/KsjTmplt-L01-{edition}.html"


def build_release(raw_dir=RAW, land=LAND, land_manifest=LAND_MANIFEST):
    years = report_years(raw_dir)
    dictionaries = {entry["year"]: entry["data_dictionary_url"]
                    for entry in json.loads(land_manifest.read_bytes())["archives"]}
    site_series = defaultdict(list)
    prior_sites = {}
    by_area = defaultdict(list)
    verification = []
    for year in years:
        directory = raw_dir / str(year)
        manifest = json.loads((directory / "manifest.json").read_bytes())
        if (manifest["api"] != "XCT001" or manifest["reportYear"] != year
                or manifest["fields"] != list(Record._fields) or manifest["prefectures"].keys() != PREFECTURES):
            raise ValueError(f"{year}: wrong source, fields or prefectures")
        counts = defaultdict(Counter)
        total = Counter()
        current_sites = {}
        for pref, expected in reference_points(year, land).items():
            rows = read_extract(directory / (pref + ".json.gz"), manifest["prefectures"][pref], pref, year, expected)
            for key, pair in rows.items():
                predecessor, previous = expected[key]
                state, value = road_observation(pair, year, previous)
                counts[key[0]][state] += 1
                total[state] += 1
                if value:
                    current_sites[key] = append_price(site_series[key[0]], pair[0], value, predecessor, prior_sites)
        prior_sites = current_sites
        for code, stats in counts.items():
            by_area[code].append(coverage(year, stats))
        if dictionaries.get(year) != land_dictionary_url(year):
            raise ValueError(f"{year}: review the L01 source URL")
        verification.append({**coverage(year, total), "landSource": dictionaries[year],
                             "manifestSha256": sha256((directory / "manifest.json").read_bytes()).hexdigest()})

    areas = {code: {"areaCode": code, "coverage": stats, "sites": []} for code, stats in by_area.items()}
    for code, records in site_series.items():
        areas[code]["sites"] = sorted(records, key=lambda site: (
            site["useCode"], site["pointNumber"], site["annual"][0]["year"]
        ))

    index = {
        "dataset": DATASET, "source": SOURCE, "api": "XCT001", "unit": "円/㎡",
        "reportYears": years, "years": [year - 1 for year in years],
        "through": years[-1] - 1, "useLabels": USES,
        "credit": CREDIT, "notice": NOTICE, "yearlyVerification": verification,
        "licenses": ["公共データ利用規約（第1.0版）", "https://creativecommons.org/licenses/by/4.0/"],
        "methods": {
            "year": "路線価の対象年は鑑定評価書の「路線価 年」。価格時点とは区別する。",
            "price": "同じ標準地のAPIの2件が年・路線価・所在地等で一致する正の金額のみ採用。倍率・個別・比準などは金額に換算しない。",
            "land": "同年の公示価格は地価公示データの前年価格。選定状況1・2の標準地のみ併記。",
            "series": "公示データの前年地点が明示され、市区町村・用途・地番・地積・前面道路などが一致する連年分を接続。番号変更は各年に記録。全道路を網羅しない。",
        },
    }
    return package_area_release(index, areas)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DATA / "published" / DATASET)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    release, payloads = build_release()
    (verify_flat if args.verify else write_flat)(args.output, release, payloads)
    print(f"{len(payloads)} areas, {sum(row['priced'] for row in release['yearlyVerification'])} priced site-years")


if __name__ == "__main__":
    main()
