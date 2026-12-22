"""Print totals only. Private copies of checked, current readings stay off Git."""
import os

from . import editorial, journal, planner
from .costs import dollars
from .provider import packed


def outcome(job, case):
    if not case or case["evidence_id"] != job["evidence"] or job["edition"] not in editorial.EDITIONS:
        return "withdrawn"
    parts = job["parts"]
    if any(p.get("usage", {}).get("overrun") for p in parts.values()):
        return "overrun"
    if any(p["state"] in {"unknown", "sending"} for p in parts.values()):
        return "unconfirmed"
    if job.get("stop"):
        return job["stop"]
    if any(p["state"] != "complete" for p in parts.values()):
        return "waiting"
    if job["track"] == "decision":
        return "scored"
    for step, part in parts.items():
        if (not editorial.valid(case, step, part["result"], edition=job["edition"])
                or part["result"]["verdict"] == "hold"):
            return "validation"
    return "private-review"


def reconciled(state, group):
    return group["state"] == "closed" and all(
        "debit" in state["jobs"][key]["parts"][step] for key, step in group["members"].values())


def summary(state, cases, now, *, private=False):
    lookup = {c["id"]: c for c in cases}
    result = journal.snapshot(state, now)
    result["pendingHandoff"] = state.get("handoff", {}).get("mode")
    if private:
        result["sourceReviewComparison"] = planner.compare(state, cases)
        result["sourceReviewComparisons"] = planner.comparisons(state, cases)
    result["batches"] = [
        {"status": g.get("providerStatus", g["state"]), "requests": len(g["members"]),
         "elapsedSeconds": g.get("elapsedSeconds"), "reconciled": reconciled(state, g)}
        for g in state["groups"].values()]
    for group in state.get("operator", {}).values():
        result["batches"].append({
            "channel": "dashboard", "status": group["state"], "requests": len(group["members"]),
            "submitBy": group.get("submitBy"), "outputReceived": bool(group.get("out")),
            "resolution": group.get("resolution"),
            "reconciled": reconciled(state, group),
        })
    result["tasks"] = []
    for job in state["jobs"].values():
        case = lookup.get(job["case"])
        # Never attach a personal-action prompt to a separate district reading.
        # Only the private district review can verify its local statistics.
        status = ("district-record" if job["track"] in {"district", "revision"}
                  else outcome(job, case))
        parts = job["parts"]
        task = {"case": job["case"], "track": job["track"], "status": status, "edition": job["edition"],
                "estimatedUsd": dollars(sum(p.get("debit", 0) for p in parts.values())),
                "heldUsd": dollars(sum(p["reserve"] for p in parts.values() if "debit" not in p)),
                "started": job["start"], "steps": {}}
        for step, part in parts.items():
            detail = {name: part[name] for name in ("state", "transport", "channel", "elapsedMs", "billed", "usage")
                      if name in part}
            if "usage" in detail:
                usage = dict(detail["usage"])
                usage["estimatedUsd"] = dollars(usage.pop("estimated"))
                detail["usage"] = usage
            if private and status not in {"withdrawn", "district-record"} and part.get("result"):
                detail["result"] = part["result"]
            task["steps"][step] = detail
        if private and status not in {"withdrawn", "district-record"}:
            task["sourceEvidence"] = case
            if "write" in parts:
                task["editorialChecks"] = editorial.review_notes(case, parts["write"].get("result"))
        if status == "district-record":
            task["status"] = job.get("stop") or status
        result["tasks"].append(task)
    return result


def export(state, cases, now, folder):
    # Never stream response text to public CI logs or a repository path.
    path = folder / now.strftime("review-%Y%m%dT%H%M%S%fZ.json")
    payload = packed(summary(state, cases, now, private=True)).encode()
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(payload)
    return path.name
