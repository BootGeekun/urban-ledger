#!/usr/bin/env python3
"""Prepare a verified review patch for changed e-Stat housing starts workbooks."""

import argparse
from email.message import Message
from hashlib import sha256
import json
import lzma
import os
from pathlib import Path
import re
from shutil import copytree
from struct import error as StructError
from subprocess import CalledProcessError, check_output
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.request import Request, urlopen

from check_housing_starts_update import OBSERVATION, compare, from_listing, revision_for
from housing_starts_source import DOWNLOAD, MAX_WORKBOOK_BYTES, RAW, retain_workbooks
from publish_housing_starts import REGISTRY, build_release
from publish_retail_rent import flat_files, json_bytes
from source_update_errors import ManualReview, RetrySource, TRANSPORT_ERRORS, fail, source_transport, validate_source


REPO = Path(__file__).resolve().parents[1]
ARCHIVE = RAW.relative_to(REPO)
PUBLISHED = Path("data/published/housing-starts")
XLS_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")


def download(candidate):
    identifier = candidate["statisticalTableId"]
    url = f"{DOWNLOAD}?statInfId={identifier}&fileKind=0"
    request = Request(url, headers={"Accept-Encoding": "identity", "Cache-Control": "no-cache"})
    deadline = monotonic() + 90
    with source_transport():
        with urlopen(request, timeout=20) as response:
            if (response.geturl() != url or response.status != 200
                    or response.headers.get("Content-Encoding", "identity") != "identity"):
                raise ManualReview("Expected a complete official e-Stat workbook response")
            disposition = Message()
            disposition["Content-Disposition"] = response.headers.get("Content-Disposition", "")
            filename = disposition.get_filename() or ""
            length = response.headers.get("Content-Length")
            if length is not None and (not length.isdecimal() or not 0 < int(length) <= MAX_WORKBOOK_BYTES):
                raise ManualReview("Invalid e-Stat workbook size")
            data = bytearray()
            while len(data) <= MAX_WORKBOOK_BYTES:
                if monotonic() > deadline:
                    raise RetrySource("Timed out reading the e-Stat workbook")
                block = response.read1(min(65536, MAX_WORKBOOK_BYTES + 1 - len(data)))
                if not block:
                    break
                data.extend(block)
    if length is not None and len(data) != int(length):
        raise RetrySource("Incomplete e-Stat workbook")
    return filename, bytes(data)


def read_json(path):
    return json.loads(path.read_bytes())


def recheck(plan, retained, before, observe):
    with source_transport():
        current = compare(retained, before, observe())
    if current["needsReview"]:
        raise ManualReview(f"Cannot verify e-Stat listing during preparation: {current['unknown']}")
    if (current["revision"] != plan["revision"]
            or current["observation"]["files"] != plan["observation"]["files"]):
        raise RetrySource("The e-Stat listing changed after the source check. Re-run the check.")
    return current


def input_entry(candidate, filename, data):
    year = candidate["year"]
    identifier = candidate["statisticalTableId"]
    if (not re.fullmatch(r"[a-zA-Z0-9_-]+\.xls", filename) or not data.startswith(XLS_MAGIC)
            or not 0 < len(data) <= MAX_WORKBOOK_BYTES):
        raise ManualReview(f"{year}: expected the official Excel workbook")
    return {
        "year": year, "file": f"{year}.xls", "originalFilename": filename,
        "publishedOrUpdated": candidate["publishedOrUpdated"], "bytes": len(data),
        "sha256": sha256(data).hexdigest(),
        "downloadUrl": f"{DOWNLOAD}?statInfId={identifier}&fileKind=0",
        "sourceUrl": ("https://www.e-stat.go.jp/stat-search/files?page=1&layout=datalist&cycle=7"
                      f"&year={year}0&month=0&toukei=00600120&tstat=000001016966"
                      f"&result_back=1&tclass1val=0&stat_infid={identifier}"),
    }


