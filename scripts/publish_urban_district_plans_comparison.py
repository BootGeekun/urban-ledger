#!/usr/bin/env python3
"""Compare the retained district-plan surveys without changing the current publication."""

import argparse
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from publish_land_prices import package_area_release
from publish_retail_rent import verify_flat, write_flat
from publish_urban_district_plans import AS_OF, DATA, RAW, REGISTRY, read_edition, survey


DATASET = "urban-district-plans-comparison"
PREVIOUS_AS_OF = "2024-03-31"
PUBLISHED = DATA / "published" / DATASET
COMPARE_FIELDS = ("areaHa", "goal", "decisionDateText", "buildingMatters")


def districts(raw_rows, areas):
    by_source_row = {}
    for code, area in areas.items():
        for row in area["rows"]:
            number = row["sourceRow"]
            _, codes = by_source_row.setdefault(number, (row, []))
            codes.append(code)

    result = {}
    for number, (row, codes) in by_source_row.items():
        raw = raw_rows[number - 1]
        key = (raw[4], raw[6], raw[8], tuple(sorted(codes)))
        if key in result:
            raise ValueError(f"Ambiguous original district-plan identity in row {number}")
        result[key] = row
    return result


def compare(old_districts, current_districts, old_rows):
    areas = defaultdict(lambda: {"rows": [], "previousOnly": []})
    matched = old_districts.keys() & current_districts.keys()
    previous_only = old_districts.keys() - current_districts.keys()
    current_only = current_districts.keys() - old_districts.keys()
    changed = previous_details_missing = 0
    for key in sorted(matched, key=lambda key: current_districts[key]["sourceRow"]):
        previous, current = old_districts[key], current_districts[key]
        fields = {field: previous[field] for field in COMPARE_FIELDS if previous[field] != current[field]}
        if not fields:
            continue
        changed += 1
        old_raw = old_rows[previous["sourceRow"] - 1]
        comparison = {"sourceRow": previous["sourceRow"], "fields": fields}
        if old_raw[10:13] == (0, 0, 0) and not any(previous[field] for field in COMPARE_FIELDS[1:]):
            comparison["detailsMissing"] = True
            previous_details_missing += 1
        for code in key[3]:
            areas[code]["rows"].append({"sourceRow": current["sourceRow"], "previous": comparison})
    for key in sorted(previous_only, key=lambda key: old_districts[key]["sourceRow"]):
        for code in key[3]:
            areas[code]["previousOnly"].append(old_districts[key])
    return areas, {
        "previousDistrictCount": len(old_districts), "districtCount": len(current_districts),
        "matchedDistrictCount": len(matched), "changedDistrictCount": changed,
        "previousOnlyDistrictCount": len(previous_only), "currentOnlyDistrictCount": len(current_only),
        "previousDetailsMissingCount": previous_details_missing, "publishedAreaCount": len(areas),
    }


@dataclass(frozen=True)
class SurveyPair:
    """Preserve the original identities for reviewers, outside published area files."""

    previous: dict
    current: dict
    current_release: tuple
    comparison_release: tuple


def build_pair(raw_dir=RAW, registry_dir=REGISTRY):
    current, current_raw = read_edition(raw_dir)
    previous, previous_raw = read_edition(raw_dir.parent / PREVIOUS_AS_OF, PREVIOUS_AS_OF)
    corrected_on = previous.get("correctedOn")
    if corrected_on is not None and (date.fromisoformat(corrected_on).isoformat() != corrected_on
                                     or corrected_on < PREVIOUS_AS_OF):
        raise ValueError("Invalid official correction date for the previous edition")
    current_index, current_areas = survey(current, current_raw, registry_dir)
    current_release = package_area_release(current_index, current_areas)
    current_manifest = current_release[0]
    previous_index, previous_areas = survey(previous, previous_raw, registry_dir, allow_empty_dates=True)
    old = districts(previous_raw, previous_areas)
    new = districts(current_raw, current_areas)
    areas, counts = compare(old, new, previous_raw)
    if (counts["previousDistrictCount"] != previous_index["counts"]["districtCount"]
            or counts["districtCount"] != current_manifest["counts"]["districtCount"]):
        raise ValueError("Regionally indexed districts differ from the official edition totals")
    manifest = {
        "dataset": DATASET, "schemaVersion": 1, "asOf": AS_OF,
        "districtPlansVersion": current_manifest["version"],
        "previousEdition": {
            **{key: previous[key] for key in ("asOf", "table", "source", "archiveSource", "archiveBytes",
                                             "archiveSha256", "worksheet", "terms", "license", "credit")},
            "correctedOn": corrected_on,
        },
        "counts": counts,
        "sourceNotes": [
            "両版の都道府県・都市名・地区名の原文と対象地域コードが一致し、各版で候補が1行の地区を照合します。",
            "比較するのは調査基準日の異なる公表原表の記載です。調査基準日は公表・訂正の日付とは異なります。",
            "旧版の面積欄がすべて0でねらい・建築物等に関する事項・決定年月日が空欄の場合は、比較対象欄に旧版の明細記載がない形として示します。原表の0と空欄は保持します。",
            "旧版にのみ照合できた行は、旧版の地区名と原表位置を保持します。地区名の変更や廃止の判定は行いません。",
        ],
    }
    comparison = package_area_release(
        manifest, {code: {"areaCode": code, **area} for code, area in sorted(areas.items())}
    )
    return SurveyPair(old, new, current_release, comparison)


def build_release(raw_dir=RAW, registry_dir=REGISTRY):
    return build_pair(raw_dir, registry_dir).comparison_release


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW, help="Directory of the current accepted survey")
    parser.add_argument("--registry", type=Path, default=REGISTRY)
    parser.add_argument("--output", type=Path, default=PUBLISHED)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    try:
        result = build_release(args.raw, args.registry)
        (verify_flat if args.verify else write_flat)(args.output, *result)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
    print(f"{AS_OF}: {result[0]['counts']['changedDistrictCount']} changed rows in {len(result[1])} comparison areas")


if __name__ == "__main__":
    main()
