"""Build a private, evidence-linked article edition from adopted observations."""
import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import tarfile

from draft_regional_insight import compact, state_path
from insights.project_analysis import fingerprint
from insights.inputs import digest
from insights.project_candidates import _strict_json
from insights.project_followup import load_previous
from insights.projects import ROOT, private_location

from . import adoption, checkpoint, follow_budget
from .panel import Assisted, Panel
from .records import inventory
from .report import build_report
from .state import last_entry, require_continuity, single_writer
from .tracking import References, project


def _editorial(args):
    edition = args.edition / "review.json"
    files = [edition, args.cases, args.edition / "trace.json", args.edition / "fingerprints.json"]
    content = [checkpoint.read_private(p) for p in files]
    previous, trace = load_previous(args.edition)
    if previous != _strict_json(content[0]) or trace != _strict_json(content[2]):
        raise ValueError("Editorial inputs changed while reading")
    cases = _strict_json(content[1])
    if any("citationDigest" not in entry for entry in trace.values()):
        # Compatibility with older sealed editions. The pre-existing receipt
        # must cover all four inputs, including the precise row selections.
        folder = args.edition.parent
        receipt = checkpoint.read_private(folder / "SHA256SUMS").decode().splitlines()
        for path, body in zip(files, content):
            name = path.relative_to(folder).as_posix()
            if [line for line in receipt if line.endswith("  " + name)] != [sha256(body).hexdigest() + "  " + name]:
                raise ValueError("Unpinned legacy observation selectors")
    else:
        for spec in cases["projects"]:
            if trace[spec["id"]]["citationDigest"] != fingerprint(spec["evidence"]):
                raise ValueError("A row selector or an expected value changed")
    return (content[0], cases, trace), digest([sha256(b).hexdigest() for b in content])


def _panel(stack, directory, trial):
    if directory is None:
        return None
    private_location(directory, ROOT)
    if not trial:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        stack.enter_context(single_writer(directory / "round"))
    return Panel(directory, verify=trial)


def _token(tree, software, edition, panel, account):
    # Check these inputs before expanding any archive. The full tree and
    # continuity checks still run before every new vote and edition.
    db, uid = account
    version = None
    if panel:
        version = digest([(p.name, sha256(checkpoint.read_private(p)).hexdigest())
                          for p in sorted(panel.directory.glob("*.json"))
                          if p.name == "inputs.json" or p.name.endswith((".answers.json", ".questions.json"))])
    return digest([tree, software, edition, uid, version, follow_budget.version(db)])


def _month():
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _skip(old, token, execute):
    if not old or old["token"] != token:
        return False
    counts = old["counts"]
    # A past, reconciled failure stays in the report. Only a live budget hold
    # suspends unrelated calls, and a change to that hold invalidates the token.
    if not execute or not counts["pending"]:
        return True
    if counts["blocked"]:
        return old["month"] == _month()
    # Continue only a queue interrupted by the request limit.
    return not old.get("resume", False)


def _delta(previous, refs, report, tracking, voter):
    identities = {k: v["fingerprint"] for k, v in report["records"].items()}
    candidates = {r["caseId"] for r in report["decisions"] + report["locationDecisions"]}
    before = previous["identities"] if previous else {}
    edited = refs.delta(previous)
    pairs = candidates - set(previous["candidates"] if previous else ())
    events = {
        "new": sorted(identities.keys() - before.keys()) if previous else [],
        "retired": sorted(before.keys() - identities.keys()),
        "identity": sorted(k for k in identities.keys() & before.keys() if identities[k] != before[k]),
        "content": {k: sorted(reasons) for k, reasons in sorted(edited.items())},
        "candidateInputs": sorted(pairs) if previous else [],
        "recheck": [r["id"] for r in tracking["projects"] if r["status"] == "recheck"],
    }
    summary = report["summary"]
    counts = {"initial": previous is None, "articles": len(tracking["projects"]), "rows": len(identities),
              **{k: len(v) for k, v in events.items()}, "sent": voter.sent, "blocked": voter.blocked,
              "pending": summary["pendingPairs"] + summary["pendingLocations"],
              "failed": summary["failedPairs"] + summary["failedLocations"],
              "verified": summary["voteStates"].get("verified", 0)}
    return identities, sorted(candidates), {"visibility": "private_review", "counts": counts, "events": events}


