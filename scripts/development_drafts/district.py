"""Private district readings. No autonomous scheduling, publishing or resubmission."""
import argparse
from contextlib import nullcontext
from copy import deepcopy
from datetime import timedelta
import os
from pathlib import Path
import sys

from . import batches, claim_review, console, costs, desk, journal, monthly, outlook, provider, revision
from .__main__ import single_writer
from .costs import DraftError
from .provider import digest, packed


def key(case):
    # The transport is intentionally absent. A request awaiting an 8h receipt
    # must block the same article in a Dashboard file, including next month.
    return digest(["district", outlook.EDITION, case["id"], case["evidence_id"]])


def decision_key(plan, subject):
    return digest(["revision", subject, plan["payload"]])


def candidate(job):
    if job and not job.get("stop") and job["edition"] == outlook.EDITION:
        part = job["parts"]["district"]
        if part["state"] == "complete" and "debit" in part:
            article = part["result"]
            if article.get("verdict") == "candidate":
                return article
    return None


def previous(state, cid):
    jobs = (j for j in state["jobs"].values() if j["track"] == "district"
            and j["case"] == cid and candidate(j))
    return max(jobs, key=lambda j: journal.stamp(j["start"]), default=None)


def compare(state, case):
    # The most recently generated text need not be the copy readers saw.
    # Selection is local, explicit and independent of new drafts and billing.
    chosen = state.get("districtBasis", {}).get(case["id"])
    if chosen:
        origin = chosen["snapshot"]
        if origin["edition"] == outlook.EDITION:
            return revision.prepare(origin, case, chosen["article"]) | {"basis": "selected"}
    prior = previous(state, case["id"])
    if not prior:
        older = any(j["track"] == "district" and j["case"] == case["id"]
                    and j["edition"] != outlook.EDITION for j in state["jobs"].values())
        return {"status": "prior-edition" if older else "first-district-reading",
                "factCheck": True, "payload": None}
    article = candidate(prior)
    plan = revision.prepare(prior["snapshot"], case, article)
    if plan["status"] == "compare" and claim_review.findings(prior["snapshot"], article):
        return {**plan, "status": "review-prior", "basis": "editorial-hold", "payload": None}
    return {**plan, "basis": "trial"}


def _matching_job(state, case):
    """Billing identity is independent of which article the editor selected."""
    exact = state["jobs"].get(key(case))
    if exact:
        return exact
    # A name correction may change the billing key. Only the job's own
    # evidence can establish that rechecking sources is sufficient.
    same = (j for j in state["jobs"].values() if j["track"] == "district" and j["case"] == case["id"]
            and candidate(j) and j["snapshot"]["facts"] == case["facts"]
            and revision.prepare(j["snapshot"], case, candidate(j))["status"] in {"sources-only", "unchanged"})
    return max(same, key=lambda j: journal.stamp(j["start"]), default=None)


def row(state, case):
    plan = compare(state, case)
    job = _matching_job(state, case)
    item = {k: v for k, v in plan.items() if k != "payload"}
    item.update(case=case["id"], name=case["name"], reviewBy=case["reviewBy"])
    if job:
        item["record"] = job.get("stop") or job["parts"]["district"]["state"]
        if candidate(job) and job["snapshot"] != case:
            if job.get("checkedSources") == digest(case):
                item["recordReview"] = "sources-checked"
                if plan["status"] in {"unchanged", "sources-only"}:
                    item.update(status="sources-checked", factCheck=False)
            elif revision.prepare(job["snapshot"], case, candidate(job))["status"] in {"unchanged", "sources-only"}:
                item.update(recordReview="sources-only", factCheck=True)
                if plan["status"] == "unchanged":
                    item["status"] = "sources-only"
                item["checkSources"] = digest([key(case), case, job["evidence"], "checked"])
            else:
                item["factCheck"] = True
        return item
    if plan["status"] == "compare":
        k = decision_key(plan, key(case))
        decision = state["jobs"].get(k)
        if not decision:
            item["decisionOrder"] = k
        else:
            part = decision["parts"]["decide"]
            item["triage"] = part.get("result", {}).get("priority", "review")
    if plan["status"] in {"first-district-reading", "prior-edition", "compare", "too-large", "review-prior"}:
        # Bind rewrite approval to the chosen comparison too, if any.
        order = [key(case), outlook.request(case)]
        if plan.get("basis") == "selected":
            order.append(digest(state["districtBasis"][case["id"]]))
        item["order"] = digest(order)
    return item


