"""Prepare private leads from one adopted MLIT survey pair. No inference about construction progress."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import publish_urban_district_plans as plans
import publish_urban_district_plans_comparison as comparison
import publish_urban_redevelopment as redevelopment
from publish_retail_rent import verify_flat

from .projects import ROOT, private_location


STATUSES = ("fields_changed", "previous_details_missing", "previous_only", "current_only")


def _edition(meta):
    return {key: meta.get(key) for key in
            ("asOf", "correctedOn", "source", "archiveSource", "archiveSha256", "worksheet")}


def _delta(row, previous):
    return {
        "currentRow": row["sourceRow"], "previousRow": previous["sourceRow"],
        "status": "previous_details_missing" if previous.get("detailsMissing") else "fields_changed",
        "changes": {key: {"before": value, "after": row[key]} for key, value in previous["fields"].items()},
    }


def _redevelopment(data, registry):
    folder = data / "raw" / redevelopment.DATASET / redevelopment.AS_OF
    release = redevelopment.build_release(folder, registry)
    meta, payloads = release
    verify_flat(data / "published" / redevelopment.DATASET, *release)
    # The national file counts a joint project once. The publisher already excludes ambiguous matches.
    rows = json.loads(payloads[redevelopment.NATIONAL])["rows"]
    keys = ("sourcePrefecture", "sourceCity", "areaCodes", "type", "name", "initialDecision")
    candidates = [
        {**{key: row[key] for key in keys}, **_delta(row, row["previous"])}
        for row in rows if "previous" in row
    ]
    checks = meta["comparison"]
    if (len(candidates) != checks["changedDistrictCount"]
            or len({code for row in candidates for code in row["areaCodes"]}) != checks["changedAreaCount"]):
        raise ValueError("Redevelopment review rows differ from the national comparison")
    return meta, meta, candidates


def _plan_rows(pair):
    # The comparison is filed by area, but its sourceRow is unique only within the current workbook.
    by_row = {}
    for body in pair.comparison_release[1].values():
        for item in json.loads(body)["rows"]:
            number, previous = item["sourceRow"], item["previous"]
            if by_row.setdefault(number, previous) != previous:
                raise ValueError("Conflicting previous values for a jointly listed district")
    for key in sorted(pair.previous.keys() | pair.current.keys()):
        prefecture, city, name, codes = key
        identity = {"sourcePrefecture": prefecture, "sourceCity": city, "name": name, "areaCodes": list(codes)}
        before, now = pair.previous.get(key), pair.current.get(key)
        if before is None or now is None:
            yield {
                **identity, "status": "previous_only" if now is None else "current_only",
                "previousRow": before["sourceRow"] if before else None,
                "currentRow": now["sourceRow"] if now else None,
                "changes": {},
            }
            continue
        previous = by_row.pop(now["sourceRow"], None)
        if previous is not None:
            if (previous["sourceRow"] != before["sourceRow"]
                    or previous["fields"] != {k: before[k] for k in comparison.COMPARE_FIELDS if now[k] != before[k]}):
                raise ValueError("District-plan comparison does not reference the same source identity")
            yield {**identity, **_delta(now, previous)}
    if by_row:
        raise ValueError("Unresolved district-plan comparison row")


def _district_plans(data, registry):
    folder = data / "raw" / plans.DATASET / plans.AS_OF
    pair = comparison.build_pair(folder, registry)
    verify_flat(data / "published" / plans.DATASET, *pair.current_release)
    verify_flat(data / "published" / comparison.DATASET, *pair.comparison_release)
    meta, diff = pair.current_release[0], pair.comparison_release[0]
    if diff["districtPlansVersion"] != meta["version"] or diff["asOf"] != meta["asOf"]:
        raise ValueError("Inconsistent district-plan editions")
    candidates = list(_plan_rows(pair))
    totals = Counter(row["status"] for row in candidates)
    counts = diff["counts"]
    if (totals["previous_only"] != counts["previousOnlyDistrictCount"]
            or totals["current_only"] != counts["currentOnlyDistrictCount"]
            or totals["previous_details_missing"] != counts["previousDetailsMissingCount"]
            or totals["fields_changed"] + totals["previous_details_missing"] != counts["changedDistrictCount"]):
        raise ValueError("District review rows differ from the nationwide comparison")
    return meta, diff, candidates


SOURCES = {redevelopment.DATASET: _redevelopment, plans.DATASET: _district_plans}


def collect(root, dataset):
    if dataset not in SOURCES:
        raise ValueError("Unsupported planning survey")
    data = root / "data"
    meta, diff, rows = SOURCES[dataset](data, data / "raw" / "resident-registry")
    counts = Counter(row["status"] for row in rows)
    return {
        "schemaVersion": 1, "visibility": "private_review", "kind": "survey_review_candidates",
        "dataset": dataset,
        "source": {
            "current": _edition(meta), "previous": _edition(diff["previousEdition"]),
            "version": meta["version"], "comparisonVersion": diff["version"],
            "credit": meta["credit"], "license": meta["license"],
        },
        "summary": {
            "candidateCount": len(rows), "byStatus": {name: counts[name] for name in STATUSES},
            "prefectureCount": len({row["sourcePrefecture"] for row in rows}),
            "areaCount": len({code for row in rows for code in row["areaCodes"]}),
        },
        "notes": [
            "調査表の記載を読み直すための候補。最新の事業状況や建築制限は自治体・事業者の資料で確認する。",
            "片方の版だけで照合した行や旧明細のない行から、新規決定・廃止・面積の増減を推定しない。",
            "事業・地区計画・民間認定の間では件数を足さず、同一性や関連性を別に確かめる。",
            *meta["sourceNotes"], *(diff["sourceNotes"] if dataset == plans.DATASET else []),
        ],
        "candidates": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, default=ROOT)
    parser.add_argument("--dataset", choices=sorted(SOURCES), required=True)
    parser.add_argument("--out", type=Path, required=True, help="New private JSON file outside a checkout or public build")
    args = parser.parse_args(argv)
    try:
        private_location(args.out, args.ledger)
        if args.out.suffix != ".json" or args.out.exists() or args.out.is_symlink():
            raise ValueError("A new private .json path is required")
        result = collect(args.ledger, args.dataset)
        args.out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with NamedTemporaryFile(dir=args.out.parent, mode="w", encoding="utf-8") as tmp:
            json.dump(result, tmp, ensure_ascii=False, indent=2)
            tmp.write("\n")
            tmp.flush()
            os.link(tmp.name, args.out)
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(f"Prepared {len(result['candidates'])} private survey leads")


if __name__ == "__main__":
    main()
