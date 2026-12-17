"""Compare private editorial inputs. Never refresh a story, approve it or contact a source."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re

from . import project_analysis as analysis
from .project_prose import GOALS
from .projects import ROOT, assemble, instant, private_location


READINGS = ("lead", *GOALS)
CONTEXT = ("areaCode", "areaName", "category", "title", "scope", "identity", "unknown", "watch")
INPUT_ERRORS = (OSError, KeyError, ValueError, IndexError, TypeError, AttributeError)


def _index(items):
    by_id = {item["id"]: item for item in items}
    if len(items) != len(by_id):
        raise ValueError("Repeated item in project inputs")
    return by_id


def load_previous(edition):
    review, trace, pins = (analysis.read(edition / f"{name}.json") for name in ("review", "trace", "fingerprints"))
    reports = _index(review["projects"])
    if (not reports or review["visibility"] != "private_review"
            or type(review["schemaVersion"]) is not int or review["schemaVersion"] != 1
            or set(trace) != set(reports)
            or pins != {"asOf": review["asOf"], "reports": analysis.signatures(review)}):
        raise ValueError("Expected the same private edition and its fingerprints")
    # The trace is a diagnostic aid, not an approval signature.
    for pid, report in reports.items():
        hashes = trace[pid]["evidence"]
        if (set(hashes) != set(report["sources"]) or not isinstance(trace[pid]["statistics"], dict)
                or any(not re.fullmatch("[a-f0-9]{64}", value) for value in hashes.values())):
            raise ValueError("Inconsistent evidence trace")
    return review, trace


def inspect_current(spec, selection, root, primary, as_of):
    """Run the same checks as assembly, isolating a broken input to its own project."""
    items = _index(spec["projects"])
    if (not items or items.keys() != selection.keys()
            or type(spec["schemaVersion"]) is not int or spec["schemaVersion"] != 1):
        raise ValueError("Expected current cases and exactly one selection for each")
    current, identities = {}, set()
    ledger = analysis.ProjectLedger(root / "data/published")
    for pid, case in items.items():
        failed = {"unreadable": [], "unverified": []}
        try:
            identity = selection[pid]["identity"]
            collector, record = identity["collector"], identity["record"]
            if type(record) not in (str, int) or not record or not str(record).strip():
                raise ValueError("Missing or invalid official record")
            pair = analysis.key(collector), str(record)
        except INPUT_ERRORS:
            current[pid] = failed
            continue
        # Only a well-formed pair can collide. Sharing a record is an edition-wide ambiguity.
        if pair in identities:
            raise ValueError("Duplicate official identity in current inputs")
        identities.add(pair)
        try:
            adopted = assemble({"schemaVersion": 1, "projects": [case]}, root, primary, as_of)["projects"][0]
            for ref, check in adopted["evidenceChecks"].items():
                if check["state"] != "pinned":
                    failed["unreadable" if check.get("unreadable") else "unverified"].append(ref)
            if any(failed.values()):
                current[pid] = failed
                continue
            current[pid] = analysis.project_facts(adopted, selection[pid], ledger, root, primary, as_of)
        except INPUT_ERRORS:
            # Do not copy an exception, local path or original quotation into the queue.
            current[pid] = failed
    return current


def _changed(before, after):
    return {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}


def _expired(claim, at):
    return (claim["state"] == "expired" or "expiresAt" in claim and instant(claim["expiresAt"]) <= at)


def _affected(old, claims, tables):
    # Some measurements depend on a dated claim even without a direct prose citation.
    impacted = tables | {t["id"] for t in old["comparisons"] if t.get("claimId") in claims}
    return [name for name, reading in (("lead", old["lead"]), *old["decisions"].items())
            if claims.intersection(reading["claimIds"]) or impacted.intersection(reading["tableIds"])]


def _inspect(old, audit, result, at):
    if result is None:
        return {"status": "absent"}
    if not old:
        return ({"status": "unverified", **result} if isinstance(result, dict) else {"status": "new"})

    before = _index(old["timeline"])
    expired = {k for k, c in before.items() if _expired(c, at) and
               (c["state"] != "expired" or c["role"] == "current")}
    due = instant(old["reviewBy"]) <= at or old["state"] == "needs_recheck"
    row = {"reviewDue": due, "expired": sorted(expired), "related": [], "rebind": []}
    if isinstance(result, dict):
        sources = set(result["unverified"] + result["unreadable"])
        claims, tables = set(), set()
        row.update(status="unverified", **result)
        # If the failure is outside a known source (e.g. a corrupt statistic), its scope is unknown.
        all_sections = not sources
    else:
        fact, fresh = result
        sources = _changed(audit["evidence"], fresh["evidence"]) | _changed(old["sources"], fact["sources"])
        claims = _changed(before, _index(fact["timeline"]))
        tables = _changed(_index(old["comparisons"]), _index(fact["comparisons"]))
        context = [key for key in CONTEXT if old.get(key) != fact.get(key)]
        repin = old["basis"] != fact["basis"]
        row.update(status="unchanged", basisChanged=repin, context=context, sources=sorted(sources))
        all_sections = bool(context)
        if repin or sources or claims or tables or context:
            row["status"] = "review"
    claims.update(k for k, claim in before.items() if sources.intersection(claim["evidence"]))
    claims.update(expired)
    if row["status"] == "unchanged" and (due or expired):
        row["status"] = "review"
    row.update(claims=sorted(claims), tables=sorted(tables),
               readings=list(READINGS) if due or all_sections else _affected(old, claims, tables),
               changes=[[c["before"], c["after"]] for c in old["changes"]
                        if due or all_sections or claims.intersection((c["before"], c["after"]))])
    return row


def compare(previous, trace, current, as_of):
    if as_of < instant(previous["asOf"]):
        raise ValueError("Cannot inspect before the previous edition")
    reports = _index(previous["projects"])
    rows = {pid: _inspect(reports.get(pid), trace.get(pid), current.get(pid), as_of)
            for pid in sorted(reports.keys() | current.keys())}
    for pid, report in reports.items():
        row = rows[pid]
        if row["status"] == "absent":
            continue
        for link in report["related"]:
            other = rows[link["id"]]
            # A change to another table may require re-pinning without changing the linked fact.
            if other.get("basisChanged"):
                row["rebind"].append(link["id"])
            if any(side["status"] in {"absent", "unverified"} or side["reviewDue"] or side.get("context")
                   or claim in side["claims"] for side, claim in ((row, link["here"]), (other, link["there"]))):
                row["related"].append(link["id"])
        if (row["related"] or row["rebind"]) and row["status"] == "unchanged":
            row["status"] = "review"
    return {"schemaVersion": 1, "visibility": "private_review", "kind": "project_followup",
            "previousAsOf": previous["asOf"], "asOf": as_of.isoformat(),
            "counts": dict(Counter(item["status"] for item in rows.values())), "projects": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, default=ROOT)
    for name in ("edition", "input", "selection", "primary-root", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--as-of", type=instant)
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    at = args.as_of or now
    try:
        for path in (args.edition, args.input, args.selection, args.out):
            private_location(path, args.ledger)
        previous, trace = load_previous(args.edition)
        if at > now or at < instant(previous["asOf"]):
            raise ValueError("Check time must be between the earlier review and now")
        if args.out.exists() or args.out.is_symlink():
            raise ValueError("Choose a new private queue file")
        current = inspect_current(analysis.read(args.input), analysis.read(args.selection),
                                  args.ledger, args.primary_root, at)
        queue = compare(previous, trace, current, at)
        contents = json.dumps(queue, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
        with open(args.out, "x", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)) as handle:
            handle.write(contents)
    except INPUT_ERRORS as error:
        parser.error(str(error))
    print("Private follow-up:", queue["counts"])
    if queue["counts"].get("unverified"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