def prepare(repo, stage, plan, *, observe=from_listing, fetch=download):
    if plan["needsReview"] or plan["revision"] != revision_for(plan["candidates"]):
        raise ValueError("Invalid housing starts source plan")
    if not plan["candidates"]:
        return []
    archive = repo / ARCHIVE
    retained = read_json(archive / "manifest.json")["files"]
    before = read_json(archive / OBSERVATION)["files"]
    current = recheck(plan, retained, before, observe)
    incoming = stage / "originals"
    incoming.mkdir()
    entries = []
    for candidate in current["candidates"]:
        filename, data = fetch(candidate)
        entry = input_entry(candidate, filename, data)
        entries.append(entry)
        (incoming / entry["file"]).write_bytes(data)
    current = recheck(plan, retained, before, observe)

    archive_stage = stage / ARCHIVE
    copytree(archive, archive_stage)
    (incoming / "manifest.json").write_bytes(json_bytes({"files": entries}))
    from xlrd.biffh import XLRDError

    with validate_source(lzma.LZMAError, StructError, XLRDError, IndexError):
        retain_workbooks(incoming, archive_stage)
        release = build_release(archive_stage, repo / REGISTRY.relative_to(REPO))
    (archive_stage / OBSERVATION).write_bytes(json_bytes(current["observation"]))
    raw_outputs = [ARCHIVE / name for name in ("manifest.json", OBSERVATION)]
    raw_outputs.extend(ARCHIVE / f"{entry['year']}.xls.xz" for entry in entries)

    directory = repo / PUBLISHED
    public_files = flat_files(*release)
    previous = read_json(directory / "current.json")
    for code, expected in previous["sha256"].items():
        relative = Path("areas") / f"{code}.json"
        existing = (directory / relative).read_bytes()
        if sha256(existing).hexdigest() != expected:
            raise ValueError(f"Previously published housing starts shard fails verification: {code}")
        before_years = {row["year"] for row in json.loads(existing)["annual"]}
        after_years = {row["year"] for row in json.loads(public_files.get(relative, b'{"annual":[]}'))["annual"]}
        if not before_years <= after_years:
            raise ManualReview(f"Previously published housing starts rows disappeared: {code}")
    outputs = [path for path in raw_outputs
               if not (repo / path).exists() or (repo / path).read_bytes() != (stage / path).read_bytes()]
    for relative, data in public_files.items():
        path = PUBLISHED / relative
        if not (repo / path).exists() or (repo / path).read_bytes() != data:
            target = stage / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            outputs.append(path)
    return outputs


def git(repo, *args, env=None):
    return check_output(["git", *args], cwd=repo, env=env)


def make_patch(repo, plan, path, *, prepare_source=prepare, **sources):
    if path.resolve().is_relative_to(repo) or path.exists():
        raise ValueError("Use a new patch path outside the checkout")
    if git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all"):
        raise ValueError("A clean checkout is required")
    with TemporaryDirectory(dir=repo.parent) as temp:
        stage = Path(temp)
        paths = prepare_source(repo, stage, plan, **sources)
        if not paths:
            return
        env = {**os.environ, "GIT_INDEX_FILE": str(stage / "index"), "GIT_WORK_TREE": str(stage)}
        git(repo, "read-tree", "HEAD", env=env)
        git(repo, "add", "--", *map(str, paths), env=env)
        patch = git(repo, "diff", "--cached", "--binary", "--full-index", "--no-renames", env=env)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as output:
            output.write(patch)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--patch", type=Path, required=True)
    args = parser.parse_args()
    try:
        plan = read_json(args.plan)
        if args.expected_revision != plan["revision"]:
            raise ValueError("The plan revision differs from the source-check output")
        make_patch(REPO, plan, args.patch)
    except (OSError, KeyError, TypeError, ValueError, CalledProcessError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


if __name__ == "__main__":
    main()
