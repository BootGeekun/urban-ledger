"""Prepare a reviewed update of population, households and prior-year movements."""

import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from subprocess import CalledProcessError
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from check_resident_registry_update import OBSERVATION, QUERY, TITLE, check, from_listing, revision_for
from prepare_housing_starts_update import MAX_WORKBOOK_BYTES, XLS_MAGIC, download, make_patch
from publish_resident_registry import (DATA, DATASET, ESTAT, SHEET_PATH, XLSX_NS, XLRD_VERSION,
                                       build_release, check_headers, read_source, xls_rows, xlsx_rows)
from publish_retail_rent import flat_area_files, flat_files, json_bytes
from source_update_errors import LocalUpdateError, ManualReview, RetrySource, TRANSPORT_ERRORS, fail, validate_source


REPO = DATA.parent
RAW = Path("data/raw") / DATASET
PUBLISHED = Path("data/published") / DATASET
SHEET = "人口、世帯数、人口動態（市区町村別）【総計】"


def read_json(path):
    return json.loads(path.read_bytes())


def workbook_layout(data, suffix):
    if suffix == "xls":
        import xlrd
        from xlrd.biffh import XLRDError

        if xlrd.__version__ != XLRD_VERSION:
            raise LocalUpdateError(f"The retained registry requires xlrd {XLRD_VERSION}")
        try:
            with xlrd.open_workbook(file_contents=data) as workbook:
                if workbook.sheet_names() != [SHEET]:
                    raise ValueError("Expected the official all-residents municipal worksheet")
                sheet = workbook.sheet_by_index(0)
                return sheet.nrows, sheet.ncols
        except XLRDError as error:
            raise ValueError("Unable to read the official legacy registry workbook") from error
    with ZipFile(BytesIO(data)) as workbook:
        entries = workbook.infolist()
        if (len(entries) != len({item.filename for item in entries})
                or sum(item.file_size for item in entries) > 16 * 1024 * 1024
                or workbook.getinfo(SHEET_PATH).file_size > 8 * 1024 * 1024):
            raise ValueError("Unexpected XLSX registry workbook structure or size")
        if workbook.testzip() is not None:
            raise ValueError("Invalid member checksum in the registry workbook")
        with workbook.open(SHEET_PATH) as sheet:
            for _, node in ElementTree.iterparse(sheet, events=("start",)):
                if node.tag == f"{XLSX_NS}dimension":
                    if match := re.fullmatch(r"A1:Y([0-9]+)", node.get("ref", "")):
                        return int(match[1]), 25
                    break
    raise ValueError("Expected the official 25-column stock and prior-year movement worksheet")


def source_fields(candidate):
    year, stat_id = candidate["year"], candidate["statisticalTableId"]
    return {
        "statistical_table_id": stat_id,
        "source_url": f"{ESTAT}file-download?statInfId={stat_id}&fileKind=0",
        "catalog_url": (f"{ESTAT}files?page=1&layout=datalist&cycle={QUERY['cycle']}&year={year}0"
                        f"&toukei={QUERY['toukei']}&tstat={QUERY['tstat']}&tclass1={QUERY['tclass1']}"
                        f"&tclass2val={QUERY['tclass2val']}&stat_infid={stat_id}"),
        "catalog_release_or_updated_date": candidate["publishedOrUpdated"],
    }


def inspect_workbook(candidate, filename, data, prototype, suffix):
    year = candidate["year"]
    if (not filename or len(filename) > 250 or re.search(r"[\\/\x00-\x1f\x7f]", filename)
            or not filename.lower().endswith(f".{suffix}")
            or not data.startswith(XLS_MAGIC if suffix == "xls" else b"PK\x03\x04")
            or not 0 < len(data) <= MAX_WORKBOOK_BYTES):
        raise ValueError(f"{year}: expected the official {suffix.upper()} registry workbook")
    height, width = workbook_layout(data, suffix)
    if not 2000 <= height <= 2600 or width != 25:
        raise ValueError(f"{year}: unexpected national registry worksheet dimensions")
    entry = {
        "file": f"juki{year}.{suffix}", "dataset": prototype["dataset"], "reference_date": f"{year}-01-01",
        "coverage": prototype["coverage"], **source_fields(candidate), "source": prototype["source"],
        "catalog_table_title": TITLE, "upstream_filename": filename, "worksheet": SHEET,
        "worksheet_max_row": height, "worksheet_max_column": width,
        "size_bytes": len(data), "sha256": sha256(data).hexdigest(),
    }
    rows = (xls_rows if suffix == "xls" else xlsx_rows)(data, entry)
    title = rows[0][0]
    if not isinstance(title, str) or not title.endswith("人口動態（市区町村別）（総計）"):
        raise ValueError(f"{year}: expected the all-residents municipal workbook title")
    entry["edition"] = title
    check_headers(rows, entry, year)
    return entry


