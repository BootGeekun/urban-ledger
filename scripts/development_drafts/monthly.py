"""Read-only editorial queue and an explicit selection for one supervised wave."""
from copy import deepcopy

from . import costs, desk, editorial, evidence, journal, provider, report


def reviewed(case):
    # Unreviewed registry items can be interesting even when there are too
    # few/many for a Decisions ballot. Never infer a question for billing.
    refs = {m[1] for s in case["facts"].values() if (m := evidence.CITATION.fullmatch(s))}
    return bool(case["question"] and len(refs) >= 2 and refs <= case["sources"].keys())


def _choices(case, job):
    if not reviewed(case):
        return []
    if job and (job["edition"] != editorial.MONTHLY or job.get("stop")):
        return []
    choices = []
    for track in ([job["track"]] if job else ["normal", "deep"]):
        steps = [s for s in costs.TRACKS[track] if
                 (desk._ready(job, s) if job else not editorial.prerequisites(track, s))]
        if not steps:
            continue
        # Bind the operator's choice to this evidence, track and wave. A
        # previous code cannot silently buy the *next* step after settlement.
        key = provider.digest([editorial.MONTHLY, journal.key(case, track), track, steps])
        choices.append({"order": key, "track": track, "steps": steps,
                        "newReserveUsd": costs.dollars(0 if job else costs.ceiling(track))})
    return choices


def blocked(state):
    return bool(state.get("handoff") or state.get("bookedGroups") or state.get("suspended")
                or any(p["state"] in {"sending", "sent", "unknown"}
                       for j in state["jobs"].values() for p in j["parts"].values()))


def overview(state, cases, now, statement=None):
    """Show every source lead and prior job, regardless of screening quota."""
    live = {c["id"]: c for c in cases}
    if len(live) != len(cases):
        raise costs.DraftError("Duplicate source case")
    # Mirror stage's release of *unsent* expired or withdrawn items in the
    # projection only. A queue lookup must never write to the ledger.
    state = deepcopy(state)
    pending = journal.held(state, now)[1]
    if not state.get("handoff"):
        desk.Desk(state, lambda: None, None, cases, now=lambda: now).expire()
    jobs = state["jobs"]
    result = journal.snapshot(state, now)
    result["projectedReleaseUsd"] = costs.dollars(pending - journal.held(state, now)[1])
    space = journal.budget(state, statement, now) if statement is not None else None
    result["availableUsd"] = costs.dollars(space["available"]) if space else None
    result["dryRun"] = True
    result["needsReconciliation"] = blocked(state)
    result["ordersToCheck"] = [
        {"inputSha256": sha, "submitBy": group["submitBy"], "reservedUsd": group["reserveUsd"],
         "outputReceived": bool(group.get("out")), "unsettled": sorted(
             cid for cid, (k, s) in group["members"].items() if "debit" not in jobs[k]["parts"][s])}
        for sha, group in state.get("operator", {}).items() if not report.reconciled(state, group)]
    result["priorEvidenceToCheck"] = sorted({j["case"] for j in jobs.values()
                                             if j["track"] not in {"district", "revision"}
                                             and not desk._current(j, live)}, key=int)
    result["cases"] = []
    in_progress = {k for k, j in jobs.items() if any("debit" not in p for p in j["parts"].values())}
    comparisons = {jobs[k]["priorHold"]: jobs[k] for k in state.get("comparison", ())}
    for cid, case in live.items():
        key = journal.key(case, "normal")
        job = jobs.get(key)
        score = jobs.get(journal.key(case, "decision"))
        status = report.outcome(job, case) if job else ("reviewed" if reviewed(case) else "needs-sources")
        row = {"case": cid, "name": case["name"], "area": case["area"], "status": status,
               "screening": report.outcome(score, case) if score else "not-scored",
               "priorVersion": cid in result["priorEvidenceToCheck"],
               "choices": _choices(case, job)}
        if key in comparisons:
            row["comparisonStatus"] = report.outcome(comparisons[key], case)
        article = comparisons.get(key, job)
        if article:
            final = article["parts"].get("write", {}).get("result")
            row["editorialChecks"] = editorial.review_notes(case, final)
        for choice in row["choices"]:
            # Final checks also include the actual order's 20-minute window.
            reason = None
            if result["needsReconciliation"] or (in_progress and key not in in_progress):
                reason = "check-prior"
            elif not space:
                reason = "statement-required"
            elif space["over"] or space["defer"]:
                reason = "check-costs"
            elif not job:
                reason = journal.admission(state, statement, now, choice["track"])
            elif any(not desk._time_left(job, s, space["end"], now) for s in choice["steps"]):
                reason = "period"
            choice["deferred"] = reason
        result["cases"].append(row)
    return result


def select(state, cases, statement, now, order):
    orders = [order] if isinstance(order, str) else order
    if not isinstance(orders, list) or not 1 <= len(orders) <= 8 or len(set(orders)) != len(orders):
        raise costs.DraftError("Select one to eight distinct order codes")
    available = overview(state, cases, now, statement)
    selected = {}
    for case, row in zip(cases, available["cases"]):
        for choice in row["choices"]:
            if choice["order"] not in orders:
                continue
            if choice["deferred"]:
                raise costs.DraftError("Check outstanding work, statement and available budget")
            track = choice["track"]
            key = journal.key(case, track)
            if key in selected:
                raise costs.DraftError("Choose only one track per article")
            if key not in state["jobs"]:
                if journal.claim(state, case, track, statement, now):
                    raise costs.DraftError("Cannot reserve a new article")
                state["jobs"][key]["edition"] = editorial.MONTHLY
            selected[key] = (case, track)
    if len(selected) != len(orders):
        raise costs.DraftError("Review the current queue and choose a new order code")
    return selected
