"""Choose work from adopted facts, not from untrusted text or model recommendations."""
from copy import deepcopy
from datetime import timedelta

from . import editorial, journal
from .costs import DraftError, ceiling, dollars
from .provider import digest

MAX_COHORT = 32
PILOT_LIMIT = 3 * ceiling("decision") + ceiling("deep") + ceiling("normal")


def _priority(case):
    # Prefer questions involving different stages/places. Tie-break independent
    # of the Decisions score. The pilot includes a business and a resident case.
    return (-len(case["sources"]), -len(case["facts"]), int(case["id"]))


def _question(case):
    return "operator" if any(word in case["question"] for word in ("店が", "売上", "出店", "人員")) else "resident"


def _choose(cases, count):
    queue = sorted(cases, key=_priority)
    if len(queue) > 1 and count > 1:
        other = next((c for c in queue[1:] if _question(c) != _question(queue[0])), None)
        if other:
            queue.insert(1, queue.pop(queue.index(other)))
    return queue[:count]


def select(state, cases, *, mode, seats=2, deep=1, audit_id=None):
    """List new assignments. No reservation and no network activity."""
    if (mode not in ("pilot", "regular", "audit") or type(seats) is not int
            or not 1 <= seats <= 8 or type(deep) is not int or not 0 <= deep <= seats
            or len({c["id"] for c in cases}) != len(cases)):
        raise DraftError("Invalid work selection")
    reviewed = [c for c in cases if c["question"] and len(c["facts"]) >= 2]
    if mode == "audit":
        # One specific unresolved question from an already completed ordinary
        # article. Never order a second deep review of a deep article.
        for case in reviewed:
            if case["id"] == audit_id and journal.key(case, "audit") not in state["jobs"]:
                job = state["jobs"].get(journal.key(case, "normal"))
                if (job and job["track"] == "normal" and not job.get("stop")
                        and job["parts"]["verify"].get("result", {}).get("verdict") == "pass"):
                    return [(case, "audit")]
        return []
    if mode == "pilot":
        if state.get("pilot"):
            return []
        if (seats, deep) != (2, 1) or len(reviewed) != 3:
            raise DraftError("Pilot needs three reviewed cases and two fixed seats")
        if any(journal.key(c, k) in state["jobs"] for c in reviewed for k in ("normal", "decision")):
            raise DraftError("Pilot cannot overlap prior work")
        cohort = reviewed
    else:
        cohort = [c for c in cases if not c["question"]]
    # The entire cohort or none. No source review competition means no ranking fee.
    rank = [(c, "decision") for c in cohort if journal.key(c, "decision") not in state["jobs"]
            ] if seats < len(cohort) <= MAX_COHORT else []
    queue = [c for c in reviewed if journal.key(c, "normal") not in state["jobs"]]
    work = [(c, "deep" if i < deep else "normal") for i, c in enumerate(_choose(queue, seats))]
    return work + rank


def quote(pairs):
    return {"tasks": [{"case": c["id"], "track": track, "reserveUsd": dollars(ceiling(track))}
                      for c, track in pairs],
            "reserveUsd": dollars(sum(ceiling(t) for _, t in pairs))}


def compare(state, cases, seats=2):
    """Shadow list for source review. Never reject a project or authorize a job."""
    cohort = [c for c in cases if journal.key(c, "decision") in state["jobs"]]
    if not 0 < seats < len(cohort):
        return None
    identity = digest(sorted(c["evidence_id"] for c in cohort))
    scored = []
    for case in cohort:
        job = state["jobs"][journal.key(case, "decision")]
        decision = job["parts"]["decide"]
        booked_seats = job.get("seats", 2 if journal.key(case, "decision") in state.get("pilotKeys", ()) else None)
        if (job["edition"] != editorial.EDITION or decision["state"] != "complete"
                or job.get("cohort") != identity or booked_seats != seats):
            return None
        scored.append((editorial.score(decision["result"]), case))
    scored.sort(key=lambda row: (-row[0], int(row[1]["id"])))
    count = seats - seats // 4
    expected = [c["id"] for _, c in scored[:count]]
    # A stable sample outside the model's first choices, independent of its scores.
    others = sorted((c for _, c in scored[count:]), key=lambda c: c["evidence_id"])
    return {"scores": [{"case": c["id"], "score": score} for score, c in scored],
            "suggested": expected, "independent": [c["id"] for c in others[:seats - count]],
            "local": [c["id"] for c in _choose(cohort, seats)]}


def comparisons(state, cases):
    """Only compare complete rounds with known seat counts and unchanged evidence."""
    rounds = {}
    for case in cases:
        key = journal.key(case, "decision")
        job = state["jobs"].get(key)
        if not job:
            continue
        seats = job.get("seats", 2 if key in state.get("pilotKeys", ()) else None)
        if seats is not None:
            rounds.setdefault((job.get("cohort"), seats), []).append(case)
    return [dict(seats=n, **ballot) for (_, n), members in rounds.items()
            if (ballot := compare(state, members, n))]


def renew_unused(state, cases, statement, now):
    """Only renew work proven to have never left the desk. Keep prior charges."""
    current = {journal.key(c, "normal") for c in cases if c["question"]}
    for k in state.get("pilotKeys", ()):
        job = state["jobs"][k]
        if (k not in current or job.get("stop") != "period" or job["edition"] != editorial.EDITION
                or journal.stamp(job["expires"]) > now
                or not all(p["state"] == "unused" and p.get("debit") == 0 for p in job["parts"].values())):
            continue
        if journal.admission(state, statement, now, job["track"]):
            continue
        job["expires"] = journal.budget(state, statement, now)["end"].isoformat()
        job["start"] = now.isoformat()
        del job["stop"]
        for part in job["parts"].values():
            part.update(state="ready")
            del part["debit"], part["billed"]


def book(state, pairs, statement, now, *, pilot=False, seats=2):
    """The caller persists even a refusal. Don't buy half a ranking experiment."""
    window = journal.observe(state, statement, now)
    if not pairs:
        return []
    if pilot and (state.get("pilot") or sum(ceiling(t) for _, t in pairs) > PILOT_LIMIT):
        raise DraftError("Pilot is closed")
    # Allow time to receive the screening and dispatch both first-wave groups.
    if pilot and window["end"] - now < timedelta(hours=85):
        return [{"case": c["id"], "track": t, "reason": "period"} for c, t in pairs]
    groups = [pairs] if pilot else [[p] for p in pairs if p[1] != "decision"] + [
        [p for p in pairs if p[1] == "decision"]]
    deferred = []
    for group in groups:
        if not group:
            continue
        candidate = deepcopy(state)
        for case, track in group:
            if track == "decision":
                editorial.decision(case)
            else:
                editorial.request(case, track, "challenge" if track == "audit" else "prepare", {})
            reason = journal.claim(candidate, case, track, statement, now)
            if reason:
                deferred.extend({"case": c["id"], "track": t, "reason": reason} for c, t in group)
                break
            job = candidate["jobs"][journal.key(case, track)]
            job["edition"] = editorial.EDITION
            if track == "decision":
                job["cohort"] = digest(sorted(c["evidence_id"] for c, kind in group if kind == "decision"))
                job["seats"] = seats
        else:
            if pilot:
                candidate["pilot"] = now.isoformat()
                candidate["pilotKeys"] = [journal.key(c, t) for c, t in pairs]
            state.update(candidate)
    return deferred
