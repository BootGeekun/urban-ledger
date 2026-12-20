"""Signed district Batch, 8h, GET-only recovery and comparison study orders.

No public workflow input contains text, a provider identifier, or a credential.
The operator's book, not a runner's disk, owns the reservation across runs.
"""
from datetime import timedelta
from time import monotonic, sleep

from . import batches, costs, district, handoff, journal, outlook, revision, revision_examples, revision_transfer, window
from . import district_batch
from .costs import DraftError
from .provider import digest, identifier


def _examples(mode):
    module = {"revision-trial": revision_examples, "revision-transfer": revision_transfer}[mode]
    return {district.decision_key(plan, "study-" + name): (name, plan, expected)
            for name, (plan, expected) in module.examples().items()}


def _waiting(state):
    jobs = [(key, j) for key, j in state["jobs"].items()
            if j["track"] == "district" and j.get("channel") == "8h"
            and j.get("handle") and "debit" not in j["parts"]["district"]]
    if len(jobs) != 1:
        raise DraftError("No unique recoverable 8h order")
    return jobs[0]


def book(state, mode, order, statement, sha, number, now, cert, *, allow_rewrite=False):
    """Mutate only a trial copy. Pilot signs, verifies and saves it before dispatch."""
    if (state.get("handoff") or mode not in handoff.DISTRICT
            or (mode not in {"district-8h", district_batch.SUBMIT} and (order or allow_rewrite))):
        raise DraftError("Invalid or overlapping supervised wave")
    until = now + timedelta(minutes=15)
    parents = []
    if mode == district_batch.SUBMIT:
        requests, deadline = district_batch.book(state, order, statement, now, allow_rewrite)
        until = min(until, deadline)
    elif mode == district_batch.READ:
        if statement is not None:
            raise DraftError("A Batch read cannot purchase a response")
        requests, parents = [], [district_batch.pending(state)]
    elif mode == "district-8h":
        cases = outlook.load(journal.ROOT)
        (key, step, line), deadline = district.prepare(
            state, cases, statement, now, [order], allow_rewrite=allow_rewrite, channel="8h")
        until = min(until, deadline)
        requests = [[key, step, digest(line)]]
    elif mode == "district-read":
        if statement is not None:
            raise DraftError("A read cannot purchase a response")
        key, job = _waiting(state)
        parents = [window.check_handle(job["handle"])]
        requests = [[key, "get", digest(parents)]]
    else:
        studies = _examples(mode)
        deadline, end = district.guard(state, statement, now, "decide", len(studies), 1)
        until = min(until, deadline)
        requests = []
        for key, (name, plan, expected) in studies.items():
            fingerprint = digest(plan["payload"])
            district.record(state, key, "test-" + name, "decide", now, end, evidence=fingerprint,
                            channel="comparison-study", expected=expected, study=mode, protocol=revision.PROTOCOL)
            requests.append([key, "decide", fingerprint])
    ticket = {"sha": sha, "number": number, "mode": mode, "requests": requests, "parents": parents,
              "recipient": cert, "expires": until.isoformat(), "evidence": digest(requests)}
    handoff.owner_order(ticket, sha, number, now)
    state["handoff"] = ticket
    return ticket


def validate(ticket):
    """Recreate all content from this checked-out main. No free-form paid inputs."""
    mode, requests = ticket["mode"], ticket["requests"]
    if mode not in handoff.DISTRICT or ticket["evidence"] != digest(requests) or (
            mode not in handoff.READ_ONLY and ticket["parents"]):
        raise DraftError("Unexpected district operation")
    if mode in {district_batch.SUBMIT, district_batch.READ}:
        return district_batch.validate(ticket)
    if mode in {"revision-trial", "revision-transfer"}:
        studies = _examples(mode)
        expected = [[k, "decide", digest(plan["payload"])] for k, (_, plan, _) in studies.items()]
        if requests != expected or not 1 <= len(requests) <= 8:
            raise DraftError("Unmatched comparison fixture")
        return {k: plan["payload"] for k, (_, plan, _) in studies.items()}
    if len(requests) != 1 or len(requests[0]) != 3:
        raise DraftError("One article per 8h order")
    key, step, fingerprint = requests[0]
    identifier(key, r"[a-f0-9]{64}")
    if mode == "district-read":
        if step != "get" or len(ticket["parents"]) != 1 or fingerprint != digest(ticket["parents"]):
            raise DraftError("Expected exactly one retrieval")
        return window.check_handle(ticket["parents"][0])
    for case in outlook.load(journal.ROOT).values():
        if district.key(case) == key and step == "district":
            line = outlook.request(case)
            if digest(line) == fingerprint:
                window.check_request(line, key)
                return line
    raise DraftError("The reviewed public material changed")


