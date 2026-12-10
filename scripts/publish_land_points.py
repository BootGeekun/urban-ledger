#!/usr/bin/env python3
"""Publish the latest MLIT L01 standard sites and the prices in that edition."""

import argparse
import json
import re
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from ingest_land_prices import USE_LABELS, normalize_point, point_features
from publish_land_prices import dbf_prices, package_area_release
from publish_retail_rent import write_flat


DATA = Path(__file__).resolve().parents[1] / "data"
PUBLISHED = Path("data/published/land-points")
PROXIMITIES = {"近接", "接面", "駅前広場接面"}
# L01 4.0 product specification, 都市計画の用途地域 (L01_051).
ZONING_LABELS = {
    "1低専": "第一種低層住居専用地域",
    "2低専": "第二種低層住居専用地域",
    "1中専": "第一種中高層住居専用地域",
    "2中専": "第二種中高層住居専用地域",
    "1住居": "第一種住居地域",
    "2住居": "第二種住居地域",
    "準住居": "準住居地域",
    "近商": "近隣商業地域",
    "商業": "商業地域",
    "準工": "準工業地域",
    "工業": "工業地域",
    "工専": "工業専用地域",
    "田園住": "田園住居地域",
    "_": None,
}
FIRST_PRICE_YEAR = 1983
RECENT_YEARS = 5
HISTORY_FIELDS = (
    "選定状況", "住居表示", "地積", "利用現況", "建物構造", "供給施設", "駅からの距離",
    "用途区分", "防火区分", "都市計画区分", "森林区分", "公園区分", "建蔽率", "容積率",
)
UNSELECTED_CHANGES = {"0" * len(HISTORY_FIELDS), "9" * len(HISTORY_FIELDS)}
SELECTED_CHANGES = re.compile(r"[1245][0-3]{13}")


def text(value, context, *, optional=False):
    if optional and value in (None, "", "_"):
        return None
    if (not isinstance(value, str) or not value.strip() or value == "_" or len(value) > 256
            or any(ord(character) < 32 or ord(character) == 127 for character in value)):
        raise ValueError(f"{context}: invalid published text")
    return value


def site_details(feature, year):
    properties = feature["properties"]

    def col(number):
        return properties[f"L01_{number:03d}"]

    point = normalize_point(properties, year, legacy=False)
    site = (point["municipality_code"], point["use_code"], point["point_number"])
    context = f"{year} {'-'.join(site)}"
    first_price_field = 62
    # The movement fields follow all price fields and start one year later.
    first_change_field = first_price_field + len(col(61))
    prices = []
    changes = [None]
    for offset, selected in enumerate(col(61)):
        price = col(first_price_field + offset)
        price_year = FIRST_PRICE_YEAR + offset
        if type(price) is not int or price < 0 or (price > 0) != (selected == "1"):
            raise ValueError(f"{context}: inconsistent selection and price for {price_year}")
        prices.append(price or None)
        if offset == 0:
            continue
        change = col(first_change_field + offset - 1)
        if not isinstance(change, str):
            raise ValueError(f"{context}: invalid attribute movement for {price_year}")
        valid_change = SELECTED_CHANGES.fullmatch(change) if price else change in UNSELECTED_CHANGES
        if not valid_change:
            raise ValueError(f"{context}: inconsistent attribute movement for {price_year}")
        changes.append(change)
    if changes[-1] != "".join(str(col(number)) for number in range(10, 24)):
        raise ValueError(f"{context}: latest attribute movement disagrees with current fields")

    coordinates = feature["geometry"]["coordinates"]
    if len(coordinates) != 2 or not all(
        type(value) in (int, Decimal) and -limit <= value <= limit
        for value, limit in zip(coordinates, (180, 90))
    ):
        raise ValueError(f"{context}: invalid longitude or latitude")
    proximity = text(col(49), context, optional=True)
    road_distance = col(50)
    if (proximity is not None and proximity not in PROXIMITIES) or type(road_distance) is not int or road_distance < 0:
        raise ValueError(f"{context}: invalid transport proximity or road distance")
    site_area = col(27)
    zoning_code = col(51)
    if type(site_area) is not int or site_area <= 0:
        raise ValueError(f"{context}: invalid standard-site area")
    if not isinstance(zoning_code, str) or zoning_code not in ZONING_LABELS:
        raise ValueError(f"{context}: unknown urban-planning zoning code {zoning_code!r}")
    point = {
        "siteName": text(col(24), context),
        "useCode": site[1],
        "pointNumber": site[2],
        "parcelAddress": text(col(25), context),
        "residentialAddress": text(col(26), context, optional=True),
        "coordinates": [float(value) for value in coordinates],
        "siteAreaM2": site_area,
        "zoning": ZONING_LABELS[zoning_code],
        "surroundingLandUse": text(col(47), context, optional=True),
        "nearestTransport": text(col(48), context, optional=True),
        "transportProximity": proximity,
        "roadDistanceM": road_distance,
        "pricesYenPerM2": prices[-RECENT_YEARS:],
        "historyChanges": changes[-RECENT_YEARS:],
    }
    first_selected = col(61).index("1")
    if first_selected < len(prices) - RECENT_YEARS:
        point["earlierHistory"] = {
            "firstYear": FIRST_PRICE_YEAR + first_selected,
            "pricesYenPerM2": prices[first_selected:-RECENT_YEARS],
            "historyChanges": changes[first_selected:-RECENT_YEARS],
        }
    return site, point


