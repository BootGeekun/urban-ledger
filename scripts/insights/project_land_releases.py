"""Compare verified continuous L01 sites using each year's published attributes."""

from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from statistics import median
import json
import re
from unicodedata import normalize
from weakref import WeakKeyDictionary
from zipfile import BadZipFile

from historical_land_links import historical_comparisons
from ingest_land_prices import USE_LABELS, point_features, normalize_point
from publish_land_points import text
from publish_land_prices import PREFECTURES, dbf_prices
from publish_land_rollups import RATE_SPECS, regions
from publish_land_station_context import RADIUS_M, coordinate_pair, index_stations, nearby_features
from publish_station_passengers import LICENSE, read_station_features

from .inputs import CODE


LAND = "land-points"
CONTEXT = "land-station-context"
USES = {"000": ("residential", "住宅地"), "005": ("commercial", "商業地")}
MINIMUM_COUNT = 3


# Earlier editions need a separate reader for their annual transport attributes.
FIRST_YEAR = 2021
SHA256 = re.compile(r"[0-9a-f]{64}")
ARCHIVE_BASE = "https://nlftp.mlit.go.jp/ksj/gml/data/L01"
_CACHE = WeakKeyDictionary()


def _station_name(value):
    if value is None:
        return ""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Invalid L01 or S12 transport name")
    return "".join(normalize("NFKC", value).split()).removesuffix("駅")


def _number(value):
    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return float(rounded) if rounded else 0.0


def _series(label, rates, periods):
    return {
        "label": label,
        "values": [_number(median(rates[year])) if len(rates[year]) >= MINIMUM_COUNT else None for year in periods],
        "counts": [len(rates[year]) for year in periods],
    }


def _source_manifest(directory):
    path = directory / "manifest.json"
    if path.is_symlink() or directory.is_symlink():
        raise ValueError("Unexpected link in source archive inventory")
    try:
        return json.loads(path.read_bytes())
    except OSError as exc:
        raise ValueError("Missing source archive inventory") from exc


def _archive_inventory(raw):
    historical = _source_manifest(raw / "historical")
    recent = _source_manifest(raw)
    if (recent.get("dataset_code") != "L01" or recent["license"]["url"] != LICENSE
            or {"years": "2019–2021", "terms": "CC BY 4.0", "url": LICENSE} not in historical["licenses"]):
        raise ValueError("Unexpected L01 identity or unreviewed source license")
    entries = {}
    for directory, manifest in ((raw / "historical", historical), (raw, recent)):
        for entry in manifest["archives"]:
            year = entry["year"]
            if type(year) is not int or not 2007 <= year <= 9999:
                raise ValueError("Invalid L01 archive year")
            if year < FIRST_YEAR - 1:
                continue
            stem = f"L01-{year % 100:02d}"
            name = f"{stem}_GML.zip"
            if (year in entries or entry["file"] != name or entry["valuation_date"] != f"{year}-01-01"
                    or entry["source_url"] != f"{ARCHIVE_BASE}/{stem}/{name}"
                    or not SHA256.fullmatch(entry["sha256"]) or type(entry["size_bytes"]) is not int
                    or entry["size_bytes"] <= 0 or type(entry["point_count"]) is not int or entry["point_count"] <= 0
                    or (year < 2022) != (directory != raw)):
                raise ValueError(f"{year}: invalid or duplicate nationwide L01 archive")
            entries[year] = (directory / name, entry)
    return entries