def queue(state, cases, now):
    rows = [row(state, case) for case in cases.values()]
    missing = sorted({j["case"] for j in state["jobs"].values()
                      if j["track"] == "district" and j["case"] not in cases})
    return {**journal.snapshot(state, now), "dryRun": True, "blocked": monthly.blocked(state),
            "reservePerReadingUsd": costs.dollars(costs.reserve("district")),
            "unavailable": missing, "cases": rows}


def check_sources(state, cases, order, now):
    """Record a human source recheck. Never amend the paid input or the prose."""
    if state.get("handoff") or not order:
        raise DraftError("Wait for the private receipt or check the evidence")
    for case in cases.values():
        if row(state, case).get("checkSources") == order:
            job = _matching_job(state, case)
            job.update(checkedSources=digest(case), checkedAt=now.isoformat())
            return
    raise DraftError("No matching source-only review")


def review(state, cases):
    """A historical response may be billable even when it is no longer current."""
    results = []
    for case in cases.values():
        job = _matching_job(state, case)
        article = candidate(job)
        if not article or (job["snapshot"] != case and job.get("checkedSources") != digest(case)):
            continue
        checked = outlook.validate(case, {k: v for k, v in article.items() if k != "evidence"})
        if checked != article:
            raise DraftError("Check the private district record")
        notes = claim_review.findings(case, article)
        last = state.get("districtBasis", {}).get(case["id"])
        selected = bool(last and last["job"] == key(job["snapshot"]))
        starting = last["article"] if selected else article
        template = {"case": case["id"], "version": digest([case, article, last]),
                    "article": {k: deepcopy(v) for k, v in starting.items() if k != "evidence"}}
        results.append({"status": "editorial-hold" if notes else "private-for-review",
                        "basisTemplate": template, "basisIsSelected": selected,
                        "case": case, "article": article, "findings": notes,
                        "reader": None if notes else claim_review.reader_sections(case, article)})
    return {"edition": outlook.EDITION, "drafts": results}


def select_basis(state, cases, proposal, now):
    """Remember an edited interpretation, not approval for publication or purchases."""
    if (state.get("handoff") or not isinstance(proposal, dict)
            or proposal.keys() != {"case", "version", "article"} or not isinstance(proposal["case"], str)):
        raise DraftError("Check the private comparison draft")
    cid = proposal["case"]
    if cid not in cases:
        raise DraftError("Not an active project")
    case = cases[cid]
    current = review(state, {cid: case})["drafts"]
    if (not current or current[0]["basisTemplate"]["version"] != proposal["version"]
            or case["reviewBy"] <= now.astimezone(outlook.evidence.JAPAN).date().isoformat()):
        raise DraftError("Review the current district before selecting the article")
    article = outlook.validate(case, proposal["article"])
    if article["verdict"] != "candidate" or claim_review.findings(case, article):
        raise DraftError("Check citations, dates and concrete claims first")
    origin = _matching_job(state, case)
    state.setdefault("districtBasis", {})[cid] = {
        "job": key(origin["snapshot"]), "snapshot": deepcopy(case), "article": deepcopy(article)}


def guard(state, statement, now, step, n, hours):
    if (monthly.blocked(state) or not 1 <= n <= 8
            or any(p["state"] == "ready" for j in state["jobs"].values() for p in j["parts"].values())):
        raise DraftError("Reconcile prior work or check order count")
    space = journal.observe(state, statement, now)
    if (space["defer"] or space["over"] or space["available"] < n * costs.reserve(step)):
        raise DraftError("Not enough confirmed room")
    deadline = min(now + timedelta(minutes=20), journal.stamp(statement["as_of"]) + timedelta(days=1))
    if deadline <= now or deadline + timedelta(hours=hours) >= space["end"]:
        raise DraftError("Refresh the statement or wait for the next period")
    return deadline, space["end"]


def record(state, k, cid, step, start, end, **fields):
    if k in state["jobs"]:
        raise DraftError("Do not repeat an existing request")
    part = {"state": "sending", "sent": start.isoformat(), "reserve": costs.reserve(step)}
    state["jobs"][k] = {"case": cid, "track": "revision" if step == "decide" else "district",
                        "edition": outlook.EDITION, "start": start.isoformat(), "expires": end.isoformat(),
                        "parts": {step: part}, **fields}