def build_release(raw_dir):
    source = json.loads((raw_dir / "manifest.json").read_text(encoding="utf-8"))
    entries = source["archives"]
    entry = max(entries, key=lambda row: row["year"])
    year = entry["year"]
    if (sum(row["year"] == year for row in entries) != 1 or year < 2026
            or entry["product_specification_version"] != "4.0"
            or entry["file"] != f"L01-{year % 100:02d}_GML.zip"
            or entry["valuation_date"] != f"{year}-01-01"):
        raise ValueError(f"{year}: expected one nationwide MLIT archive with L01 specification 4.0")
    path = raw_dir / entry["file"]
    # The DBF reader checks the retained ZIP checksum and all 47 prefectures.
    dbf = dbf_prices(path, entry)
    sites = {}
    for feature in point_features(path, entry["geojson_member"]):
        site, point = site_details(feature, year)
        if site in sites or point["pricesYenPerM2"][-1] != dbf.get(site):
            raise ValueError(f"{year} {site}: duplicate or inconsistent GeoJSON point")
        sites[site] = point
    if sites.keys() != dbf.keys():
        raise ValueError(f"{year}: GeoJSON and DBF site lists differ")

    as_of = entry["valuation_date"]
    years = list(range(year - RECENT_YEARS + 1, year + 1))
    areas = defaultdict(list)
    for (area, _, _), point in sorted(sites.items()):
        areas[area].append(point)
    index = {
        "dataset": "land-points",
        "unit": "円/㎡",
        "through": str(year),
        "asOf": as_of,
        "years": years,
        "source": entry["data_dictionary_url"],
        "archiveSource": entry["source_url"],
        "archiveSha256": entry["sha256"],
        "pointCount": len(sites),
        "credit": f"国土交通省「{source['dataset']}」をもとに街模様が作成",
        "license": {key: source["license"][key] for key in ("name", "url")},
        "useLabels": USE_LABELS,
        "historyChangeFields": HISTORY_FIELDS,
        "methods": {
            "coverage": "最新年1月1日の公示価格がある標準地を原本の市区町村・区コードで収録。最新年に掲載されない地点は対象外。",
            "location": "座標・地番・住居表示・用途・周辺土地利用と最寄りの交通施設は最新年の値。原本の座標順は経度、緯度。",
            "siteAttributes": "地積（L01_027、㎡）と都市計画の用途地域（L01_051）は最新年の基準日時点。用途地域は製品仕様の名称に直し、原本の記載なしをnullで表す。",
            "transport": "最寄りの交通施設は駅またはバス停など。道路距離0 mと近接区分は原本どおり。",
            "history": "最新年原本に収録された1983年以降の価格を選定フラグと照合。直近5年より前に価格がある地点はearlierHistoryに最初の公表価格の年から直近5年の前年までを収録。未選定・休止の価格はnull。過年度の所在地・用途・交通施設は収録しない。",
            "changes": "原本の14桁の属性移動を価格と同じ年順で保持。先頭は選定状況（1 継続、2 標準地番号変更、4 新設・選定替え、5 隔年調査）。全0は未選定、全9は休止。後続は属性の変更区分。1983年は原本に属性移動がないためnull。",
        },
    }
    return package_area_release(index, {
        code: {"areaCode": code, "asOf": as_of, "years": years, "points": points}
        for code, points in areas.items()
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DATA.parent / PUBLISHED)
    args = parser.parse_args()
    manifest, payloads = build_release(DATA / "raw/land-prices")
    write_flat(args.output, manifest, payloads)
    print(f"{manifest['asOf']}: {manifest['pointCount']} points in {len(payloads)} areas (version {manifest['version']})")


if __name__ == "__main__":
    main()
