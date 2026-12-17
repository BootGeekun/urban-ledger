"""Descriptive land-price comparisons around new stations with verified opening dates."""

from collections import Counter, defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
import json
from math import cos, radians
from pathlib import Path
import re
from statistics import median
from unicodedata import normalize

from historical_land_links import LAST_HISTORICAL_YEAR, historical_comparisons, nearby_coordinates
from ingest_land_prices import point_features
from publish_land_prices import archived_sources, dbf_prices
from publish_land_rollups import verified_comparisons
from publish_land_station_context import EARTH_RADIUS_M, coordinate_pair, distance_to_line
from publish_station_passengers import IDENTITY, read_station_features, station_observation, year_fields


BASELINE_YEARS = 5
FIRST_LAND_YEAR = 2014  # Earlier archived editions do not carry a predecessor price.
NEAR_RADII = (600, 800, 1000)
NEAR_RADIUS = 800
RING_INNER, RING_OUTER = 1200, 2500
MIN_SITES = 5
STATION_CODE = re.compile(r"[0-9]{6}")


def _name(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("A published operator, line and station name are required")
    return "".join(normalize("NFKC", value).split())


def _opening(opening):
    if not isinstance(opening, dict) or not isinstance(opening.get("date"), str):
        raise ValueError("An ISO opening date is required")
    day = date.fromisoformat(opening["date"])
    if day.isoformat() != opening["date"]:
        raise ValueError("The opening date must use YYYY-MM-DD")
    stations = opening.get("stations")
    if not isinstance(stations, list) or not stations:
        raise ValueError("At least one new station is required")
    names = tuple(_name(station) for station in stations)
    if len(set(names)) != len(names):
        raise ValueError("Repeated new station name")
    return day, _name(opening.get("operator")), _name(opening.get("line")), names


def _archives(raw, publication, years):
    entries, _, _ = archived_sources(raw, years[-1])
    pins = defaultdict(list)
    for row in publication["yearlyVerification"]:
        pins[row["year"]].append(row["archiveSha256"])
    editions = [(path, entry) for path, entry in entries if entry["year"] in years]
    if [entry["year"] for _, entry in editions] != list(years):
        raise ValueError("The land-price archive window has missing years")
    for path, entry in editions:
        year = entry["year"]
        if (entry["valuation_date"] != f"{year}-01-01" or pins[year] != [entry["sha256"]]
                or path.is_symlink() or path.parent.is_symlink()):
            raise ValueError(f"The land-price archive and adopted edition differ for {year}")
    return editions


def _station_shapes(raw, release, opening, operator, line, names):
    manifest_path = raw / "manifest.json"
    if raw.is_symlink() or manifest_path.is_symlink():
        raise ValueError("Unexpected link in the station-data archive")
    manifest = json.loads(manifest_path.read_bytes())
    if (manifest["archiveSha256"] != release["archiveSha256"] or manifest["years"] != release["years"]
            or not isinstance(manifest["archive"], str) or Path(manifest["archive"]).name != manifest["archive"]
            or (raw / manifest["archive"]).is_symlink()):
        raise ValueError("The station archive and adopted edition differ")
    years = manifest["years"]
    fiscal_year = opening.year - (opening.month < 4)
    if fiscal_year - 1 not in years or fiscal_year + 1 not in years:
        return []
    by_code, by_identity, by_group = defaultdict(list), defaultdict(set), defaultdict(set)
    for feature in read_station_features(raw, manifest):
        row = feature["properties"]
        code, group = (row[IDENTITY[key]] for key in ("stationCode", "groupCode"))
        if code is None:
            continue
        if any(not isinstance(value, str) or not STATION_CODE.fullmatch(value) for value in (code, group)):
            raise ValueError("Invalid station archive identifiers")
        identity = tuple(_name(row[IDENTITY[key]]) for key in ("operator", "line", "stationName"))
        if by_code[code] and (identity, group) != by_code[code][0][:2]:
            raise ValueError("A station identifier has more than one identity")
        by_code[code].append((identity, group, row, feature["geometry"]["coordinates"]))
        by_identity[identity].add(code)
        by_group[group].add(code)

    shapes = []
    selected_groups = set()
    for name in names:
        candidates = by_identity[operator, line, name]
        if len(candidates) != 1:
            return []
        code, = candidates
        features = by_code[code]
        group = features[0][1]
        if group in selected_groups:
            return []
        selected_groups.add(group)
        # A first observation near the official date must support a genuinely new station.
        # S12 can omit the opening month when service began near the fiscal-year end.
        rows = [item[2] for item in features]
        annual = [station_observation(rows, year) for year in years]
        first = next((row["year"] for row in annual if (row["passengersPerDay"] or 0) > 0), None)
        if first not in (fiscal_year, fiscal_year + 1) or (annual[-1]["passengersPerDay"] or 0) <= 0:
            return []
        for related in by_group[group] - {code}:
            related_rows = [item[2] for item in by_code[related]]
            if any((station_observation(related_rows, year)["passengersPerDay"] or 0) > 0
                   for year in years if year < fiscal_year):
                return []
        shape, = (item[3] for item in features if year_fields(item[2], years[-1])[0] == 1)
        if not isinstance(shape, list) or len(shape) < 2 or any(not isinstance(point, list) for point in shape):
            raise ValueError("Invalid new-station geometry")
        shapes.append([coordinate_pair(point) for point in shape])
    return shapes


def _annual_sites(path, entry, prior_prices, prior_metadata, shapes):
    year = entry["year"]
    metadata = {} if year <= LAST_HISTORICAL_YEAR else None
    prices = dbf_prices(path, entry, historical_points=metadata)
    if metadata is not None:
        points = ((site, point.coordinate) for site, point in metadata.items() if site[1] == "000")
        links = (historical_comparisons(metadata, prices, prior_metadata, prior_prices)[0]
                 if prior_prices is not None else {})
    else:
        links = verified_comparisons(path, entry, prices, prior_prices)
        area, use, number = ((22, 1, 2) if entry["product_specification_version"] == "3.1" else (1, 2, 3))
        keys = [f"L01_{field:03}" for field in (area, use, number)]
        points = ((tuple(row["properties"][key] for key in keys), tuple(map(float, row["geometry"]["coordinates"])))
                  for row in point_features(path, entry["geojson_member"]) if row["properties"][keys[1]] == "000")

    xs, ys = zip(*(point for shape in shapes for point in shape))
    # A conservative envelope makes the precise distance calculation local. The
    # margin exceeds the outer band even at the northern limit of Japanese data.
    west, east, south, north = min(xs) - 0.06, max(xs) + 0.06, min(ys) - 0.06, max(ys) + 0.06
    selected = {}
    latitude_m = radians(1) * EARTH_RADIUS_M
    for site, coordinate in points:
        lon, lat = coordinate
        if prices[site] <= 0 or not (west <= lon <= east and south <= lat <= north):
            continue
        longitude_m = latitude_m * cos(radians(lat))
        distance, station = min((distance_to_line(shape, lon, lat, longitude_m, latitude_m), i)
                                for i, shape in enumerate(shapes))
        if distance <= RING_OUTER:
            selected[site] = (prices[site], distance, coordinate, station)
    return selected, links, prices, metadata


def _advance(panel, locations, links):
    # Two current points claiming the same predecessor are both ineligible.
    predecessor_count = Counter(previous for previous, _ in links.values())
    result = {}
    for site, observation in locations.items():
        if site not in links:
            continue
        previous, _ = links[site]
        if (previous in panel and previous[1] == site[1] and predecessor_count[previous] == 1
                and nearby_coordinates(observation[2], panel[previous][-1][2])):
            result[site] = panel[previous] + [observation]
    return result


def _panel(editions, shapes):
    panel, prices, metadata = {}, None, None
    for path, entry in editions:
        locations, links, next_prices, next_metadata = _annual_sites(path, entry, prices, metadata, shapes)
        panel = _advance(panel, locations, links) if prices is not None else {
            site: [observation] for site, observation in locations.items()
        }
        if not panel:
            break
        prices, metadata = next_prices, next_metadata
    return list(panel.values())


def _value(value):
    rounded = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return float(rounded) if rounded else 0.0


def _change(panel, before, after):
    return median(Decimal(100 * (site[after][0] - site[before][0])) / site[before][0] for site in panel)


def _station_sensitivity(near, ring, base, end):
    differences = []
    groups = {site[base][3] for site in near + ring}
    for station in groups:
        reduced_near = [site for site in near if site[base][3] != station]
        reduced_ring = [site for site in ring if site[base][3] != station]
        if min(len(reduced_near), len(reduced_ring)) >= MIN_SITES:
            differences.append(_change(reduced_near, base, end) - _change(reduced_ring, base, end))
    return differences


def _table(panel, day, years, line, names, sources):
    near = {radius: [site for site in panel if max(p[1] for p in site) <= radius] for radius in NEAR_RADII}
    ring = [site for site in panel if min(p[1] for p in site) >= RING_INNER]
    main = near[NEAR_RADIUS]
    if min(len(main), len(ring)) < MIN_SITES:
        return None
    anchor = years[BASELINE_YEARS]
    first, last = years[0], years[-1]
    base = BASELINE_YEARS
    end = len(years) - 1
    before_near, before_ring = (_value(_change(group, 0, base)) for group in (main, ring))
    after_near, after_ring = (_value(_change(group, base, end)) for group in (main, ring))
    sensitivity = []
    for radius in (NEAR_RADII[0], NEAR_RADII[-1]):
        group = near[radius]
        if len(group) >= MIN_SITES:
            sensitivity.append(f"{radius:,}m以内は{_value(_change(group, base, end)):+.2f}%（{len(group)}地点）")
        else:
            sensitivity.append(f"{radius:,}m以内は{len(group)}地点で集計値なし")
    summary = (
        f"{first}年1月1日から{anchor}年1月1日までの地点別変動率中央値は、新駅近くで{before_near:+.2f}%、"
        f"比較範囲で{before_ring:+.2f}%でした。{anchor}年1月1日から{last}年1月1日までは"
        f"それぞれ{after_near:+.2f}%、{after_ring:+.2f}%でした。後の5年間の変化を距離別に見ると、"
        f"{'、'.join(sensitivity)}でした。"
    )
    if len(names) > 1:
        differences = _station_sensitivity(main, ring, base, end)
        if differences:
            low, high = (_value(value) for value in (min(differences), max(differences)))
            span = f"{low:+.2f}〜{high:+.2f}" if low != high else f"{low:+.2f}"
            summary += (
                "基準年に最も近い駅を1駅ずつ両方の範囲から外すと、後の5年間の中央値は、"
                f"新駅近くと比較範囲の差が{span}ポイントでした（{len(differences)}通り）。"
            )
    series = []
    for label, group in ((f"新駅から{NEAR_RADIUS:,}m以内", main), (f"新駅から{RING_INNER:,}〜{RING_OUTER:,}m", ring)):
        series.append({
            "label": label,
            "values": [_value(median(Decimal(100 * site[i][0]) / site[base][0] for site in group))
                       for i in range(len(years))],
            "counts": [len(group)] * len(years),
        })
    return {
        "id": "precedent_land", "title": f"{line}の新駅周辺で開業前後の住宅地公示地価を比較",
        "dataset": "land-points", "unit": f"指数（{anchor}年＝100）", "periodKind": "year",
        "periods": [str(year) for year in years],
        "series": series, "summary": summary,
        "method": (
            f"開業日{day.year}年{day.month}月{day.day}日の新駅（{'、'.join(names)}）を対象に、"
            f"{first}〜{last}年の毎年1月1日の住宅地公示地価を比較。駅を表す線までの直線距離で範囲を定め、"
            "毎年同じ距離帯にあり、原本の前年地点番号と前年価格を照合できた継続地点を集計。"
            f"地点ごとに{anchor}年1月1日の価格を100として指数の中央値を求め、5年間の変動率も地点別に計算した。"
        ),
        "caution": (
            f"{MIN_SITES}地点未満の範囲は集計値を表示しない。前年から位置が100mを超えて変わった地点や入替地点は対象外。"
            "駅の線形は収録版のもので、徒歩圏や工事区域とは異なる。距離（600m・1,000m）や対象駅によって差や順位は変わり得る。"
            "比較範囲も新駅の影響を受け得る。景気や周辺開発などの違いがあり、他事業の価格の予測には使えない。"
        ),
        "sources": sources,
    }


def precedent_comparisons(ledger, opening) -> list[dict]:
    """Compare a fixed panel of homesite prices around the named new stations."""
    day, operator, line, names = _opening(opening)
    anchor = day.year - (day.month == day.day == 1)
    years = range(anchor - BASELINE_YEARS, anchor + BASELINE_YEARS + 1)
    land = ledger.manifest("land-rollups")
    if years[0] < max(FIRST_LAND_YEAR, int(land["from"])) or years[-1] > int(land["through"]):
        return []
    raw = ledger.root.parent.parent / "data/raw"
    if raw.is_symlink() or raw.parent.is_symlink():
        raise ValueError("Unexpected link in the raw data directory")
    directory = ledger.manifest("station-directory")
    shapes = _station_shapes(raw / "station-passengers", directory, day, operator, line, names)
    if not shapes:
        return []
    land_raw = raw / "land-prices"
    if (land_raw.is_symlink() or (land_raw / "historical").is_symlink()
            or any((folder / "manifest.json").is_symlink() for folder in (land_raw, land_raw / "historical"))):
        raise ValueError("Unexpected link in the land-price archive")
    editions = _archives(land_raw, land, years)
    trace = getattr(ledger, "used", {})
    if "land-rollups" in trace:
        trace["land-rollups"]["files"].update({f"L01-{item['year']}": item["sha256"] for _, item in editions})
        trace["station-directory"]["files"]["S12"] = directory["archiveSha256"]
    licenses = [record["url"] for record in land["licenses"]
                if int(record["from"]) <= years[-1] and int(record["through"]) >= years[0]]
    sources = list(dict.fromkeys([land["source"], directory["source"], *licenses, directory["license"]]))
    table = _table(_panel(editions, shapes), day, years, line, names, sources)
    if table is None:
        return []
    table["credit"] = f"{land['credit']}。{directory['credit']}。"
    return [table]
