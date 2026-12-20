"""Supervised Batch when the project's workload identity cannot use /batches.

No credentials, network, automatic submissions or API fallbacks. The operator
confirms the matching completed batch in the dashboard. Never treat a mere
local file as provider proof, or a failed download as permission to resubmit.
"""
import argparse
from contextlib import nullcontext
from collections import defaultdict
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
import os
from pathlib import Path
import sys

from . import batches, closure, comparison, costs, desk, editorial, evidence, handoff, journal, monthly, provider
from .__main__ import single_writer

MAX = 4_194_304


def prepare(state, cases, statement, now, *, compare_holds=False, article=None):
    """Reserve every row in this wave together, or none of them."""
    trial = deepcopy(state)
    files = _prepare(trial, cases, statement, now, compare_holds, article)
    state.update(trial)
    return files


def _prepare(state, cases, statement, now, compare_holds, article):
    """No implicit transition between the original pilot and a new article."""
    if monthly.blocked(state):
        raise costs.DraftError("Settle existing orders before preparing a console batch")
    space = journal.observe(state, statement, now)
    if space["over"]:
        raise costs.DraftError("Insufficient room for the console trial")
    deadline = min(now + timedelta(minutes=20), journal.stamp(statement["as_of"]) + timedelta(days=1))
    if deadline - now < timedelta(minutes=5):
        raise costs.DraftError("Refresh the statement before preparing a dashboard order")
    if article is not None:
        if compare_holds:
            raise costs.DraftError("Select one mode")
        selected = monthly.select(state, cases, statement, now, article)
        edition = editorial.MONTHLY
    else:
        selected = handoff.seed(cases)[1]
        if not state.get("pilot") or set(selected) != set(state["pilotKeys"]):
            raise costs.DraftError("Match the original selection")
        selected = comparison.select(state, selected, space, now, start=compare_holds)
        edition = editorial.CONDITIONAL if "comparison" in state else editorial.EDITION
    grouped = defaultdict(list)
    for key, (case, track) in selected.items():
        job = state["jobs"][key]
        if (job["edition"] != edition or job["track"] != track or job["case"] != case["id"]
                or job["evidence"] != case["evidence_id"]
                or (track == "decision" and job["parts"]["decide"]["state"] != "complete")):
            raise costs.DraftError("Check the completed screening and current evidence")
        if track == "decision" or job.get("stop"):
            continue
        for step in costs.TRACKS[track]:
            if not desk._ready(job, step):
                continue
            if not desk._time_left(job, step, space["end"], deadline):
                raise costs.DraftError("Leave enough time to submit and collect")
            prev = {p: job["parts"][p]["result"] for p in editorial.prerequisites(track, step)}
            limit = editorial.input_limit(step, edition)
            part = job["parts"][step]
            if part.get("inputLimit", limit) != limit or part["reserve"] != costs.reserve(step, inputs=limit):
                raise costs.DraftError("Check reserved input and price")
            row = editorial.request(case, track, step, prev, edition=edition)
            grouped[row["body"]["model"]].append((key, step, row))
    return book_files(state, grouped, now, deadline)


def book_files(state, grouped, now, deadline):
    """Register exact files on the caller's trial state before any delivery."""
    if not grouped:
        raise costs.DraftError("No unsent review work")
    files = {}
    for model, entries in grouped.items():
        payload = "".join(provider.packed(r) + "\n" for _, _, r in entries).encode()
        digest = sha256(payload).hexdigest()
        if digest in state.get("operator", {}):
            raise costs.DraftError("This file was already reserved")
        members = {r["custom_id"]: [k, step] for k, step, r in entries}
        if len(members) != len(entries):
            raise costs.DraftError("Duplicate client identifier")
        files[digest] = payload
        state.setdefault("operator", {})[digest] = {
            "model": model, "sha": digest, "size": len(payload), "members": members,
            "submission": "official-dashboard", "state": "awaiting-console", "start": now.isoformat(),
            "submitBy": deadline.isoformat(),
            "reserveUsd": costs.dollars(sum(state["jobs"][k]["parts"][s]["reserve"] for k, s, _ in entries)),
        }
        for key, step in members.values():
            state["jobs"][key]["parts"][step].update(state="sending", sent=now.isoformat(), operator=digest)
    return files


