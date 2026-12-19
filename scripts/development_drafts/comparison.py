"""One optional, isolated wording comparison for the original held pilot.

Old verdicts and receipts remain immutable. No model, timer or repeated call to
the ordinary submission path can order this comparison.
"""
from datetime import timedelta

from . import costs, editorial, journal, planner, provider


def _parts(track):
    parts = {}
    for step in costs.TRACKS[track]:
        limit = editorial.input_limit(step, editorial.CONDITIONAL)
        parts[step] = {"state": "ready", "inputLimit": limit, "reserve": costs.reserve(step, inputs=limit)}
    return parts


def _held(case, job):
    if job.get("stop") != "editorial-hold":
        return False
    for step, part in job["parts"].items():
        if step not in ("prepare", "challenge"):
            if part["state"] != "unused" or part.get("debit") != 0:
                return False
            continue
        result = part.get("result")
        if (part["state"] != "complete" or part.get("channel") != "operator-confirmed"
                or not part.get("debit") or part.get("usage", {}).get("estimated") != part["debit"]
                or not 0 < part["debit"] <= part["reserve"]
                or not editorial.valid(case, step, result) or result["verdict"] != "hold"):
            return False
    return True


def select(state, original, space, now, *, start):
    """Return first-edition selections, or the separate, one-shot comparison keys."""
    if not start and "comparison" not in state:
        return original
    if space["defer"]:
        raise costs.DraftError("Settle outstanding costs before a comparison wave")
    if start and ("comparison" in state or space["end"] - now < timedelta(hours=85) or space["pending"]):
        raise costs.DraftError("Need one closed pilot, sufficient time and settled costs")
    selected, new = {}, {}
    paid = 0
    for key, (case, track) in original.items():
        job = state["jobs"][key]
        if (job["edition"] != editorial.EDITION or job["case"] != case["id"]
                or job["track"] != track or job["evidence"] != case["evidence_id"]
                or set(job["parts"]) != set(costs.TRACKS[track])):
            raise costs.DraftError("Original trial changed")
        if track == "decision":
            if job["parts"]["decide"]["state"] != "complete":
                raise costs.DraftError("Missing screening")
        elif track in ("normal", "deep") and _held(case, job):
            new_key = provider.digest([key, editorial.CONDITIONAL])
            selected[new_key] = (case, track)
            if start:
                new[new_key] = {
                    "case": case["id"], "evidence": case["evidence_id"], "track": track,
                    "edition": editorial.CONDITIONAL, "priorHold": key, "start": now.isoformat(),
                    "expires": space["end"].isoformat(), "parts": _parts(track),
                }
        else:
            raise costs.DraftError("Comparison requires holds on all first-wave drafts")
        paid += sum(p["debit"] for p in job["parts"].values())
    if sorted(t for c, t in selected.values()) != ["deep", "normal"]:
        raise costs.DraftError("Incomplete trial")
    if start:
        required = sum(p["reserve"] for j in new.values() for p in j["parts"].values())
        if (new.keys() & state["jobs"].keys() or required > space["available"]
                or paid + required > planner.PILOT_LIMIT):
            raise costs.DraftError("Comparison exceeds remaining pilot or monthly limit")
        state["jobs"].update(new)
        state["comparison"] = sorted(new)
    if (sorted(selected) != state["comparison"]
            or any(state["jobs"][key]["edition"] != editorial.CONDITIONAL for key in selected)):
        raise costs.DraftError("Comparison changed")
    return selected
