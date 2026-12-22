"""Owner-confirmed close-out for a lost unsubmitted file or failed dashboard rows.

A dashboard export is retained locally as evidence. The digest binds the
confirmation to those bytes and is not independent proof of a provider action.
Neither close-out path creates a replacement order or a usable draft.
"""
from datetime import timedelta
from hashlib import sha256

from . import costs, journal, provider


def reconcile(state, confirmation, proof, now):
    if (type(confirmation) is not dict or confirmation.keys() !=
            {"inputSha256", "evidenceSha256", "checkedAt", "outcome", "confirmed", "failedChargesUsd"}
            or confirmation["confirmed"] is not True or not proof.strip()
            or confirmation["evidenceSha256"] != sha256(proof).hexdigest()
            or confirmation["inputSha256"] == confirmation["evidenceSha256"]
            or not isinstance(confirmation["failedChargesUsd"], dict)):
        raise costs.DraftError("Confirm the matching private dashboard record")
    key = confirmation["inputSha256"]
    group = state.get("operator", {}).get(key)
    if (not group or group.get("resolution") or state.get("handoff") or any(
            g.get("evidence") == confirmation["evidenceSha256"] for g in state["operator"].values())):
        raise costs.DraftError("Check unresolved dashboard order")
    checked = journal.stamp(confirmation["checkedAt"])
    if (not timedelta(0) <= now - checked <= timedelta(hours=24)
            or state.get("last") and journal.stamp(state["last"]) > now):
        raise costs.DraftError("Use current evidence for this decision")
    charges = confirmation["failedChargesUsd"]
    mode = confirmation["outcome"]
    if mode == "never-submitted":
        if (group["state"] != "awaiting-console" or checked < journal.stamp(group["submitBy"])
                or group.get("out") or charges):
            raise costs.DraftError("Only expired files confirmed never submitted can close without usage")
        expected = "sending"
    elif mode == "failed-settled":
        if (group["state"] != "closed" or not group.get("errorDigest")
                or checked < journal.stamp(group["collected"])):
            raise costs.DraftError("Import the original success and error exports first")
        expected = "unknown"
    else:
        raise costs.DraftError("Unknown close-out method")
    affected = {}
    for cid, (k, step) in group["members"].items():
        job = state["jobs"][k]
        part = job["parts"][step]
        if mode == "failed-settled" and "debit" in part:
            continue
        if part.get("operator") != key or part["state"] != expected or "debit" in part:
            raise costs.DraftError("Cannot modify a settled or unrelated row")
        affected[cid] = job, part
    if not affected or (charges.keys() != affected.keys() and mode == "failed-settled"):
        raise costs.DraftError("Account for every failed row exactly once")
    debits = {k: costs.amount(v) for k, v in charges.items()}
    for cid, (job, part) in affected.items():
        debit = debits.get(cid, 0)
        if debit > part["reserve"]:
            state["suspended"] = True
        part.update(state="closed-unusable", debit=debit, billed=now.isoformat(), channel="owner-confirmed")
        journal.stop(job, mode, now)
    group.update(state="closed", resolution=mode, confirmation=provider.digest(confirmation),
                 checked=checked.isoformat(), evidence=confirmation["evidenceSha256"])
    state["last"] = now.isoformat()