def execute(ticket, selected, client, clock, pause=sleep, *, reference=""):
    """Do not wait on the 8h clock, repeat a POST, or print partial orders."""
    if reference:
        if (ticket["mode"] != "district-read" or selected != validate(ticket)
                or digest(identifier(reference, window.locator.RESPONSE)) != selected["response"]):
            raise DraftError("Reference does not match the accepted response")
    if ticket["mode"] in {district_batch.SUBMIT, district_batch.READ}:
        return district_batch.execute(ticket, selected, client, clock)
    started = clock()
    timer = monotonic()
    reply = {"order": digest(ticket), "started": started.isoformat(), "rows": {}}
    end = journal.stamp(ticket["expires"])
    if ticket["mode"] == "district-8h":
        if clock() >= end:
            return {**reply, "stopped": "expired", "attempted": 0, "elapsedMs": 0}
        try:
            window.locator.probe(client)
            # Leave most of the 10-minute job for a slow POST, its initial
            # GET, the locator and the encrypted receipt, even if the probe worked.
            if monotonic() - timer >= 60:
                return {**reply, "stopped": "preflight-timeout", "attempted": 0,
                        "elapsedMs": round((monotonic() - timer) * 1000)}
        except DraftError as exc:
            reply.update(stopped="preflight", attempted=0, elapsedMs=round((monotonic() - timer) * 1000))
            status = getattr(exc, "status", None)
            if type(status) is int and 100 <= status <= 599:
                reply["http"] = status
            return reply
    for index, (key, step, _) in enumerate(ticket["requests"]):
        if clock() >= end:
            reply["stopped"] = "expired"
            break
        before = monotonic()
        reply["attempted"] = index + 1
        try:
            if step == "decide":
                body = client.decide(selected[key], key)
                row = {"state": "complete", "body": handoff.minimal(body)}
            elif step == "get":
                row = (window.poll(client, key, reference) if reference
                       else window.retrieve(client, selected, key))
            else:
                row = window.submit(client, selected, key)
                # If still pending, try the original ID briefly while we have it.
                # A successful upload alone does not guarantee a later download.
                # Preserve the locator for any non-terminal outcome.
                if row["state"] == "pending" or row.get("reason") == "locator-save":
                    for delay in (5, 12, 25):
                        if clock() >= end or monotonic() - timer >= 420:
                            break
                        pause(delay)
                        last = window.poll(client, key, row["response_id"])
                        if last["state"] != "pending":
                            if last["state"] != "uncertain":
                                # A terminal status need not include verifiable usage.
                                # Only the local settlement may release this handle.
                                row = last | ({"handle": row["handle"]} if "handle" in row else {})
                            break
            reply["rows"][key] = {**row, "elapsedMs": round((monotonic() - before) * 1000)}
            if step == "decide":
                if costs.metered(step, body, batch=False)["overrun"]:
                    raise DraftError("Check spend")
                revision.scores(body)
        except Exception as exc:
            reply["stopped"] = "check-request"
            if type(getattr(exc, "status", None)) is int:
                reply["http"] = exc.status
            break
    reply.setdefault("attempted", 0)
    reply["elapsedMs"] = round((monotonic() - timer) * 1000)
    return reply


def _record_window(job, row, state, now):
    part = job["parts"]["district"]
    if job.get("channel") != "8h" or "debit" in part:
        raise DraftError("No unsettled 8h claim")
    rid = row.get("response_id")
    if rid:
        identifier(rid, window.locator.RESPONSE)
        if job.get("responseId", rid) != rid:
            raise DraftError("Response ID changed")
        job["responseId"] = rid
    if "handle" in row:
        handle = window.check_handle(row["handle"])
        if (job.get("handle", handle) != handle or not job.get("responseId")
                or digest(job["responseId"]) != handle["response"]):
            raise DraftError("The private receipt and locator differ")
        job["handle"] = handle
    part["elapsedMs"] = part.get("elapsedMs", 0) + row["elapsedMs"]
    job["checks"] = job.get("checks", 0) + 1
    job["lastChecked"] = now.isoformat()
    if row["state"] in {"complete", "failed"} and rid and row.get("body"):
        if job.get("stop") == "usage":
            job.pop("stop")
        batches.settle(state, job, "district", row["body"], None, now, batch=False, eight=True)
        if "debit" in part:
            duration = row.get("completionSeconds")
            if row["state"] == "complete" and type(duration) in (int, float) and 0 <= duration < 253402300800:
                part["completionSeconds"] = duration
            job.pop("handle", None)
            job.pop("issue", None)
        else:
            job["issue"] = {"reason": "usage"}
    elif row["state"] == "pending" and job.get("handle"):
        job.pop("issue", None)
        part["state"] = "sent"
    else:
        part["state"] = "unknown"
        job["issue"] = {k: row[k] for k in ("reason", "http") if k in row}


