"""Optional paid control when Batch access is unavailable. One whole article only."""
from . import batches, editorial, journal
from .costs import DraftError, TRACKS, metered
from .provider import digest


def enter(key, case, track):
    return [[key, step, digest([case["evidence_id"], editorial.EDITION, track, step])]
            for step in TRACKS[track]]


def validate(ticket, selected):
    key = ticket["requests"][0][0]
    case, track = selected[key]
    if (track not in ("normal", "deep") or ticket["parents"]
            or enter(key, case, track) != ticket["requests"]):
        raise DraftError("Expected one whole article")
    return key, case, track


def run(ticket, selected, client, clock, receipt):
    key, case, track = validate(ticket, selected)
    receipt["responses"] = {}
    prior = {}
    for step in TRACKS[track]:
        try:
            prev = {p: prior[p] for p in editorial.prerequisites(track, step)}
            row = editorial.request(case, track, step, prev)
            start = clock()
            if start >= journal.stamp(ticket["expires"]):
                receipt["stopped"] = "expired"
                break
            receipt["uncertain"] = step
            body = client.respond(row["body"], digest(["standard", key, step, row]))
            elapsed = max(0, round((clock() - start).total_seconds() * 1000))
            from .handoff import minimal
            receipt["responses"][step] = {"body": minimal(body), "elapsedMs": elapsed}
            del receipt["uncertain"]
            if metered(step, body, batch=False)["overrun"]:
                receipt["stopped"] = "overrun"
                break
            prior[step] = editorial.reading(case, step, body)
            if prior[step]["verdict"] == "hold":
                receipt["stopped"] = "editorial-hold"
                break
        except Exception as exc:
            receipt.update(stopped="standard", http=getattr(exc, "status", None))
            break
    return receipt


def accept(state, jobs, lookup, ticket, receipt, now):
    key = ticket["requests"][0][0]
    job = jobs[key]
    steps = TRACKS[job["track"]]
    data = receipt["responses"]
    if set(steps[:len(data)]) != set(data) or (len(steps) != len(data) and not receipt.get("stopped")):
        raise DraftError("Unexpected Standard sequence")
    for step in steps[:len(data)]:
        job["parts"][step].update(state="sent", elapsedMs=data[step]["elapsedMs"])
    if receipt.get("uncertain"):
        step = receipt["uncertain"]
        if len(data) >= len(steps) or step != steps[len(data)] or not receipt.get("stopped"):
            raise DraftError("Unexpected pending step")
        job["parts"][step].update(state="unknown")
    # A withdrawal detected on the first reply must not release a later charge.
    for step in steps[:len(data)]:
        batches.settle(state, job, step, data[step]["body"], lookup.get(job["case"]), now, batch=False)
    if receipt.get("stopped"):
        journal.stop(job, job.get("stop", "halted-standard"), now)