def collect(state, cases, now, original, result, errors=b""):
    """Reconcile an owner-confirmed export. Reject mismatches *before* settling."""
    digest = sha256(original).hexdigest()
    group = state.get("operator", {}).get(digest)
    if not group or group["state"] != "awaiting-console" or not (result or errors):
        raise costs.DraftError("No matching unresolved export")
    members = group["members"]
    rows = {}
    for line in result.splitlines():
        if not line.strip():
            continue
        item = provider.parse_json(line)
        cid = item.get("custom_id")
        reply = item.get("response") or {}
        if (not isinstance(cid, str) or cid not in members or cid in rows
                or item.get("error") is not None or reply.get("status_code") != 200
                or not isinstance(reply.get("body"), dict)):
            raise costs.DraftError("Check this output in the dashboard and keep the reservation")
        rows[cid] = reply["body"]
    for line in errors.splitlines():
        if not line.strip():
            continue
        item = provider.parse_json(line)
        cid = item.get("custom_id")
        status = (item.get("response") or {}).get("status_code")
        if (not isinstance(cid, str) or cid not in members or cid in rows or status == 200
                or not (isinstance(item.get("error"), dict) or type(status) is int and 400 <= status < 600)):
            raise costs.DraftError("Check the matching error file")
        rows[cid] = None
    if rows.keys() != members.keys():
        raise costs.DraftError("Incomplete export")
    lookup = {c["id"]: c for c in cases}
    for cid, (key, step) in members.items():
        part = state["jobs"][key]["parts"][step]
        if part["state"] != "sending" or part.get("operator") != digest:
            raise costs.DraftError("Check the original reservation")
        if rows[cid] is not None:
            costs.metered(step, rows[cid], batch=True)
    for cid, (key, step) in members.items():
        job = state["jobs"][key]
        job["parts"][step].update(state="sent", channel="operator-confirmed")
        if rows[cid] is None:
            batches.quarantine(job, step, "unconfirmed-line", now)
        else:
            batches.settle(state, job, step, rows[cid], lookup.get(job["case"]), now, batch=True)
    group.update(state="closed", collected=now.isoformat(), out=sha256(result).hexdigest())
    if errors:
        group["errorDigest"] = sha256(errors).hexdigest()


def _read(path):
    journal.private_location(path, journal.ROOT)
    if not path.is_file() or path.stat().st_size > MAX:
        raise costs.DraftError("Expected a small private file")
    with path.open("rb") as stream:
        data = stream.read(MAX + 1)
    if len(data) > MAX:
        raise costs.DraftError("Unexpected download size")
    return data


def deliver(folder, files, state):
    for key, data in files.items():
        record = state["operator"][key]
        path = folder / f"input-{key}.jsonl"
        with path.open("xb") as stream:
            stream.write(data)
        print(path.name, record["model"], len(record["members"]), record["reserveUsd"], record["submitBy"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    queue = sub.add_parser("queue", help="List all leads without requesting access or spending")
    queue.add_argument("--statement", type=Path)
    stage = sub.add_parser("stage", help="Reserve and export the next wave once")
    stage.add_argument("--statement", type=Path, required=True)
    mode = stage.add_mutually_exclusive_group()
    mode.add_argument("--compare-holds", action="store_true",
                      help="Explicitly start one conditional comparison after all initial drafts were held")
    mode.add_argument("--article", metavar="ORDER", action="append",
                      help="Select a reviewed article and wave from queue. Repeat for up to 8 articles.")
    done = sub.add_parser("collect", help="Import a completed job checked by the operator")
    done.add_argument("--input", type=Path, required=True)
    done.add_argument("--output", type=Path)
    done.add_argument("--errors", type=Path)
    done.add_argument("--confirmed-complete", action="store_true", required=True)
    close = sub.add_parser("resolve", help="Close documented failed rows or an expired file never submitted")
    close.add_argument("--confirmation", type=Path, required=True)
    close.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    folder = journal.private_dir()
    cases = evidence.load_cases(journal.ROOT) if args.action != "resolve" else []
    if args.action == "queue":
        statement = provider.parse_json(_read(args.statement)) if args.statement else None
        ready = (folder / "usage.sqlite3").exists()
        with (journal.open_book(folder) if ready else nullcontext((journal.fresh(), None))) as (state, _):
            print(provider.packed({"initialized": ready, **monthly.overview(state, cases, desk.clock(), statement)}))
        return
    with journal.open_book(folder, write=True) as (state, save), single_writer(folder):
        now = desk.clock()
        if args.action == "stage":
            statement = provider.parse_json(_read(args.statement))
            work = desk.Desk(state, save, None, cases)
            work.expire()
            work._observe(statement)
            files = prepare(state, cases, statement, desk.clock(), compare_holds=args.compare_holds,
                            article=args.article)
            save()  # A lost file is not permission to release or recreate the order.
            deliver(folder, files, state)
        elif args.action == "resolve":
            closure.reconcile(state, provider.parse_json(_read(args.confirmation)), _read(args.evidence), now)
            save()
            print("Closed without a replacement order. Retain the records and review the balance.")
        else:
            collect(state, cases, now, _read(args.input), _read(args.output) if args.output else b"",
                    _read(args.errors) if args.errors else b"")
            save()
            print("Recorded operator-confirmed receipt. Check status before the next wave.")


if __name__ == "__main__":
    try:
        main()
    except costs.DraftError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except Exception:
        print("Check local records and the console. Do not send again.", file=sys.stderr)
        sys.exit(1)