def accept(state, receipt, now):
    """Match even an obsolete draft to its original claim. Unclear cost stays held."""
    ticket = state["handoff"]
    if receipt.get("order") != digest(ticket):
        raise DraftError("Wrong district receipt")
    if ticket["mode"] in {district_batch.SUBMIT, district_batch.READ}:
        district_batch.accept(state, receipt, now)
        return
    when = journal.stamp(receipt["started"])
    expiry = journal.stamp(ticket["expires"])
    expired_unused = (receipt.get("stopped") == "expired" and receipt.get("attempted") == 0
                      and receipt.get("rows") == {})
    if (not expiry - timedelta(minutes=25) <= when <= now + timedelta(minutes=2)
            or when > expiry and not expired_unused):
        raise DraftError("Wrong start time")
    requests = {k: step for k, step, _ in ticket["requests"]}
    rows = receipt["rows"]
    if (not isinstance(rows, dict) or set(rows) - requests.keys()
            or (not receipt.get("stopped") and rows.keys() != requests.keys())):
        raise DraftError("Incomplete receipt")
    attempted = receipt["attempted"]
    if (type(attempted) is not int or not 0 <= attempted <= len(requests)
            or list(requests)[:len(rows)] != [k for k in requests if k in rows]
            or attempted - len(rows) not in (0, 1)):
        raise DraftError("Missing or inconsistent send record")
    reason = receipt.get("stopped")
    if (reason not in {None, "expired", "preflight", "preflight-timeout", "check-request"}
            or reason == "check-request" and not attempted
            or reason == "expired" and attempted != len(rows)):
        raise DraftError("Unrecognized stop or missing attempt")
    if reason in ("preflight", "preflight-timeout") or (reason == "expired" and ticket["mode"] == "district-8h"):
        if (ticket["mode"] != "district-8h" or len(requests) != 1 or rows or attempted
                or ("http" in receipt and (type(receipt["http"]) is not int or not 100 <= receipt["http"] <= 599))):
            raise DraftError("Cannot certify a preflight-only receipt")
        key, step = next(iter(requests.items()))
        job = state["jobs"][key]
        part = job["parts"]["district"]
        if (step != "district" or job["channel"] != "8h" or part["state"] != "sending"
                or "responseId" in job or "handle" in job or "debit" in part or "checks" in job):
            raise DraftError("A previous reservation is never a preflight")
        # The signed run made no inference attempt. Keep the failure visible
        # without consuming the article's cross-channel deduplication key.
        state["lastPreflight"] = {"at": when.isoformat(), "reason": reason, "http": receipt.get("http"),
                                  "run": ticket["number"], "case": job["case"]}
        del state["jobs"][key]
        del state["handoff"]
        return
    for index, (key, step) in enumerate(requests.items()):
        job = state["jobs"][key]
        if key not in rows:
            part = job["parts"]["decide" if step == "decide" else "district"]
            if step == "get":
                continue  # Keep the earlier paid order.
            if index >= attempted:
                part.update(state="unused", debit=0, billed=now.isoformat())
                job["stop"] = "not-attempted"
            else:
                part["state"] = "unknown"
                job["issue"] = {"reason": "unconfirmed", "http": receipt.get("http")}
            continue
        row = rows[key]
        costs.nonnegative(row["elapsedMs"])
        if step == "decide":
            if (row["state"] != "complete" or job["channel"] != "comparison-study"
                    or job["parts"]["decide"]["state"] != "sending"):
                raise DraftError("No matching fixture")
            part = job["parts"]["decide"]
            part["elapsedMs"] = row["elapsedMs"]
            batches.settle(state, job, step, row["body"], None, now, batch=False)
        else:
            _record_window(job, row, state, now)
    del state["handoff"]


def local_read(state, client, clock):
    """Fallback for an operator who already has local read access. GET only."""
    pending = [(key, j) for key, j in state["jobs"].items()
               if j.get("channel") == "8h" and "debit" not in j["parts"]["district"]
               and j.get("responseId")]
    if state.get("handoff") or len(pending) != 1:
        raise DraftError("No unique private response to check")
    key, job = pending[0]
    start = monotonic()
    row = window.poll(client, key, job["responseId"])
    _record_window(job, row | {"elapsedMs": round((monotonic() - start) * 1000)}, state, clock())


def status(state, now):
    """Manual study report only. No locator, IDs, source text or original draft."""
    data = {**journal.snapshot(state, now), "comparison": [], "district": [], "unconfirmed": False}
    data["pendingHandoff"] = state.get("handoff", {}).get("mode")
    data["batch"] = district_batch.status(state)
    data["unconfirmed"] = any(not item["reconciled"] and item["state"] != "sent" for item in data["batch"])
    if "lastPreflight" in state:
        data["lastPreflight"] = state["lastPreflight"]
    for job in state["jobs"].values():
        comparison = job.get("channel") == "comparison-study"
        if not comparison and job.get("channel") != "8h":
            continue
        part = job["parts"]["decide" if comparison else "district"]
        row = {"case": job["case"], "state": part["state"], "ms": part.get("elapsedMs"),
               "usage": part.get("usage"), "issue": job.get("issue"), "reason": job.get("stop")}
        if comparison:
            data["comparison"].append({**row, "expected": job["expected"], "actual": part.get("result"),
                                       "study": job.get("study", "revision-trial"),
                                       "protocol": job.get("protocol", "baseline")})
        else:
            data["district"].append({**row, "remoteRead": bool(job.get("handle")),
                                     "checks": job.get("checks", 0),
                                     "completionSeconds": part.get("completionSeconds")})
        data["unconfirmed"] |= part["state"] in {"unknown", "sending"}
    return data
