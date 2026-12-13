#!/usr/bin/env python3
"""Discover, pin and stage independent annual tax and road-price releases."""

import argparse
from hashlib import sha256
from importlib import import_module
import json
import os
import sys
from pathlib import Path
from subprocess import CalledProcessError
from tempfile import TemporaryDirectory

from annual_property_paths import permitted
from prepare_housing_starts_update import REPO, make_patch
from publish_retail_rent import json_bytes
from source_registry import ANNUAL_PROPERTY
from source_update_errors import LocalUpdateError, PublicationPending, fail
from verify_public_data import rebuild_release


def plan_for(source, candidate):
    if candidate is not None and (not isinstance(candidate, dict) or not candidate):
        raise LocalUpdateError("Expected a nonempty source candidate or no update")
    identity = {"source": source, "candidate": candidate}
    return {**identity, "changed": candidate is not None, "revision": sha256(json_bytes(identity)).hexdigest()}


def changed_files(repo, stage, source):
    """Keep raw and published files together. The checkout remains read-only."""
    changed = []
    for layer in ("raw", "published"):
        root = Path("data") / layer / source
        before, after = repo / root, stage / root
        if not after.is_dir() or after.is_symlink():
            raise LocalUpdateError(f"Missing or invalid staged {layer} directory")
        for old in before.rglob("*"):
            if old.is_file() and not (stage / old.relative_to(repo)).is_file():
                raise LocalUpdateError(f"Refusing to drop {old.relative_to(repo)}")
        for path in sorted(after.rglob("*")):
            if path.is_symlink():
                raise LocalUpdateError("A source staged a symbolic link")
            if path.is_dir():
                continue
            relative = path.relative_to(stage)
            original = repo / relative
            if not path.is_file() or original.is_symlink():
                raise LocalUpdateError(f"Unexpected file type for {relative}")
            added = not original.exists()
            if not added and original.read_bytes() == path.read_bytes():
                continue
            if not permitted(source, relative.as_posix(), added=added):
                raise LocalUpdateError(f"Unexpected change to {relative}")
            changed.append(relative)
    if Path("data/published", source, "current.json") not in changed:
        raise LocalUpdateError("The changed edition did not produce a new publication")
    return changed


def stage_edition(repo, stage, plan, *, adapter, key=None):
    source = plan["source"]
    # Never pass the subscription key to Git, an unrelated adapter, or offline verification.
    if source == "appraisal-roads" and key:
        os.environ["REINFOLIB_API_KEY"] = key
    try:
        adapter.prepare(repo, stage, plan["candidate"])
    finally:
        os.environ.pop("REINFOLIB_API_KEY", None)
    return changed_files(repo, stage, source)


def main(argv=None):
    key = os.environ.pop("REINFOLIB_API_KEY", None)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=ANNUAL_PROPERTY, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--offline", action="store_true")
    mode.add_argument("--plan", type=Path)
    parser.add_argument("--expected-revision")
    parser.add_argument("--patch", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.check or args.offline:
            if args.expected_revision or (args.check and args.patch):
                parser.error("Choose only one of check, offline verification and preparation")
            if args.offline:
                with TemporaryDirectory() as folder:
                    rebuild_release(args.source, Path(folder))
                return
        adapter = import_module(ANNUAL_PROPERTY[args.source])
        if args.check:
            try:
                candidate = adapter.check(REPO)
            except PublicationPending:
                print(f"{args.source}: 公表資料がそろうまで現在の採用版を維持します。", file=sys.stderr)
                candidate = None
            print(json.dumps(plan_for(args.source, candidate), ensure_ascii=False))
            return
        plan = json.loads(args.plan.read_bytes())
        if (not args.patch or not isinstance(plan, dict) or not plan.get("changed")
                or plan_for(args.source, plan.get("candidate")) != plan
                or args.expected_revision != plan["revision"]):
            raise LocalUpdateError("Expected a changed plan for this source and checked revision")
        make_patch(REPO, plan, args.patch, prepare_source=stage_edition, adapter=adapter, key=key)
    except PublicationPending:
        print("公表資料がそろっていません。前回の公開版を維持し、次回の確認時に再照会します。")
    except (OSError, KeyError, ValueError, TypeError, CalledProcessError) as error:
        fail(parser, error)


if __name__ == "__main__":
    main()
