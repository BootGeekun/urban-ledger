#!/usr/bin/env python3
"""Publish the S12 station-name index and station-code series shards."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from publish_retail_rent import json_bytes
from publish_station_passengers import DATA, DATASET, IDENTITY, LICENSE, coverage, read_station_features, station_observation


PUBLISHED = Path("data/published/station-directory")
MAX_PAYLOAD = 512 * 1024
LABEL_FIELDS = {"names": "stationName", "operators": "operator", "lines": "line"}


def search_index(profiles):
    labels = {key: sorted({profile[field] for profile in profiles.values()})
              for key, field in LABEL_FIELDS.items()}
    labels["statuses"] = sorted({profile["annual"][-1]["missingReason"] or "published"
                                 for profile in profiles.values()})
    indexes = {key: {label: i for i, label in enumerate(values)} for key, values in labels.items()}
    return {**labels, "stations": [
        [int(code), indexes["names"][profile["stationName"]], int(profile["groupCode"]),
         indexes["operators"][profile["operator"]], indexes["lines"][profile["line"]],
         indexes["statuses"][profile["annual"][-1]["missingReason"] or "published"]]
        for code, profile in profiles.items()
    ]}


def build_release(raw_dir, *, station=None, features=None):
    if station is None:
        station = json.loads((raw_dir / "manifest.json").read_bytes())
    if features is None:
        features = read_station_features(raw_dir, station)
    if station["license"] != LICENSE or station["unit"] != "人/日":
        raise ValueError("The station directory requires the reviewed S12 terms and unit")
    rows = [feature["properties"] for feature in features]
    original_coverage = coverage(rows)
    if original_coverage != station["archiveCoverage"]:
        raise ValueError("S12 archive coverage differs from its pinned source manifest")

    years = station["years"]
    by_code = defaultdict(list)
    uncoded_current = uncoded_ever = 0
    for row in rows:
        code = row[IDENTITY["stationCode"]]
        if code is None:
            annual = [station_observation([row], year) for year in years]
            uncoded_current += annual[-1]["passengersPerDay"] is not None
            uncoded_ever += any(record["passengersPerDay"] is not None for record in annual)
        else:
            by_code[code].append(row)

    profiles = {}
    shards = defaultdict(dict)
    current_status = Counter()
    ever_published = 0
    for code, members in sorted(by_code.items()):
        identity = {key: members[0][field] for key, field in IDENTITY.items()}
        if (not all(isinstance(value, str) and value.strip() for value in identity.values())
                or any(member[field] != identity[key] for member in members for key, field in IDENTITY.items())):
            raise ValueError(f"{code}: incomplete or conflicting S12 station identity")
        annual = [station_observation(members, year) for year in years]
        current_status[annual[-1]["missingReason"] or "published"] += 1
        ever_published += any(record["passengersPerDay"] is not None for record in annual)
        profile = {**identity, "annual": annual}
        profiles[code] = profile
        shards[code[:4]][code] = profile

    files = {}

    def add_file(path, value):
        raw = json_bytes(value)
        if len(raw) > MAX_PAYLOAD:
            raise ValueError(f"S12 station directory payload exceeds 512 KiB: {path}")
        files[Path(path)] = raw
        return {"path": path, "sha256": sha256(raw).hexdigest()}

    manifest = {
        "dataset": "station-directory", "schemaVersion": 1, "through": years[-1],
        **{key: station[key] for key in ("unit", "years", "source", "archiveSource", "archiveSha256",
                                         "specification", "license", "credit")},
        "index": add_file("index.json", search_index(profiles)),
        "shards": {prefix: add_file(f"shards/{prefix}.json", shard) for prefix, shard in shards.items()},
        "verification": {
            **original_coverage,
            "uncodedCurrentPublishedFeatureCount": uncoded_current,
            "uncodedEverPublishedFeatureCount": uncoded_ever,
            "currentStatusCounts": dict(current_status),
            "everPublishedSeriesCount": ever_published,
        },
        "methods": {
            "scope": "原本に駅コードがある系列を収録。駅コードのない地物は対象外。駅コードは版ごとに使用。",
            "identity": "駅名・事業者・路線・グループは原本の表記とコード。グループ内の乗降客数は合算しない。",
            "annual": "同一駅コードの年度ごとに代表行を確認。公表の0と欠測を区別し、データなし、非公開、駅なし、他路線計上などの区分と原表備考を保持。",
            "unit": "鉄道事業者の原典に基づく1日当たりの乗降客数。算出基準は事業者により異なる。",
        },
    }
    manifest["version"] = sha256(json_bytes(manifest)).hexdigest()
    add_file("current.json", manifest)
    return files


def write_release(target, files):
    for path, data in files.items():
        actual = target / path
        actual.parent.mkdir(parents=True, exist_ok=True)
        actual.write_bytes(data)
    for obsolete in (target / "shards").glob("[0-9][0-9][0-9][0-9].json"):
        if obsolete.relative_to(target) not in files:
            obsolete.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=DATA / "raw" / DATASET)
    parser.add_argument("--output", type=Path, default=DATA.parent / PUBLISHED)
    args = parser.parse_args()
    files = build_release(args.raw)
    write_release(args.output, files)
    manifest = json.loads(files[Path("current.json")])
    print(f"FY{manifest['through']}: {manifest['verification']['stationCodeCount']} station codes "
          f"in {len(manifest['shards'])} shards (version {manifest['version']})")


if __name__ == "__main__":
    main()