def _release_points(path, entry, prices, previous_prices, historical_links=None):
    year = entry["year"]
    historical = historical_links is not None
    legacy = entry.get("product_specification_version") == "3.1"
    if not historical and entry.get("product_specification_version") not in RATE_SPECS:
        raise ValueError(f"{year}: unrecognized L01 comparison specification")
    member = "L01-21.geojson" if historical else entry["geojson_member"]
    seen, predecessors = set(), set()
    rows = defaultdict(list)
    for feature in point_features(path, member):
        fields = feature["properties"]
        if historical:
            site = fields["L01_021"], fields["L01_001"], fields["L01_002"]
            if fields["L01_005"] != str(year) or not re.fullmatch(r"[0-9]+", fields["L01_006"]):
                raise ValueError(f"{year}: invalid GeoJSON year or price for {site}")
            price = int(fields["L01_006"])
            previous = historical_links.get(site, (None, None))[0]
            transport = fields["L01_045"]
        else:
            point = normalize_point(fields, year, legacy)
            site = point["municipality_code"], point["use_code"], point["point_number"]
            price = point["price_yen_per_m2"]
            previous = None
            if point["yoy_pct"] is not None:
                previous = (site[0] if legacy else point["previous_municipality_code"],
                            point["previous_use_code"], point["previous_point_number"])
                area, use, number = previous
                if (not area or not re.fullmatch(r"[0-9]{5}", area) or area[:2] not in PREFECTURES
                        or use not in USE_LABELS or not number or not re.fullmatch(r"[0-9]{3}", number)
                        or previous_prices.get(previous) != point["previous_price_yen_per_m2"]):
                    raise ValueError(f"{year} {site}: invalid predecessor or previous ZIP price discrepancy")
            transport = fields["L01_048"]
        if site in seen or prices.get(site) != price:
            raise ValueError(f"{year}: duplicate site or DBF/GeoJSON price discrepancy for {site}")
        seen.add(site)
        if previous is None:
            continue
        if previous in predecessors:
            raise ValueError(f"{year}: multiple sites refer to the same predecessor {previous}")
        predecessors.add(previous)
        if site[1] in USES:
            label = text(transport, f"{year} {site}", optional=True)
            coordinates = tuple(coordinate_pair([float(v) for v in feature["geometry"]["coordinates"]]))
            prior = previous_prices[previous]
            rows[site[0]].append((site[1], _station_name(label), coordinates, Decimal(100 * (price - prior)) / prior))
    if seen != prices.keys():
        raise ValueError(f"{year}: GeoJSON and DBF point coverage differs")
    return rows


class _ArchiveCache:
    def __init__(self, raw):
        self.raw = raw
        try:
            self.entries = _archive_inventory(raw / "land-prices")
        except (AttributeError, KeyError, TypeError) as exc:
            raise ValueError("Invalid L01 archive inventory") from exc
        self.prices = {}
        self.history = {}
        self.rows = {}
        self.station_index = None

    def prices_for(self, year):
        if year not in self.prices:
            path, entry = self.entries[year]
            if path.is_symlink():
                raise ValueError(f"{year}: unexpected archive link")
            historical = {} if year < 2022 else None
            self.prices[year] = dbf_prices(path, entry, historical_points=historical)
            if historical is not None:
                self.history[year] = historical
        return self.prices[year]

    def rows_for(self, year):
        if year not in self.entries or year - 1 not in self.entries:
            return None
        if year not in self.rows:
            path, entry = self.entries[year]
            try:
                current, previous = self.prices_for(year), self.prices_for(year - 1)
                links = None
                if year < 2022:
                    links, _ = historical_comparisons(self.history[year], current, self.history[year - 1], previous)
                self.rows[year] = _release_points(path, entry, current, previous, links)
            except (OSError, BadZipFile, KeyError, TypeError) as exc:
                raise ValueError(f"{year}: invalid or missing nationwide L01 archive") from exc
        return self.rows[year]

    def stations_for(self, context):
        if self.station_index is None:
            directory = self.raw / "station-passengers"
            try:
                meta = _source_manifest(directory)
                keys = ("archiveSha256", "archiveSource", "source", "years", "license")
                if any(meta[key] != context[key] for key in keys):
                    raise ValueError("S12 archive and published station context differ")
                if (directory / meta["archive"]).is_symlink():
                    raise ValueError("Unexpected S12 archive link")
                features = read_station_features(directory, meta)
                self.station_index = index_stations(features, meta)[:4]
            except (OSError, BadZipFile, KeyError, TypeError) as exc:
                raise ValueError("Invalid or missing S12 archive") from exc
        return self.station_index


def _station_groups(coordinates, requested, station_index):
    shapes, cells, profiles, representatives = station_index
    return {profiles[representatives[i]]["groupCode"] for _, i in nearby_features(coordinates, shapes, cells)
            if i in representatives and _station_name(profiles[representatives[i]]["stationName"]) == requested}


