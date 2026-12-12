#!/usr/bin/env python3
"""Verify comparable 2025 Census publications and Table 7-1 confidentiality links."""

import argparse
import json
from pathlib import Path
import re


PUBLISHED = Path(__file__).resolve().parents[1] / "data" / "published"
AS_OF = "2025-10-01"
TENURE_FIELDS = [
    "townCode", "level", "townName", "azaName", "housedHouseholds", "privateRenterHouseholds",
    "confidentiality", "mergedInto", "includes",
]


def read_manifest(directory, table_field, table):
    manifest = json.loads((directory / "current.json").read_bytes())
    if (manifest["dataset"], manifest["schemaVersion"], manifest[table_field]) != (directory.name, 1, table):
        raise ValueError(f"{directory}: unexpected Census publication")
    return manifest


def read_area(directory, code):
    if not re.fullmatch(r"[0-9]{5}", code):
        raise ValueError(f"{directory}: invalid area code {code!r}")
    area = json.loads((directory / "areas" / f"{code}.json").read_bytes())
    if area["areaCode"] != code:
        raise ValueError(f"{directory}: expected area code {code}, got {area['areaCode']}")
    return area


def verify_boundary_totals(boundary_dir, boundary, small_dir, small):
    fields = boundary["rowFields"]
    level = fields.index("sourceLevel")
    population = fields.index("population2025")
    households = fields.index("households2025")
    totals = {}
    for shard in sorted(boundary["areas"]):
        for code, row in read_area(boundary_dir, shard)["rows"].items():
            # The original Table 1-2 has individual wards in place of the designated-city totals.
            if row[level] not in {"0", "2", "3"}:
                continue
            if code in totals:
                raise ValueError(f"Table 1-1: duplicate municipality or ward {code}")
            totals[code] = row[population], row[households]

    codes = set(small["areas"])
    if not codes and not totals:
        raise ValueError("Tables 1-1 and 1-2 have no comparable municipality and ward totals")
    if codes != totals.keys():
        raise ValueError(
            f"Municipality and ward coverage differs. Table 1-2 missing {sorted(totals.keys() - codes)}. "
            f"Table 1-1 missing {sorted(codes - totals.keys())}."
        )
    for code in sorted(codes):
        area = read_area(small_dir, code)
        rows = [row for row in area["rows"] if row["level"] == 1]
        if area["asOf"] != AS_OF or len(rows) != 1 or rows[0]["townCode"] != "-":
            raise ValueError(f"Table 1-2 {code}: expected one {AS_OF} municipality or ward total")
        for field, expected in zip(("population", "households"), totals[code]):
            actual = rows[0][field]
            if type(actual) is not int or type(expected) is not int or actual != expected:
                raise ValueError(f"{code}: {field} differs (Table 1-1 {expected}, Table 1-2 {actual})")
    return len(codes)


def verify_tenure_area(area):
    """Check source merge links and count rows with a private-renter share for their own geography."""
    rows = {row[0]: row for row in area["rows"]}
    if len(rows) != len(area["rows"]):
        raise ValueError(f"Table 7-1 {area['areaCode']}: duplicate town code")

    merged_into = {}
    included_by = {}
    affected_parents = set()
    eligible = set()
    for code, level, _, _, housed, renters, flag, target, includes in rows.values():
        label = f"Table 7-1 {area['areaCode']}/{code}"
        if flag == "秘匿地域" and target and not includes and target != code:
            merged_into[code] = target
            if code[:4] != target[:4]:
                # A transfer across town boundaries can change a subtotal without a flag on it.
                if level == 4:
                    affected_parents.add(code[:4])
                if target in rows and rows[target][1] == 4:
                    affected_parents.add(target[:4])
        elif flag == "合算地域あり" and includes and not target:
            for source in includes.split(";"):
                if source in included_by:
                    raise ValueError(f"{label}: repeated merge source {source}")
                included_by[source] = code
        elif flag or target or includes:
            raise ValueError(f"{label}: inconsistent confidentiality and merge fields")

        for value in (housed, renters):
            if not ((type(value) is int and value >= 0) or value in ("-", "X")):
                raise ValueError(f"{label}: invalid count or confidential marker {value!r}")
        if type(housed) is int and type(renters) is int:
            if renters > housed:
                raise ValueError(f"{label}: private renter households exceed households living in housing")
            if housed > 0 and not flag:
                eligible.add(code)

    if merged_into != included_by:
        codes = merged_into.keys() | included_by.keys()
        code = next(code for code in sorted(codes) if merged_into.get(code) != included_by.get(code))
        raise ValueError(f"Table 7-1 {area['areaCode']}/{code}: merge links are not reciprocal")
    return len(eligible - affected_parents)


def verify(published):
    boundary_dir = published / "census-boundary-totals"
    small_dir = published / "census-small-areas"
    tenure_dir = published / "census-rental-tenure"
    boundary = read_manifest(boundary_dir, "table", "1-1")
    small = read_manifest(small_dir, "tableNumber", "1-2")
    tenure = read_manifest(tenure_dir, "tableNumber", "7-1")
    if (boundary["boundaryAsOf"] != AS_OF or AS_OF not in boundary["referenceDates"]
            or small["asOf"] != AS_OF or small["year"] != 2025):
        raise ValueError(f"Tables 1-1 and 1-2 must share the {AS_OF} reference date and boundaries")
    if (tenure["asOf"] != AS_OF or tenure["year"] != 2025 or tenure["edition"] != "不詳補完値"
            or tenure["rowFields"] != TENURE_FIELDS):
        raise ValueError(f"Table 7-1 must use the {AS_OF} edition and expected count and confidentiality fields")

    compared = verify_boundary_totals(boundary_dir, boundary, small_dir, small)
    # Tenure counts cover general households living in housing and may include merged geography.
    # Only the same-row Table 7-1 counts are inputs to the private-renter share.
    eligible = sum(verify_tenure_area(read_area(tenure_dir, code)) for code in sorted(tenure["areas"]))
    return compared, eligible


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--published", type=Path, default=PUBLISHED, help="Root of the retained published datasets")
    args = parser.parse_args()
    try:
        compared, eligible = verify(args.published)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")
    print(f"{AS_OF}: Tables 1-1 and 1-2 agree for {compared:,} municipalities and wards. "
          f"Table 7-1 confidentiality links verified, with {eligible:,} rows eligible for an area-specific share.")


if __name__ == "__main__":
    main()
