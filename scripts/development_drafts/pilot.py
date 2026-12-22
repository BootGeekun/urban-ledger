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


def issue(folder, state, save, cases, mode, statement, *, order=None, allow_rewrite=False, recover=False):
    if recover and mode != "district-read":
        raise DraftError("Only a signed read can recover a private response")
    if state.get("handoff"):
        raise DraftError("Use receive to reconcile the existing reservation")
    sha, number = latest()
    work = desk.Desk(state, save, None, cases, now=desk.clock)
    if mode not in handoff.DISTRICT:
        work.expire()
    if mode not in handoff.READ_ONLY:
        work._observe(statement)
    address = folder / "pilot"
    certificate = (address / "receipt.b64").read_text().strip()
    # Validate the local signing and receipt material before committing any
    # new reservations. Persist the budget observation even on refusal.
    candidate = deepcopy(state)
    if mode == "screen" and not candidate.get("pilot"):
        if desk.Desk(candidate, lambda: None, None, cases, now=desk.clock).reserve(statement, "pilot"):
            raise DraftError("Pilot does not fit current budget or period")
    if mode in handoff.DISTRICT:
        from . import bridge
        ticket = bridge.book(candidate, mode, order, statement, sha, number, desk.clock(), certificate,
                             allow_rewrite=allow_rewrite)
        bridge.validate(ticket)
    else:
        ticket = handoff.authorize(candidate, cases, mode, statement, sha, number, desk.clock(), certificate)
    envelope = handoff.sign(address, ticket)
    handoff.check_signature(envelope, handoff.pin())
    encoded = base64.b64encode(packed(envelope).encode()).decode()
    state.update(candidate)
    save()  # All future spenders stop here until we receive this exact reply.
    github(f"actions/workflows/{WORKFLOW}/dispatches",
           {"ref": "main", "inputs": {"operation": "receipt" if recover else "pilot", "order": encoded}})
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
        if ticket["mode"] in handoff.READ_ONLY:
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
        if ticket["mode"] in handoff.DISTRICT:
            from . import bridge
            bridge.accept(candidate, receipt, desk.clock())
        else:
            handoff.accept(candidate, cases, receipt, desk.clock())
        path = address / f"{run['id']}-{sha256(blob).hexdigest()}.der"
        if not path.exists():
            with path.open("xb") as stream:
                stream.write(blob)
    except Exception:
        if ticket["mode"] in handoff.READ_ONLY:
            del state["handoff"]
            save()
            raise DraftError("Read receipt unavailable. A fresh read is safe") from None
        raise
    state.clear()
    state.update(candidate)
    save()
    if ticket["mode"] in handoff.DISTRICT:
        summary = bridge.status(state, desk.clock())
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        if summary["unconfirmed"]:
            raise DraftError("Unknown cost or missing receipt. Do not repeat the request")
    else:
        print(json.dumps(report.summary(state, cases, desk.clock()), ensure_ascii=False, indent=2))
    if receipt.get("stopped") in ("preflight", "preflight-timeout"):
        raise DraftError("Cannot confirm file retrieval. No generation attempted. Check the Batch option separately")
    if receipt.get("stopped"):
        raise DraftError("Partial receipt recorded. Check balances before continuing")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("enroll", "screen", "submit", "read", "receive", "standard", "district-status", "district-local-read", *handoff.DISTRICT))
    parser.add_argument("--recover", action="store_true", help="GET one matching receipt using its private reference")
    parser.add_argument("--order", action="append", help="One district order, repeat up to eight for Batch")
    parser.add_argument("--allow-rewrite", action="store_true")
    parser.add_argument("--statement", type=Path)
    parser.add_argument("--archive", type=Path, help="Original GitHub artifact ZIP for receive")
    args = parser.parse_args()
    if args.recover and args.mode != "district-read":
        parser.error("Only district-read takes --recover")
    if args.archive and args.mode != "receive":
        parser.error("Only receive takes an artifact ZIP")
    if bool(args.statement) != (args.mode in ("screen", "submit", "standard", "district-8h", "district-batch", "revision-trial", "revision-transfer")):
        parser.error("Only new spending requires --statement")
    if args.mode in {"district-8h", "district-batch"}:
        if not args.order or len(args.order) > (1 if args.mode == "district-8h" else 8):
            parser.error("Use one --order for 8h or one to eight for Batch")
        if args.mode == "district-8h":
            args.order = args.order[0]
    elif args.order or args.allow_rewrite:
        parser.error("Only new district orders can use --order or --allow-rewrite")
    os.umask(0o077)
    folder = journal.private_dir()
    if args.mode == "district-status":
        from . import bridge
        with journal.open_book(folder) as (state, _):
            print(packed(bridge.status(state, desk.clock())))
        return
    with journal.open_book(folder, write=True) as (state, save), single_writer(folder):
        receiving = args.mode == "receive" and state.get("handoff", {}).get("mode") in handoff.DISTRICT
        cases = ([] if args.mode in handoff.DISTRICT or receiving or args.mode == "district-local-read"
                 else evidence.load_cases(journal.ROOT))
        if args.mode == "district-local-read":
            from . import bridge, provider
            bridge.local_read(state, provider.OpenAI.local(), desk.clock)
            save()
            print(packed(bridge.status(state, desk.clock())))
        elif args.mode == "enroll":
            certificate = handoff.recipient(folder / "pilot")
            print(sha256(base64.b64decode(certificate)).hexdigest())
        elif args.mode == "receive":
            receive(folder, state, save, cases, args.archive)
        else:
            statement = None
            if args.statement:
                journal.private_location(args.statement, journal.ROOT)
                statement = parse_json(args.statement.read_bytes())
            issue(folder, state, save, cases, args.mode, statement, order=args.order,
                  allow_rewrite=args.allow_rewrite, recover=args.recover)


if __name__ == "__main__":
    try:
        main()
    except DraftError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except Exception:
        print("Verify the local book and the authorized run. Do not resubmit.", file=sys.stderr)
        sys.exit(1)
