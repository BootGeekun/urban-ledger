"""Prepare a review patch for changed e-Stat resident age workbooks."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
from subprocess import CalledProcessError
from xml.etree import ElementTree
from zipfile import BadZipFile

from check_resident_ages_update import DATASET, OBSERVATION, TITLE, check, from_listing
from check_resident_registry_update import ESTAT, revision_for
from prepare_housing_starts_update import MAX_WORKBOOK_BYTES, XLS_MAGIC, download, make_patch
from prepare_resident_registry_update import REPO, read_json, stage_outputs
from publish_retail_rent import json_bytes
from source_update_errors import LocalUpdateError, RetrySource, TRANSPORT_ERRORS, fail, validate_source

RAW = Path("data/raw") / DATASET
PUBLISHED = Path("data/published") / DATASET
REQUIRED_VALUES = ("population", "age0To14", "age15To64", "age65Plus", "unallocatedPopulation")


def source_fields(candidate):
    identifier = candidate["statisticalTableId"]
    return {
        "statistical_table_id": identifier,
        "source_url": f"{ESTAT}file-download?statInfId={identifier}&fileKind=0",
        "catalog_url": f"{ESTAT}files?stat_infid={identifier}",
        "catalog_release_or_updated_date": candidate["publishedOrUpdated"],
    }


def inspect_workbook(candidate, filename, data, prior):
    from publish_resident_ages import workbook_layout

    year = candidate["year"]
    suffix = Path(filename).suffix.lower().removeprefix(".")
    if (not filename or len(filename) > 250 or re.search(r"[\\/\x00-\x1f\x7f]", filename)
            or suffix not in ("xls", "xlsx") or not 0 < len(data) <= MAX_WORKBOOK_BYTES
            or not data.startswith(XLS_MAGIC if suffix == "xls" else b"PK\x03\x04")):
        raise ValueError(f"{year}: expected a complete official Excel age workbook")
    file = f"age-{year}.{suffix}"
    if prior is not None and file != prior["file"]:
        raise ValueError(f"{year}: the age workbook format changed")
    digest = sha256(data).hexdigest()
    if prior is not None and digest == prior["sha256"]:
        return {**prior, **source_fields(candidate)}
    height, width = workbook_layout(data, suffix)
    return {
        "file": file, "reference_date": f"{year}-01-01", **source_fields(candidate),
        "catalog_table_title": TITLE, "worksheet": "年齢別人口（市区町村別）【総計】",
        "worksheet_max_row": height, "worksheet_max_column": width,
        "size_bytes": len(data), "sha256": digest,
    }


def retain_revision(repo, stage, prior, year):
    revision = RAW / "revisions" / str(year) / prior["sha256"]
    outputs = []
    original = repo / RAW / prior["file"]
    for path, contents in ((revision / prior["file"], original.read_bytes()),
                           (revision / "manifest.json", json_bytes(prior))):
        current = repo / path
        if current.exists():
            if current.read_bytes() != contents:
                raise LocalUpdateError(f"Retained age revision differs at {path}")
        else:
            target = stage / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(contents)
            outputs.append(path)
    return outputs


def prepare(repo, stage, plan, *, observe=from_listing, fetch=download):
    if plan["revision"] != revision_for(plan):
        raise ValueError("The resident age source plan checksum differs")
    if not plan["changed"]:
        return []

    from publish_resident_ages import build_release, read_source

    source = repo / RAW
    if check(source, observe=observe) != plan:
        raise RetrySource("The resident age listing changed before collection")
    manifest = read_json(source / "manifest.json")
    entries = {int(entry["reference_date"][:4]): entry for entry in manifest["files"]}
    staged = stage / RAW
    staged.mkdir(parents=True)
    for entry in entries.values():
        (staged / entry["file"]).hardlink_to(source / entry["file"])

    paths = []
    for candidate in plan["candidates"]:
        year = candidate["year"]
        prior = entries.get(year)
        if prior is not None:
            read_source(source, prior, year)
        filename, data = fetch(candidate)
        with validate_source(BadZipFile, ElementTree.ParseError, IndexError):
            entry = inspect_workbook(candidate, filename, data, prior)
        if prior is not None and entry["sha256"] != prior["sha256"]:
            paths.extend(retain_revision(repo, stage, prior, year))
        if prior is None or entry["sha256"] != prior["sha256"]:
            target = staged / entry["file"]
            target.unlink(missing_ok=True)
            target.write_bytes(data)
            paths.append(RAW / entry["file"])
        entries[year] = entry

    if check(source, observe=observe) != plan:
        raise RetrySource("The resident age listing changed during collection")
    updated = {**manifest, "through": max(entries), "files": [entries[year] for year in sorted(entries)]}
    if updated != manifest:
        (staged / "manifest.json").write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        paths.append(RAW / "manifest.json")
        with validate_source(BadZipFile, ElementTree.ParseError, IndexError):
            release = build_release(staged)
        paths.extend(stage_outputs(repo, stage, release, published=PUBLISHED, required_values=REQUIRED_VALUES))

    observation = staged / OBSERVATION
    observation.write_bytes(json_bytes(plan["observation"]))
    if observation.read_bytes() != (source / OBSERVATION).read_bytes():
        paths.append(RAW / OBSERVATION)
    return paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--patch", type=Path, required=True)
    args = parser.parse_args()
    try:
        plan = read_json(args.plan)
        if args.expected_revision != plan["revision"]:
            raise ValueError("The observed revision differs from the observer output")
        make_patch(REPO, plan, args.patch, prepare_source=prepare)
    except (OSError, KeyError, TypeError, ValueError, CalledProcessError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


if __name__ == "__main__":
    main()