def _publish(args, root, snapshot, previous, panel, account, software, editorial):
    revision, tree = snapshot
    (payload, spec, trace), edition = editorial
    db, uid = account
    args.stage = "history"
    if previous:
        require_continuity(root, previous)
    if panel:
        panel.check_history(root)
    if db:
        require_continuity(root, last_entry(db))
    if previous and previous["panel"] and (not panel or previous["panel"] != panel.round_id):
        raise ValueError("Vote archive changed")
    data = inventory(root)
    args.stage = "citations"
    refs = References(root, data, payload, spec, trace)
    # No API call before the adopted input, private article and prior history
    # have all passed validation. Rebuild the graph even for one new candidate.
    args.stage = "matching"
    enabled = db is not None and not follow_budget.suspended(db)
    api = follow_budget.RefreshVoter(
        db, key=os.environ["OPENAI_API_KEY"] if enabled else None, limit=args.max_requests if enabled else 0,
        before_send=lambda: follow_budget.bind(db, args.work / "ledger.json", uid))
    voter = Assisted(panel, api) if panel and db else panel or api
    method = ("assisted" if panel else "ledger") if db else "panel" if panel else "rules"
    report = build_report(data, voter)
    if panel:
        report["panelId"] = panel.round_id
    report["inputStatus"] = "private_refresh"
    args.stage = "articles"
    initial = previous["baselines"] if previous else None
    tracking, baselines = project(refs, report, revision, mode=args.mode, matched_by=method, baselines=initial)
    tracking["checkedAt"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    identities, candidates, diff = _delta(previous, refs, report, tracking, api)
    args.stage = "reader"
    diff["counts"]["billingHeld"] = follow_budget.suspended(db)
    with checkpoint.build(args.work, args.app, args.edition / "review.json", tracking, report, diff) as version:
        args.stage = "revalidate"
        latest, latest_tree = adoption.snapshot(ROOT, trial=args.trial, paid=args.execute)
        if latest != revision:
            adoption.git(ROOT, "merge-base", "--is-ancestor", revision, latest)
        if (latest_tree != tree or adoption.implementation(ROOT, args.app) != software
                or _editorial(args)[1] != edition):
            raise ValueError("Inputs moved before publishing the private reader")
        args.stage = "activate"
        if panel:
            if Panel(args.panel, verify=True).answers != panel.answers:
                raise ValueError("A local reviewer added an answer during assembly")
            if not db and not args.trial:
                panel.save(data["sources"])
        checkpoint.publish(args.work, version, {
            "mode": args.mode, "revision": revision, "edition": edition, "panel": panel.round_id if panel else None,
            "ledger": uid, "token": _token(tree, software, edition, panel, account), "sources": data["sources"],
            "month": _month(), "resume": api.resume,
            "identities": identities, "candidates": candidates, "baselines": baselines,
            "complete": report["summary"]["complete"], "counts": diff["counts"],
            "builtAt": datetime.now(timezone.utc).isoformat(),
        })
    return {"result": "built", **diff["counts"]}


def refresh(args, *, installed=None):
    if os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted":
        raise ValueError("Use a persistent private host, never CI")
    if args.execute and (args.trial or not os.environ.get("OPENAI_API_KEY")):
        raise ValueError("Paid refresh needs an authorized main program and a private API key")
    args.stage = "workspace"
    with checkpoint.workspace(args.work) as previous, ExitStack() as stack:
        args.stage = "software"
        software = adoption.implementation(ROOT, args.app)
        if installed and installed != software:
            raise ValueError("Restart the reader after an upgrade")
        args.stage = "edition"
        editorial = _editorial(args)
        args.stage = "main"
        current = adoption.snapshot(ROOT, trial=args.trial, paid=args.execute)
        if previous:
            adoption.git(ROOT, "merge-base", "--is-ancestor", previous["revision"], current[0])
            if previous["mode"] != args.mode or previous["ledger"] and not args.execute:
                raise ValueError("Keep trial, operating and paid workspaces separate")
        args.stage = "panel"
        panel = _panel(stack, args.panel, args.trial)
        args.stage = "budget"
        account = follow_budget.open_ledger(stack, args.work, previous, state_path()) if args.execute else (None, None)
        token = _token(current[1], software, editorial[1], panel, account)
        if _skip(previous, token, args.execute):
            return {"result": "unchanged", "sent": 0, "billingHeld": follow_budget.suspended(account[0]),
                    **{k: previous["counts"][k] for k in ("pending", "failed", "recheck")}}
        args.stage = "archive"
        with adoption.materialize(ROOT, current[0], args.work) as data:
            return _publish(args, data, current, previous, panel, account, software, editorial)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("work", "app", "edition", "cases", "panel"):
        parser.add_argument("--" + name, type=lambda s: Path(s).expanduser().absolute(), required=name != "panel")
    parser.add_argument("--execute", action="store_true", help="Pay for missing votes only, on an adopted installation")
    parser.add_argument("--max-requests", type=int, default=12)
    parser.add_argument("--trial", action="store_true", help="Offline simulation using committed HEAD, in a separate workspace")
    parser.add_argument("--watch", action="store_true", help="Stay in the foreground and check main every three hours")
    args = parser.parse_args(argv)
    args.mode = "trial" if args.trial else "adopted"
    if args.max_requests < 1 or args.trial and (args.execute or args.watch):
        parser.error("Use positive limits and keep local simulations offline")
    os.umask(0o077)
    installed = None
    while True:
        args.stage = "configuration"
        try:
            if installed is None:
                installed = adoption.implementation(ROOT, args.app)
            result = refresh(args, installed=installed)
            print(compact({"at": datetime.now(timezone.utc).isoformat(), **result}), flush=True)
            code = 2 if result["failed"] or result["pending"] or result["billingHeld"] else 0
        except (OSError, TypeError, KeyError, IndexError, ValueError, AttributeError, sqlite3.Error,
                subprocess.SubprocessError, RuntimeError, tarfile.TarError, EOFError):
            # A traceback can contain paths to unpublished drafts or source fragments.
            print(compact({"at": datetime.now(timezone.utc).isoformat(), "result": "failed",
                           "stage": args.stage}), file=sys.stderr, flush=True)
            code = 1
        if not args.watch:
            return code
        time.sleep(3 * 60 * 60)


if __name__ == "__main__":
    sys.exit(main())
