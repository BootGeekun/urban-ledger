"""Verify the retail-rent archive and prepare an update patch in a clean checkout."""

import argparse
import csv
from pathlib import Path
import re
from subprocess import CalledProcessError, check_output, run
import sys
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True

from extract_retail_rent import OUTPUT, RAW
from fetch_retail_rent import read_current
from publish_retail_rent import FLAT, build_release, flat_files, verify_flat, write_flat
from source_update_errors import ManualReview, RetrySource, fail, validate_source


REPO = Path(__file__).resolve().parents[1]
CURRENT = RAW / "current.json"
DIGEST = re.compile(r"[0-9a-f]{64}")


def git(*args):
    return check_output(["git", *args], cwd=REPO)


def status():
    return git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")


def script(name, *args, candidate=False):
    try:
        run([sys.executable, "-B", str(REPO / "scripts" / name), *args], cwd=REPO, check=True)
    except CalledProcessError as error:
        if candidate and error.returncode == ManualReview.exit_status:
            raise ManualReview(f"{name} rejected the candidate") from error
        if candidate and error.returncode == RetrySource.exit_status:
            raise RetrySource(f"{name} could not obtain the checked revision") from error
        raise


def object_path(spec, kind):
    digest = spec["sha256"]
    if not DIGEST.fullmatch(digest):
        raise ValueError("Unexpected archive object checksum")
    path = f"objects/{digest}.{kind}.json"
    if spec["path"] != path:
        raise ValueError(f"Unexpected archive object path: {spec['path']}")
    return RAW / path


def changed_paths(previous, current, previous_files, current_files):
    digest = current["snapshot_id"]
    if not DIGEST.fullmatch(digest) or current["previous_snapshot_id"] != previous["snapshot_id"]:
        raise ValueError("The new snapshot does not extend the existing archive")
    snapshot = RAW / "snapshots" / f"{digest}.json"
    (table,) = current["sources"]
    allowed = {
        CURRENT: " M", OUTPUT: " M", snapshot: "??",
        object_path(current["model"], "model"): "??", object_path(table, "table"): "??",
    }
    published_changes = {}
    for path in previous_files.keys() | current_files.keys():
        if path not in previous_files:
            published_changes[FLAT / path] = "??"
        elif path not in current_files:
            published_changes[FLAT / path] = " D"
        elif previous_files[path] != current_files[path]:
            published_changes[FLAT / path] = " M"
    allowed.update(published_changes)
    paths = []
    for entry in filter(None, status().decode().split("\0")):
        change, path = entry[:2], REPO / entry[3:]
        if allowed.get(path) != change:
            raise ValueError(f"Unexpected change in the rent update: {entry}")
        paths.append(path)
    if not {CURRENT, snapshot, *published_changes}.issubset(paths):
        raise ValueError("Expected archive or published rent changes are missing")
    return paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--patch", type=Path, required=True, help="Output path outside the checkout")
    parser.add_argument("--offline", action="store_true", help="Verify the committed archive and CSV")
    parser.add_argument("--expected-revision", help="Only prepare an update for this official e-Stat revision")
    args = parser.parse_args()
    try:
        prepare(args)
    except (OSError, KeyError, TypeError, ValueError, CalledProcessError) as error:
        fail(parser, error)


def verify_retained_release():
    script("fetch_retail_rent.py", "--offline")
    previous = read_current(RAW)
    with TemporaryDirectory() as temp_dir:
        regenerated = Path(temp_dir) / "monthly.csv"
        script("extract_retail_rent.py", "--output", str(regenerated))
        if regenerated.read_bytes() != OUTPUT.read_bytes():
            raise ValueError("The committed CSV differs from the archive extraction")
    previous_release = build_release(OUTPUT)
    previous_files = flat_files(*previous_release)
    verify_flat(FLAT, *previous_release)
    archived_files = [CURRENT, OUTPUT, *(FLAT / name for name in previous_files)]
    git("ls-files", "--error-unmatch", "--", *map(str, archived_files))
    return previous, previous_files


def prepare(args):
    patch = args.patch.resolve()
    if patch.is_relative_to(REPO) or patch.exists():
        raise ValueError("The patch path must be outside the checkout and must not already exist")
    if status():
        raise ValueError("A clean checkout is required")

    previous, previous_files = verify_retained_release()
    if args.offline:
        print("The retained archive, derived CSV, and published JSON agree.")
        return

    revision_args = ["--expected-revision", args.expected_revision] if args.expected_revision else []
    script("fetch_retail_rent.py", *revision_args, candidate=True)
    script("fetch_retail_rent.py", "--offline")
    script("extract_retail_rent.py", candidate=True)
    current = read_current(RAW)
    if current == previous:
        if status():
            raise ValueError("An unchanged archive produced changes in the checkout")
        print("The archive is up to date.")
        return

    with validate_source(csv.Error):
        current_release = build_release(OUTPUT)
        current_files = flat_files(*current_release)
    write_flat(FLAT, *current_release)
    paths = [str(path.relative_to(REPO)) for path in
             changed_paths(previous, current, previous_files, current_files)]
    git("add", "--", *paths)
    patch.parent.mkdir(parents=True, exist_ok=True)
    patch.write_bytes(git("diff", "--cached", "--binary", "--full-index", "--no-renames"))
    print(f"Wrote archive update patch to {patch}")


if __name__ == "__main__":
    main()
