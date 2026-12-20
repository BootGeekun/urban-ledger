"""Book locally before one Actions dispatch. Import only that run's private receipt."""
import argparse
import base64
from hashlib import sha256
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

from . import desk, evidence, handoff, journal, report
from .__main__ import single_writer
from .costs import DraftError
from .provider import packed, parse_json

OWNER = "BootGeekun"
REPOSITORY = OWNER + "/urban-ledger"
WORKFLOW = "development-drafts.yml"


def github(path, payload=None, *, raw=False):
    command = ["gh", "api", "--hostname", "github.com", f"repos/{REPOSITORY}/{path}"]
    if payload:
        command.extend(["--method", "POST", "--input", "-"])
    result = subprocess.run(command, capture_output=True, timeout=65,
                            input=packed(payload).encode() if payload else None)
    if result.returncode:
        raise DraftError("GitHub request not confirmed. Do not repeat a dispatch")
    if not payload:
        return result.stdout if raw else parse_json(result.stdout)


def latest():
    sha = github("commits/main")["sha"]
    # Use the same trusted code for building and receiving. A runner also checks
    # its own SHA, so a push between reading main and dispatch cannot substitute it.
    if (subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=journal.ROOT).decode().strip() != sha
            or subprocess.check_output(["git", "status", "--porcelain"], cwd=journal.ROOT)):
        raise DraftError("Use a clean checkout of current main")
    runs = github(f"actions/workflows/{WORKFLOW}/runs?per_page=20")["workflow_runs"]
    return sha, 1 + max((r["run_number"] for r in runs), default=0)


def get_run(ticket):
    runs = github(f"actions/workflows/{WORKFLOW}/runs?per_page=100")["workflow_runs"]
    matches = [r for r in runs if r["run_number"] == ticket["number"]]
    if len(matches) != 1:
        raise DraftError("Wait for the authorized workflow number")
    run = matches[0]
    if (run["event"] != "workflow_dispatch" or run["head_branch"] != "main"
            or run["path"] != f".github/workflows/{WORKFLOW}" or run["head_sha"] != ticket["sha"]
            or run["run_attempt"] != 1 or run["actor"]["login"] != OWNER or run["triggering_actor"]["login"] != OWNER
            or run["head_repository"]["full_name"] != REPOSITORY):
        raise DraftError("Unexpected workflow origin")
    return run


def download(run_id, archive_file=None):
    files = github(f"actions/runs/{run_id}/artifacts")["artifacts"]
    record, = [x for x in files if x["name"] == "private-receipt" and not x["expired"]]
    if record["workflow_run"]["id"] != run_id or record["size_in_bytes"] > 4_400_000:
        raise DraftError("Unexpected receipt archive")
    if archive_file is None:
        zip_data = github(f"actions/artifacts/{record['id']}/zip", raw=True)
    else:
        # Some runners cannot follow the artifact storage redirect. A ZIP
        # downloaded through GitHub is still checked against the exact run.
        journal.private_location(archive_file, journal.ROOT)
        if not archive_file.is_file() or archive_file.stat().st_size != record["size_in_bytes"]:
            raise DraftError("Unexpected local receipt size")
        with archive_file.open("rb") as stream:
            zip_data = stream.read(4_400_001)
    if "sha256:" + sha256(zip_data).hexdigest() != record["digest"]:
        raise DraftError("Artifact did not match GitHub")
    with ZipFile(io.BytesIO(zip_data)) as archive:
        info, = archive.infolist()
        if info.filename != "receipt.der" or info.file_size > 4_194_304:
            raise DraftError("Unexpected receipt file")
        return archive.read(info)


def issue(folder, state, save, cases, mode, statement):
    if state.get("handoff"):
        raise DraftError("Use receive to reconcile the existing reservation")
    sha, number = latest()
    work = desk.Desk(state, save, None, cases, now=desk.clock)
    work.expire()
    if mode != "read":
        work._observe(statement)
    address = folder / "pilot"
    certificate = (address / "receipt.b64").read_text().strip()
    # Validate the local signing and receipt material before committing any
    # new reservations. Persist the budget observation even on refusal.
    candidate = deepcopy(state)
    if mode == "screen" and not candidate.get("pilot"):
        if desk.Desk(candidate, lambda: None, None, cases, now=desk.clock).reserve(statement, "pilot"):
            raise DraftError("Pilot does not fit current budget or period")
    ticket = handoff.authorize(candidate, cases, mode, statement, sha, number, desk.clock(), certificate)
    envelope = handoff.sign(address, ticket)
    handoff.check_signature(envelope, handoff.pin())
    encoded = base64.b64encode(packed(envelope).encode()).decode()
    state.update(candidate)
    save()  # All future spenders stop here until we receive this exact reply.
    github(f"actions/workflows/{WORKFLOW}/dispatches",
           {"ref": "main", "inputs": {"operation": "pilot", "order": encoded}})
    print(f"Booked workflow number {number}. Use receive to check it.")


def receive(folder, state, save, cases, archive_file=None):
    ticket = state.get("handoff")
    if not ticket:
        raise DraftError("No outstanding hand-off")
    run = get_run(ticket)
    if run["status"] != "completed":
        print("Workflow is pending")
        return
    if run["conclusion"] != "success":
        if ticket["mode"] == "read":
            del state["handoff"]
            save()
            raise DraftError("Read-only hand-off failed. A fresh read is safe")
        raise DraftError("Keep reservation until execution and costs are confirmed")
    address = folder / "pilot"
    try:
        blob = download(run["id"], archive_file)
        receipt = handoff.unseal(address, blob)
        # Apply a multi-group receipt atomically. In particular a malformed
        # second group must not commit the first on a retryable read failure.
        candidate = deepcopy(state)
        handoff.accept(candidate, cases, receipt, desk.clock())
        path = address / f"{run['id']}-{sha256(blob).hexdigest()}.der"
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(blob)
    except Exception:
        if ticket["mode"] == "read":
            del state["handoff"]
            save()
            raise DraftError("Read receipt unavailable. A fresh read is safe") from None
        raise
    state.clear()
    state.update(candidate)
    save()
    print(json.dumps(report.summary(state, cases, desk.clock()), ensure_ascii=False, indent=2))
    if receipt.get("stopped"):
        raise DraftError("Partial receipt recorded. Check balances before continuing")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("enroll", "screen", "submit", "read", "receive", "standard"))
    parser.add_argument("--statement", type=Path)
    parser.add_argument("--archive", type=Path, help="Original GitHub artifact ZIP for receive")
    args = parser.parse_args()
    if args.archive and args.mode != "receive":
        parser.error("Only receive takes an artifact ZIP")
    if bool(args.statement) != (args.mode in ("screen", "submit", "standard")):
        parser.error("Only screen, submit and standard require --statement")
    os.umask(0o077)
    folder = journal.private_dir()
    cases = evidence.load_cases(journal.ROOT)
    with journal.open_book(folder, write=True) as (state, save), single_writer(folder):
        if args.mode == "enroll":
            certificate = handoff.recipient(folder / "pilot")
            print(sha256(base64.b64decode(certificate)).hexdigest())
        elif args.mode == "receive":
            receive(folder, state, save, cases, args.archive)
        else:
            statement = None
            if args.statement:
                journal.private_location(args.statement, journal.ROOT)
                statement = parse_json(args.statement.read_bytes())
            issue(folder, state, save, cases, args.mode, statement)


if __name__ == "__main__":
    try:
        main()
    except DraftError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except Exception:
        print("Verify the local book and the authorized run. Do not resubmit.", file=sys.stderr)
        sys.exit(1)
