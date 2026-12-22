"""Private pilot. With no arguments, only quote the offline plan."""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys

from . import desk, evidence, journal, planner, report
from .costs import DraftError, HARD_LIMIT, TARGET, dollars
from .provider import OpenAI, parse_json


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "init", "check", "status", "start", "poll",
                                           "advance", "recover", "export"), default="plan", nargs="?")
    parser.add_argument("--mode", choices=("pilot", "regular", "audit"), default="pilot")
    parser.add_argument("--seats", type=int, default=2)
    parser.add_argument("--deep", type=int, default=1)
    parser.add_argument("--audit-id", help="One reviewed ordinary article to challenge")
    parser.add_argument("--statement", type=Path, help="Local JSON spending snapshot, required for all paid work")
    parser.add_argument("--batch-file", type=Path, help="Private file containing the lost batch identifier")
    args = parser.parse_args()
    if bool(args.statement) != (args.action in {"start", "advance"}):
        parser.error("Only start and advance require --statement")
    if bool(args.batch_file) != (args.action == "recover"):
        parser.error("Only recover requires --batch-file")
    if bool(args.audit_id) != (args.mode == "audit"):
        parser.error("Only an audit requires --audit-id")
    if args.action not in {"start", "plan"} and (args.mode, args.seats, args.deep) != ("pilot", 2, 1):
        parser.error("Only plan and start accept selection options")
    return args


@contextmanager
def single_writer(folder):
    # A second process must not overwrite a marker while a request is in flight.
    with (folder / "usage.sqlite3").open("rb") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DraftError("The private ledger is already in use") from None
        yield


def run(args, folder):
    action = args.action
    options = dict(mode=args.mode, seats=args.seats, deep=args.deep, audit_id=args.audit_id)
    if action == "check":
        OpenAI.local().check()
        return {"batchList": "ok", "fileList": "ok", "inference": False}
    if action == "init":
        if (folder / "usage.sqlite3").exists():
            raise DraftError("Already initialized")
        with journal.open_book(folder, create=True):
            return {"initialized": True}
    cases = evidence.load_cases(journal.ROOT)
    if action == "plan" and not (folder / "usage.sqlite3").exists():
        return {"dryRun": True, "initialized": False,
                **planner.quote(planner.select(journal.fresh(), cases, **options))}
    write = action in {"start", "advance", "poll", "recover"}
    with journal.open_book(folder, write=write) as (state, save):
        if action == "plan":
            return {"dryRun": True, "initialized": True,
                    **planner.quote(planner.select(state, cases, **options))}
        if action == "export":
            return {"privateFile": report.export(state, cases, desk.clock(), folder)}
        deferred = []
        if write:
            with single_writer(folder):
                work = desk.Desk(state, save, OpenAI.local(), cases)
                if action == "recover":
                    work.recover(args.batch_file.read_text().strip())
                work.poll()
                work.expire()
                if args.statement:
                    journal.private_location(args.statement, journal.ROOT)
                    statement = parse_json(args.statement.read_bytes())
                    if action == "start":
                        deferred = work.reserve(statement, **options)
                    work.send_ready(statement)
        result = report.summary(state, cases, desk.clock())
        return {"deferred": deferred, "targetUsd": dollars(TARGET),
                "externalLimitUsd": dollars(HARD_LIMIT), **result}


def main():
    os.umask(0o077)
    try:
        result = run(arguments(), journal.private_dir())
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    except DraftError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, KeyError, ValueError, TypeError, OverflowError):
        print("Check trusted sources, local journal and input files", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
