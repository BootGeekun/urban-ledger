"""The source pipeline calls --check, --plan or --offline. No discovery result configures a fetch."""

import argparse
import csv
from http.client import IncompleteRead
import json
from pathlib import Path
from subprocess import CalledProcessError
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from observatory.catalog import FEEDS
from observatory.editions import compute, files, manifest, now, save, verify
from observatory.inputs import raw_json, require
from prepare_housing_starts_update import REPO, make_patch
from source_update_errors import TRANSPORT_ERRORS, RetrySource, fail, validate_source


ERRORS = (IndexError, StopIteration, csv.Error, BadZipFile, ParseError, UnicodeError, OverflowError)


def prepare(repo, stage, plan):
    code = plan["source"]
    before = manifest(repo, code)
    if before:
        verify(repo, code)
    checked, proof = compute(code, before, pace=True)
    if checked != plan:
        raise RetrySource("Source or adopted edition changed after the locked check")
    if before and FEEDS[code].kind == "calendar":
        from observatory.bulletins import compare

        old = json.loads((repo / "data" / "published" / code / "current.json").read_bytes())
        compare(old["rows"], proof["facts"]["rows"])
    return save(stage, files(code, before, checked, proof, now()))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", required=True, choices=FEEDS)
    options = cli.add_mutually_exclusive_group(required=True)
    options.add_argument("--check", action="store_true")
    options.add_argument("--offline", action="store_true")
    options.add_argument("--plan", type=Path)
    cli.add_argument("--expected-revision")
    cli.add_argument("--patch", type=Path)
    args = cli.parse_args()
    try:
        with validate_source(*ERRORS):
            if args.offline:
                state = verify(REPO, args.source)
                print(
                    json.dumps(
                        {"source": args.source, "verified": state["count"], "through": state["through"]}
                    )
                )
            elif args.check:
                plan, _ = compute(args.source, manifest(REPO, args.source), pace=True, planning=True)
                print(raw_json(plan).decode().strip())
            else:
                plan = json.loads(args.plan.read_bytes())
                require(
                    plan["source"] == args.source
                    and plan["revision"] == args.expected_revision
                    and plan["changed"] is True
                    and args.patch,
                    "Unexpected source plan",
                )
                make_patch(REPO, plan, args.patch, prepare_source=prepare)
    except (ValueError, OSError, CalledProcessError, IncompleteRead, *TRANSPORT_ERRORS) as error:
        fail(cli, error)


if __name__ == "__main__":
    main()
