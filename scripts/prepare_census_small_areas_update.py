#!/usr/bin/env python3
"""Check and stage corrected 2025 census small-area CSVs for human review."""

import argparse
from collections import defaultdict
from csv import Error as CSVError
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile
from subprocess import CalledProcessError
from time import sleep
from urllib.error import URLError

from check_census_small_areas_catalog import JST, check_catalog
from prepare_housing_starts_update import REPO, make_patch
from publish_census_small_areas import (
    ESTAT, MAX_SOURCE_BYTES, PUBLISHED, RAW, build_release, download_source, read_areas,
    read_manifest, read_source, verify_worker_sizes,
)
from publish_retail_rent import flat_files, verify_flat
from source_update_errors import LocalUpdateError, ManualReview, RetrySource, fail, source_transport, validate_source


ARCHIVE = RAW.relative_to(REPO)
PUBLIC = PUBLISHED.relative_to(REPO)


def check(raw, *, observe=check_catalog):
    report = observe(read_manifest(raw)["archives"])
    if report["needsReview"]:
        raise ManualReview(f"Cannot verify the census listing: {json.dumps(report['issues'], ensure_ascii=False)}")
    # The checker sorts changes by prefecture. Only changed records identify the proposed revision.
    candidates = [[change["prefectureCode"], change["listed"][0]] for change in report["changes"]]
    digest = sha256(json.dumps(candidates, sort_keys=True).encode()).hexdigest()
    return {**report, "revision": f"census-small-areas-2025-{digest}"}


def area_structure(areas):
    return {
        code: (area["areaName"], {
            row["townCode"]: (row["level"], row["townName"], row["azaName"]) for row in area["rows"]
        })
        for code, area in areas.items()
    }


def verify_counts(areas):
    def check_totals(rollup, parts):
        # Verify additivity only when the source publishes every value as a number.
        for measure in ("population", "households"):
            values = [row[measure] for row in parts]
            total = rollup[measure]
            if isinstance(total, int) and all(isinstance(value, int) for value in values) and sum(values) != total:
                raise ValueError(f"Inconsistent {measure} for {rollup['townCode']}")

    for code, area in areas.items():
        rows = area["rows"]
        parts = defaultdict(list)
        try:
            for row in rows:
                population, households = row["population"], row["households"]
                if isinstance(population, int) and isinstance(households, int) and households > population:
                    raise ValueError(f"More households than people at {row['townCode']}")
                if row["level"] == 4:
                    parts[row["townCode"][:4]].append(row)
            check_totals(rows[0], [row for row in rows if row["level"] in (2, 3)])
            for row in rows:
                if row["townCode"] in parts:
                    check_totals(row, parts[row["townCode"]])
        except ValueError as error:
            raise ManualReview(f"{code}: {error}") from error


def stage_archive(source, staged, entry, data):
    """Use an existing immutable copy when possible and only stage new content."""
    digest = sha256(data).hexdigest()
    if digest == entry["sha256"]:
        return None
    code = entry["prefecture_code"]
    filename = f"2025-{code}.csv"
    revision = f"revisions/{code}/{digest}/{filename}"
    if (source / filename).read_bytes() == data:
        revision = filename
    target = staged / revision
    target.parent.mkdir(parents=True, exist_ok=True)
    original = source / revision
    if original.exists() and original.read_bytes() != data:
        raise LocalUpdateError(f"Immutable census archive failed verification: {revision}")
    target.write_bytes(data)
    entry.update(file=revision, size_bytes=len(data), sha256=digest, retrieved_date=datetime.now(JST).date().isoformat())
    return None if original.exists() else ARCHIVE / revision


def prepare(repo, stage, plan, *, observe=check_catalog, fetch=download_source, pause=sleep):
    source = repo / ARCHIVE
    if check(source, observe=observe) != plan:
        raise RetrySource("The census listing changed before collection")
    if not plan["changes"]:
        return []
    verify_flat(repo / PUBLIC, *build_release(source))

    manifest = read_manifest(source)
    entries = {entry["prefecture_code"]: entry for entry in manifest["archives"]}
    staged = stage / ARCHIVE
    for entry in entries.values():
        target = staged / entry["file"]
        target.parent.mkdir(parents=True, exist_ok=True)
        copyfile(source / entry["file"], target)

    outputs = [ARCHIVE / "manifest.json"]
    for index, change in enumerate(plan["changes"]):
        if index:
            pause(0.6)
        code = change["prefectureCode"]
        entry = entries[code]
        prior = read_areas(read_source(source, entry), entry)
        candidate, = change["listed"]
        identifier = candidate["statisticalTableId"]
        entry.update(
            statistical_table_id=identifier, catalog_release_or_updated_date=candidate["publishedOrUpdated"],
            catalog_file_id=candidate["fileId"], catalog_release_count=candidate["releaseCount"],
            catalog_url=f"{ESTAT}files?stat_infid={identifier}",
            source_url=f"{ESTAT}file-download?statInfId={identifier}&fileKind=1",
        )
        with validate_source(URLError, CSVError), source_transport():
            data = fetch(entry)
            if not 0 < len(data) <= MAX_SOURCE_BYTES:
                raise ManualReview(f"{code}: unexpected census CSV size")
            updated = read_areas(data, entry)
            if area_structure(prior) != area_structure(updated):
                raise ManualReview(f"{code}: census area codes, names, or hierarchy changed")
            verify_counts(updated)
        if path := stage_archive(source, staged, entry, data):
            outputs.append(path)
    if check(source, observe=observe) != plan:
        raise RetrySource("The census listing changed during collection")

    (staged / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with validate_source(CSVError):
        candidate = build_release(staged)
        verify_worker_sizes(*candidate)
    for relative, data in flat_files(*candidate).items():
        path = PUBLIC / relative
        if (repo / path).read_bytes() != data:
            target = stage / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            outputs.append(path)
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true")
    action.add_argument("--plan", type=Path)
    parser.add_argument("--patch", type=Path)
    parser.add_argument("--expected-revision")
    args = parser.parse_args()
    try:
        if args.check:
            print(json.dumps(check(RAW), ensure_ascii=False))
        else:
            plan = json.loads(args.plan.read_bytes())
            if args.patch is None or args.expected_revision != plan["revision"]:
                raise ValueError("Provide a patch path and the expected census revision")
            make_patch(REPO, plan, args.patch, prepare_source=prepare)
    except (OSError, KeyError, TypeError, ValueError, CSVError, CalledProcessError) as error:
        fail(parser, error)


if __name__ == "__main__":
    main()
