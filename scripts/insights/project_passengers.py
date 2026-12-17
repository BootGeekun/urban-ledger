"""Compare annual S12 passenger records for explicitly identified nearby stations."""

import re
from urllib.parse import urlsplit

from .inputs import CODE, read_checked


DATASET = "station-directory"
CONTEXT = "land-station-context"
UNIT = "人/日"
STATION_CODE = re.compile(r"[0-9]{6}")


def _source_years(directory, context):
    years = directory.get("years")
    if (not isinstance(years, list) or not years
            or any(type(year) is not int or not 1000 <= year <= 9999 for year in years)
            or years != list(range(years[0], years[-1] + 1)) or directory.get("through") != years[-1]
            or context.get("through") != years[-1] or context.get("years") != years
            or not isinstance(directory.get("archiveSha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", directory["archiveSha256"])
            or context.get("archiveSha256") != directory["archiveSha256"]
            or directory.get("unit") != UNIT or context.get("unit") != UNIT):
        raise ValueError("Station directory and nearby-station data use different S12 releases")
    return years


def _shard(ledger, directory, station_code):
    prefix = station_code[:4]
    path = f"shards/{prefix}.json"
    shards = directory.get("shards")
    ref = shards.get(prefix) if isinstance(shards, dict) else None
    if (not isinstance(ref, dict) or ref.get("path") != path
            or not isinstance(ref.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", ref["sha256"])):
        raise ValueError(f"Missing or invalid station directory shard: {prefix}")
    try:
        shard = read_checked(ledger.root / DATASET / path, ref["sha256"])
    except OSError as error:
        raise ValueError(f"Unable to read station directory shard: {prefix}") from error
    if not isinstance(shard, dict):
        raise ValueError(f"Invalid station directory shard: {prefix}")
    if DATASET in getattr(ledger, "used", {}):
        ledger.used[DATASET]["files"][path] = ref["sha256"]
        ledger.used[DATASET]["files"]["S12"] = directory["archiveSha256"]
    return shard


def _annual(profile, source_years):
    annual = profile.get("annual")
    if (not isinstance(annual, list) or any(not isinstance(row, dict) for row in annual)
            or [row.get("year") for row in annual] != source_years):
        raise ValueError("Station reporting years are missing, duplicated, or out of order")
    by_year = {}
    for row in annual:
        year, count, duplicate, availability, note, reason = (
            row.get(key) for key in ("year", "passengersPerDay", "duplicateCode", "availabilityCode", "note", "missingReason")
        )
        if (type(year) is not int or any(key not in row for key in ("note", "missingReason", "passengersPerDay"))
                or (note is not None and not isinstance(note, str))
                or (reason is not None and (not isinstance(reason, str) or not reason))
                or (count is not None and (type(count) is not int or not 0 <= count <= 2**53 - 1))
                or (duplicate is not None and (type(duplicate) is not int or duplicate not in (0, 1, 2, 3)))
                or (availability is not None and (type(availability) is not int or availability not in (0, 1, 2, 3, 4)))
                or (reason is None and (duplicate != 1 or availability != 1 or count is None))
                or (reason is not None and count is not None)):
            raise ValueError(f"Invalid S12 observation in {year}")
        # A noted count may cover a second station or operator, use an estimate, or change basis.
        by_year[year] = count if count and note is None else None
    return by_year


def passenger_comparisons(ledger, code, stations, *, years=8) -> list[dict]:
    """Use only explicit S12 identities whose directory and local context agree."""
    if not isinstance(code, str) or not CODE.fullmatch(code):
        raise ValueError("A municipality or ward code is required")
    if type(years) is not int or years < 1:
        raise ValueError("The passenger comparison window must be a positive number of years")
    if not isinstance(stations, list) or not 1 <= len(stations) <= 2:
        raise ValueError("Provide one or two station identities")
    station_codes = set()
    for request in stations:
        if (not isinstance(request, dict) or not all(
                isinstance(request.get(key), str) and request[key] and request[key] == request[key].strip()
                for key in ("stationCode", "station", "operator")
        ) or not STATION_CODE.fullmatch(request["stationCode"]) or request["stationCode"] in station_codes):
            raise ValueError("Each request needs a distinct S12 stationCode, station, and operator")
        station_codes.add(request["stationCode"])

    local = ledger.area(CONTEXT, code)
    if local is None:
        return []
    if (not isinstance(local, dict) or local.get("areaCode") != code
            or not isinstance(local.get("profiles"), dict)):
        raise ValueError("Invalid local station profile inventory")
    if local["profiles"].keys().isdisjoint(station_codes):
        return []
    context, directory = ledger.manifest(CONTEXT), ledger.manifest(DATASET)
    source_years = _source_years(directory, context)
    periods = source_years[-years:]
    radius = context.get("radiusM")
    if type(radius) is not int or radius <= 0:
        raise ValueError("Invalid nearby-station distance")

    series, details, shards = [], [], {}
    for request in stations:
        station_code = request["stationCode"]
        if station_code not in local["profiles"]:
            continue
        profile = local["profiles"][station_code]
        if not isinstance(profile, dict):
            raise ValueError(f"Invalid local S12 station profile: {station_code}")
        if (profile.get("stationName"), profile.get("operator")) != (request["station"], request["operator"]):
            continue
        if station_code[:4] not in shards:
            shards[station_code[:4]] = _shard(ledger, directory, station_code)
        official = shards[station_code[:4]].get(station_code)
        if (not isinstance(official, dict) or official.get("stationCode") != station_code
                or {key: value for key, value in official.items() if key != "stationCode"} != profile
                or not isinstance(profile.get("groupCode"), str) or not STATION_CODE.fullmatch(profile["groupCode"])
                or not isinstance(profile.get("line"), str) or not profile["line"].strip()):
            raise ValueError(f"Local and directory S12 station profiles disagree: {station_code}")
        by_year = _annual(profile, source_years)
        latest = next((year for year in reversed(periods) if by_year[year] is not None), None)
        if latest is None:
            continue
        label = f"{request['station']}駅（{request['operator']}・{profile['line']}）"
        series.append({"label": label, "values": [by_year[year] for year in periods]})
        details.append(f"{label}は{latest}年度に{by_year[latest]:,}人/日")
    if not series:
        return []

    sources = [directory.get("source"), directory.get("archiveSource")]
    if any(not isinstance(url, str) or urlsplit(url).scheme != "https" or not urlsplit(url).hostname for url in sources):
        raise ValueError("Missing S12 source or archive link")
    credit = directory.get("credit")
    if not isinstance(credit, str) or not credit.strip():
        raise ValueError("Missing S12 source credit")
    method = (
        f"市区町村コード{code}の地価公示地点から駅の線形まで直線{radius:,}m以内に掲載された近傍駅。"
        "国土数値情報の駅コード・事業者・路線が一致する年度別の代表行を使用。"
    )
    caution = (
        "集計方法は鉄道事業者や年度によって異なる。非公表、重複、合算や推計等の原表注記、確認を要する0の値は空欄。"
        "乗降は延べ人数。周辺店舗の来店者数や沿線人口の把握には、各指標の資料が必要。"
    )
    return [{
        "id": "passengers", "title": "近傍駅の1日当たり乗降客数", "dataset": DATASET, "unit": UNIT,
        "periodKind": "fiscal_year", "periods": [str(year) for year in periods], "series": series,
        "summary": f"{'。'.join(details)}。", "method": method, "caution": caution, "sources": sources, "credit": credit,
    }]