def release_land_comparisons(ledger, code, station=None, *, years=6) -> list[dict]:
    """Return matched annual L01 changes using the attributes published in each edition."""
    if not isinstance(code, str) or not CODE.fullmatch(code):
        raise ValueError("L01 comparisons require a municipality or ward code")
    if type(years) is not int or years < 1:
        raise ValueError("Land comparison window must be a positive number of years")
    requested = _station_name(station)
    if station is not None and not requested:
        raise ValueError("A station name is required for a station comparison")

    land = ledger.manifest(LAND)
    through = land.get("through")
    if not isinstance(through, str) or not re.fullmatch(r"[0-9]{4}", through) or int(through) < FIRST_YEAR:
        raise ValueError("Invalid published L01 valuation year")
    latest = int(through)
    if ledger not in _CACHE:
        _CACHE[ledger] = _ArchiveCache(ledger.root.parent / "raw")
    cache = _CACHE[ledger]
    latest_entry = cache.entries.get(latest, (None, {}))[1]
    if (land.get("asOf") != latest_entry.get("valuation_date") or not latest_entry
            or land.get("archiveSha256") != latest_entry["sha256"] or land.get("archiveSource") != latest_entry["source_url"]):
        raise ValueError("Latest L01 archive and published release differ")
    context = None
    if requested:
        context = ledger.manifest(CONTEXT)
        if (context.get("landPointsVersion") != land.get("version") or context.get("landAsOf") != land["asOf"]
                or context.get("landArchiveSha256") != land["archiveSha256"]
                or context.get("radiusM") != RADIUS_M or context.get("license") != LICENSE):
            raise ValueError("L01 and station-context releases differ")
        station_index = cache.stations_for(context)

    periods = range(max(FIRST_YEAR, latest - years + 1), latest + 1)
    available, used_years, matched_stations = set(), set(), set()
    rates = defaultdict(lambda: defaultdict(list))
    for year in periods:
        rows = cache.rows_for(year)
        if rows is None:
            continue
        available.add(year)
        used_years.update((year - 1, year))
        for area, cohort in rows.items():
            if code not in regions(area):
                continue
            for use, transport, coordinates, rate in cohort:
                target = requested and transport == requested
                if target:
                    matches = _station_groups(coordinates, requested, station_index)
                    matched_stations.update(matches)
                    if len(matches) != 1:
                        continue
                elif requested and not transport:
                    continue
                rates[use, bool(target)][year].append(rate)
    if requested and len(matched_stations) != 1:
        return []

    used = getattr(ledger, "used", None)
    if used is not None:
        for year in used_years:
            entry = cache.entries[year][1]
            used[LAND]["files"][f"L01-{year}"] = entry["sha256"]
        if requested:
            used[CONTEXT]["files"]["S12"] = context["archiveSha256"]
    sources = [cache.entries[year][1]["source_url"] for year in sorted(used_years)]
    if requested:
        sources.append(context["source"])
    sources.append(LICENSE)

    names = {item["areaName"] for item in ledger.catalog() if item["areaCode"] == code}
    area_name = next(iter(names)) if len(names) == 1 else f"市区町村コード{code}"
    label = normalize("NFKC", station).strip() if requested else ""
    if requested and not label.endswith("駅"):
        label += "駅"
    method = ("各年1月1日の地価公示で、当年の標準地を市区町村コードと用途で集計し、政令指定都市全体は各区の標準地をまとめます。"
              "継続または番号変更が記録された地点のうち、前年版で地点と価格を確認できた事例について、"
              "前年と当年の公示価格から地点別の前年比を求め、その中央値を小数第2位まで示します。")
    caution = (f"{MINIMUM_COUNT}地点未満の値は空欄。各年で標準地の構成が異なり、公示地価から個別取引の価格や開発の影響は特定できません。")
    credit = "国土交通省「国土数値情報（地価公示データ）」をもとに街模様が加工（CC BY 4.0）"
    if requested:
        method += ("その年の交通施設名を使い、対象駅は駅別乗降客数データの同名駅の線形から直線1,000m以内にある地点と照合。"
                   "比較先は同じ市区のほかの交通施設が最寄りの地点です。")
        caution += ("交通施設名が不明の地点と、同名駅を一意に照合できない地点は集計対象外。"
                    "駅の位置の照合には最新の駅データを使用し、候補の範囲は事業区域や駅の出入口からの徒歩圏とは異なります。")
        credit = "国土交通省「国土数値情報（地価公示データ、駅別乗降客数）」をもとに街模様が加工（CC BY 4.0）"

    tables = []
    for use, (suffix, name) in USES.items():
        other = _series(f"{area_name}内のその他" if requested else f"{area_name}全体", rates[use, False], periods)
        series = [_series(f"{label}が最寄り", rates[use, True], periods), other] if requested else [other]
        for row in series:
            row["counts"] = [count if year in available else None for year, count in zip(periods, row["counts"])]
        comparable = [i for i in range(len(periods)) if all(row["values"][i] is not None for row in series)]
        if not comparable:
            continue
        i = comparable[-1]
        title = (f"{label}を最寄りとする{name}と{area_name}内のほかの地点"
                 if requested else f"{area_name}の{name}の公示地価")
        reading = "、".join(f"{row['label']}で{row['values'][i]:+.2f}%（{row['counts'][i]}地点）" for row in series)
        tables.append({
            "id": f"land_{suffix}", "title": title, "dataset": LAND, "unit": "%", "periodKind": "year",
            "periods": list(map(str, periods)), "series": series,
            "summary": f"{periods[i]}年1月1日の公示地価の前年比中央値は、{reading}でした。",
            "method": method, "caution": caution, "sources": sources, "credit": credit,
        })
    return tables