def prepare(state, cases, statement, now, orders, *, allow_rewrite=False, channel="batch"):
    """The caller checkpoints the entire wave before releasing any input."""
    if (not isinstance(orders, list) or not all(type(x) is str for x in orders)
            or len(orders) != len(set(orders)) or channel not in {"batch", "actions-batch", "8h"}
            or (channel == "8h" and len(orders) != 1)):
        raise DraftError("Select each reading exactly once")
    trial = deepcopy(state)
    hours = 12 if channel == "8h" else 28
    deadline, end = guard(trial, statement, now, "district", len(orders), hours)
    choices = {i["order"]: i for i in queue(state, cases, now)["cases"] if "order" in i}
    entries = []
    for order in orders:
        entry = choices.get(order)
        if not entry or (entry["status"] != "first-district-reading" and not allow_rewrite):
            raise DraftError("Review current evidence and approve any rewrite explicitly")
        case = cases[entry["case"]]
        if deadline.astimezone(outlook.evidence.JAPAN).date().isoformat() >= case["reviewBy"]:
            raise DraftError("Review the dated evidence before booking")
        k = key(case)
        record(trial, k, case["id"], "district", now, end, evidence=case["evidence_id"],
               snapshot=deepcopy(case), channel=channel)
        entries.append((k, "district", outlook.request(case)))
    if channel == "batch":
        result = console.book_files(trial, {costs.SOL: entries}, now, deadline)
    elif channel == "actions-batch":
        result = entries, deadline
    else:
        result = entries[0], deadline
    state.update(trial)
    return result


def approve_comparison(state, cases, statement, now, order):
    for case in cases.values():
        plan = compare(state, case)
        if plan.get("payload") and order and row(state, case).get("decisionOrder") == order:
            _, end = guard(state, statement, now, "decide", 1, 1)
            record(state, order, case["id"], "decide", now, end,
                   evidence=case["evidence_id"], channel="private-comparison")
            return plan
    raise DraftError("No comparable private draft for this order")


def local_compare(state, save, cases, statement, order, client):
    plan = approve_comparison(state, cases, statement, desk.clock(), order)
    save()
    job = state["jobs"][order]
    try:
        body = client.decide(plan["payload"], order)
    except DraftError:
        batches.quarantine(job, "decide", "unconfirmed", desk.clock())
    else:
        batches.settle(state, job, "decide", body, None, desk.clock(), batch=False)
    save()
    return job["parts"]["decide"].get("result", {}).get("priority", "review")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("queue")
    sub.add_parser("confirm-sources").add_argument("--checked", required=True)
    sub.add_parser("review").add_argument("--out", type=Path, required=True)
    sub.add_parser("select-basis").add_argument("--edited", type=Path, required=True)
    batch = sub.add_parser("batch")
    batch.add_argument("--order", required=True, action="append")
    batch.add_argument("--allow-rewrite", action="store_true")
    local = sub.add_parser("compare-private")
    local.add_argument("--decision-order", required=True)
    for command in (batch, local):
        command.add_argument("--statement", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    folder = journal.private_dir()
    if args.action in {"queue", "review"}:
        cases = outlook.load(journal.ROOT)
        exists = (folder / "usage.sqlite3").exists()
        with (journal.open_book(folder) if exists else nullcontext((journal.fresh(), None))) as (state, _):
            if args.action == "queue":
                print(packed(queue(state, cases, desk.clock())))
            else:
                journal.private_location(args.out, journal.ROOT)
                with args.out.open("x", encoding="utf-8") as f:
                    f.write(packed(review(state, cases)) + "\n")
        return
    if args.action == "select-basis":
        proposal = provider.parse_json(console._read(args.edited))
        with journal.open_book(folder, write=True) as (state, save), single_writer(folder):
            select_basis(state, outlook.load(journal.ROOT), proposal, desk.clock())
            save()
        return
    if args.action == "confirm-sources":
        with journal.open_book(folder, write=True) as (state, save), single_writer(folder):
            check_sources(state, outlook.load(journal.ROOT), args.checked, desk.clock())
            save()
        return
    statement = provider.parse_json(console._read(args.statement))
    with journal.open_book(folder, write=True) as (state, save), single_writer(folder):
        cases = outlook.load(journal.ROOT)
        if args.action == "compare-private":
            print(local_compare(state, save, cases, statement, args.decision_order, provider.OpenAI.local()))
        else:
            files = prepare(state, cases, statement, desk.clock(), args.order, allow_rewrite=args.allow_rewrite)
            save()
            console.deliver(folder, files, state)


if __name__ == "__main__":
    try:
        main()
    except (DraftError, OSError, ValueError, KeyError, TypeError):
        sys.exit("Check the private ledger and evidence. Do not repeat unresolved submissions.")
