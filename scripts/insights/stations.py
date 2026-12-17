"""Examples of S12 series close to named residential land-price survey sites."""

from collections import Counter, defaultdict
from datetime import date
import re
import unicodedata
from weakref import WeakKeyDictionary

from .inputs import read_checked
from .model import Analysis


CONTEXT = "land-station-context"
DIRECTORY = "station-directory"
LAND = "land-points"
IDENTITY_FIELDS = ("stationName", "operator", "line", "groupCode")
# Each retained input view can have a different published terminal year.
_ELIGIBLE = WeakKeyDictionary()


def _published(record):
    return (record["duplicateCode"] == record["availabilityCode"] == 1
            and record["missingReason"] is None and record["note"] is None
            and type(record["passengersPerDay"]) is int and record["passengersPerDay"] > 0)


def _eligible_directory(ledger, manifest, years):
    if ledger in _ELIGIBLE:
        return _ELIGIBLE[ledger]

    public_by_group = Counter()
    candidates = {}
    for prefix, shard in manifest["shards"].items():
        path = f"shards/{prefix}.json"
        if (not re.fullmatch(r"[0-9]{4}", prefix) or shard["path"] != path
                or not re.fullmatch(r"[0-9a-f]{64}", shard["sha256"])):
            raise ValueError(f"Invalid station shard: {prefix}")
        series = read_checked(ledger.root / DIRECTORY / path, shard["sha256"])
        for code, profile in series.items():
            group = profile.get("groupCode", "")
            if (not re.fullmatch(rf"{prefix}[0-9]{{2}}", code) or profile.get("stationCode") != code
                    or not re.fullmatch(r"[0-9]{6}", group)
                    or any(not isinstance(profile.get(key), str) or not profile[key].strip()
                           for key in IDENTITY_FIELDS)):
                raise ValueError(f"Invalid station series identity: {code}")
            records = [row for row in profile["annual"] if row["year"] in years]
            if [row["year"] for row in records] != years:
                raise ValueError(f"Missing or repeated station reporting years: {code}")
            if any(row["passengersPerDay"] is not None for row in records):
                public_by_group[group] += 1
            if not all(_published(row) for row in records):
                continue
            counts = [row["passengersPerDay"] for row in records]
            # A discontinuity of 30% or more in either pair needs a source review.
            if all(10 * abs(after - before) < 3 * before for before, after in zip(counts, counts[1:])):
                candidates[code] = profile, counts[-2:]

    eligible = {code: item for code, item in candidates.items() if public_by_group[item[0]["groupCode"]] == 1}
    _ELIGIBLE[ledger] = eligible
    return eligible


def _name(value):
    return "".join(unicodedata.normalize("NFKC", value or "").split())


def _local_candidates(a, context, land, eligible):
    points = {(row["useCode"], row["pointNumber"]): row for row in land["points"]}
    if (context["areaCode"] != a.code or land["areaCode"] != a.code or len(points) != len(land["points"])
            or context["points"].keys() != {f"{use}-{number}" for use, number in points}):
        raise ValueError(f"Mismatched land and station point inventory: {a.code}")

    distances = defaultdict(list)
    for (use, number), point in points.items():
        if use != "000" or type(point["roadDistanceM"]) is not int or not 0 <= point["roadDistanceM"] <= 1000:
            continue
        name = _name(point["nearestTransport"])
        encountered = set()
        for candidate in context["points"][f"{use}-{number}"]["candidates"]:
            code = candidate["stationCode"]
            if code in encountered:
                raise ValueError(f"Duplicate station candidate: {a.code} {use}-{number} {code}")
            encountered.add(code)
            if code not in eligible:
                continue
            distance = candidate["straightLineDistanceM"]
            if type(distance) is not int or distance < 0:
                raise ValueError(f"Invalid station distance: {a.code} {code}")
            if distance > 800:
                continue
            profile, _ = eligible[code]
            expected = {field: profile[field] for field in (*IDENTITY_FIELDS, "annual")}
            if context["profiles"].get(code) != expected:
                raise ValueError(f"Land context and station series disagree: {a.code} {code}")
            if _name(profile["stationName"]) == name:
                distances[code].append(distance)
    return [(code, spans) for code, spans in distances.items() if len(spans) >= 2]


def add_nearby_station(a: Analysis):
    context = a.ledger.area(CONTEXT, a.code)
    if context is None:
        return
    land = a.ledger.area(LAND, a.code)
    headers = a.ledger.manifest(CONTEXT)
    land_header = a.ledger.manifest(LAND)
    directory = a.ledger.manifest(DIRECTORY)
    if (land is None or context["areaCode"] != a.code or land["asOf"] != headers["landAsOf"]
            or land_header["asOf"] != headers["landAsOf"] or land_header["version"] != headers["landPointsVersion"]
            or headers["archiveSha256"] != directory["archiveSha256"]
            or headers["through"] != directory["through"] or headers["years"] != directory["years"]
            or headers["unit"] != directory["unit"] or directory["unit"] != "人/日"):
        raise ValueError(f"Mismatched land and station editions: {a.code}")
    end = directory["through"]
    years = [end - 2, end - 1, end]
    if directory["years"][-3:] != years:
        return

    eligible = _eligible_directory(a.ledger, directory, years)
    candidates = _local_candidates(a, context, land, eligible)
    if not candidates:
        return
    # Rank by site support and distance, independent of the passenger change.
    code, distances = min(candidates, key=lambda item: (-len(item[1]), min(item[1]), item[0]))
    profile, (before, after) = eligible[code]
    year = date.fromisoformat(headers["landAsOf"]).year
    name = profile["stationName"]
    a.add(f"station_nearby_{code}", CONTEXT, f"{end - 1}/{end}",
          f"{year}年の地価公示で、{a.name}の住宅地の標準地{len(distances)}地点では、最寄りの交通施設名が「{name}」と一致し、"
          f"駅を表す線まで直線800m以内でした（最短約{min(distances)}m）。"
          f"{profile['operator']}・{profile['line']}の「{name}」（原表表記）の1日当たり乗降客数は、"
          f"{end - 1}年度{before:,}人、{end}年度{after:,}人です。",
          {"before": before, "after": after, "delta": after - before}, "人/日",
          sources=[headers["landSource"], directory["source"], directory["archiveSource"]],
          station={key: profile[key] for key in ("stationCode", "stationName", "operator", "line")})