def stage_outputs(repo, stage, publication, *, published=PUBLISHED,
                  required_values=("population", "households", "movement")):
    manifest, payloads, catalog = publication
    directory = repo / published
    label = published.name.replace("-", " ")
    previous = read_json(directory / "current.json")
    if (flat_area_files(directory) != {Path("areas") / f"{code}.json" for code in previous["sha256"]}
            or sha256((directory / "catalog.json").read_bytes()).hexdigest() != previous["catalog"]["sha256"]):
        raise LocalUpdateError(f"The previous {label} release has inconsistent area coverage or catalog")
    if removed := previous["sha256"].keys() - payloads.keys():
        raise ManualReview(f"Previously published {label} areas disappeared: {sorted(removed)}")
    for code, expected in previous["sha256"].items():
        raw = (directory / "areas" / f"{code}.json").read_bytes()
        if sha256(raw).hexdigest() != expected:
            raise LocalUpdateError(f"{label.capitalize()} area {code} fails the retained checksum")
        before = json.loads(raw)["annual"]
        after = {row["year"]: row for row in json.loads(payloads[code])["annual"]}
        if any(row["year"] not in after or any(row[key] is not None and after[row["year"]][key] is None
                                               for key in required_values) for row in before):
            raise ManualReview(f"Previously published {label} data disappeared for area {code}")
    paths = []
    for relative, data in flat_files(manifest, payloads, catalog=catalog).items():
        path = published / relative
        if not (repo / path).exists() or (repo / path).read_bytes() != data:
            target = stage / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            paths.append(path)
    return paths


def prepare(repo, stage, plan, *, observe=from_listing, fetch=download):
    if revision_for(plan) != plan["revision"]:
        raise ValueError("The resident registry source plan checksum differs")
    if not plan["changed"]:
        return []
    source = repo / RAW
    if check(source, observe=observe) != plan:
        raise RetrySource("The resident registry listing changed before collection")
    manifest = read_json(source / "manifest.json")
    entries = {int(entry["reference_date"][:4]): entry for entry in manifest["files"]}
    paths = []
    staged = stage / RAW
    staged.mkdir(parents=True)
    for entry in entries.values():
        (staged / entry["file"]).hardlink_to(source / entry["file"])
    for candidate in plan["candidates"]:
        year = candidate["year"]
        prior = entries.get(year)
        if prior is not None:
            read_source(source, prior, year)
        filename, data = fetch(candidate)
        if prior is not None and sha256(data).hexdigest() == prior["sha256"]:
            entries[year] = {**prior, **source_fields(candidate)}
            continue
        suffix = Path(prior["file"]).suffix.removeprefix(".") if prior else "xlsx"
        with validate_source(BadZipFile, ElementTree.ParseError, IndexError):
            entry = inspect_workbook(candidate, filename, data, prior or entries[manifest["through"]], suffix)
        if prior is not None:
            revision = RAW / "revisions" / str(year) / prior["sha256"]
            files = {revision / prior["file"]: (source / prior["file"]).read_bytes(),
                     revision / "manifest.json": json_bytes(prior)}
            for path, contents in files.items():
                if (repo / path).exists():
                    if (repo / path).read_bytes() != contents:
                        raise LocalUpdateError(f"Retained revision differs at {path}")
                    continue
                (stage / path).parent.mkdir(parents=True, exist_ok=True)
                (stage / path).write_bytes(contents)
                paths.append(path)
        entries[year] = entry
        target = staged / entry["file"]
        target.unlink(missing_ok=True)
        target.write_bytes(data)
        paths.append(RAW / entry["file"])
    if check(source, observe=observe) != plan:
        raise RetrySource("The resident registry listing changed during collection")
    updated = {**manifest, "through": max(entries), "files": [entries[year] for year in sorted(entries)]}
    with validate_source(BadZipFile, ElementTree.ParseError, IndexError):
        if updated != manifest:
            (staged / "manifest.json").write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            paths.append(RAW / "manifest.json")
            paths.extend(stage_outputs(repo, stage, build_release(staged)))
    observation_path = staged / OBSERVATION
    observation_path.write_bytes(json_bytes(plan["observation"]))
    if observation_path.read_bytes() != (source / OBSERVATION).read_bytes():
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
