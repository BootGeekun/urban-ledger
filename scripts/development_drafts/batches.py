"""Verify independent Responses jobs by parent and custom_id, never by output order."""
from . import editorial, journal
from .costs import DraftError, metered
from .provider import (BATCH, FILE, PENDING, TERMINAL, digest, identifier, parse_json)


def quarantine(job, step, reason, now):
    part = job["parts"][step]
    part["state"] = "unknown" if "debit" not in part else "invalid"
    journal.stop(job, reason, now)


def settle(state, job, step, body, case, now, *, batch=True, eight=False):
    part = job["parts"][step]
    if "debit" in part:
        raise DraftError("Result already accounted")
    try:
        usage = metered(step, body, batch=batch, eight=eight)
    except DraftError:
        quarantine(job, step, "usage", now)
        return
    part.update(usage=usage, debit=usage["estimated"], billed=now.isoformat(),
                transport="decisions" if step == "decide" else ("batch" if batch else ("8h" if eight else "standard")))
    if "inputLimit" in part and usage["input"] > part["inputLimit"]:
        usage["overrun"] = True
    if usage["overrun"] or part["debit"] > part["reserve"]:
        state["suspended"] = True
        quarantine(job, step, "overrun", now)
        return
    if job.get("track") == "revision" and step == "decide":
        from . import revision
        try:
            scores = revision.scores(body)
            priority = revision.priority(scores)
        except DraftError:
            quarantine(job, step, "validation", now)
            return
        part.update(state="complete", result={"scores": scores, "priority": priority, "factCheck": True})
        return
    if step == "district":
        from . import outlook
        # Keep the original basis and cost even if today's sources were withdrawn.
        # The district queue separately checks whether a reading still applies.
        try:
            reading = outlook.read(job["snapshot"], body)
        except DraftError:
            quarantine(job, step, "validation", now)
            return
        part.update(state="complete", result=reading)
        if reading["verdict"] == "hold":
            journal.stop(job, "editorial-hold", now)
        return
    if not case or case["evidence_id"] != job["evidence"] or job["edition"] not in editorial.EDITIONS:
        quarantine(job, step, "withdrawn", now)
        return
    try:
        result = (editorial.scores(body) if step == "decide"
                  else editorial.reading(case, step, body, edition=job["edition"]))
    except DraftError:
        quarantine(job, step, "validation", now)
        return
    part.update(state="complete", result=result)
    if result.get("verdict") == "hold":
        journal.stop(job, "editorial-hold", now)


def bind(group, response):
    batch_id = identifier(response.get("id"), BATCH)
    metadata = response.get("metadata")
    if ((group.get("id") and batch_id != group["id"])
            or response.get("input_file_id") != group["input"]
            or response.get("endpoint") != "/v1/responses"
            or response.get("completion_window") != "24h"
            or not isinstance(metadata, dict) or metadata.get("ledger") != group["trace"]
            or response.get("status") not in TERMINAL | PENDING):
        raise DraftError("Unverified Batch identity")
    group["id"] = batch_id


def lines(client, summary, known, *, key_of=lambda key: key):
    replies = {}
    for field in ("output_file_id", "error_file_id"):
        if summary.get(field) is None:
            continue
        raw = client.content(identifier(summary[field], FILE))
        for line in raw.splitlines():
            if not line.strip():
                continue
            result = parse_json(line)
            cid = result.get("custom_id")
            if type(cid) is not str or key_of(cid) not in known or cid in replies:
                raise DraftError("Duplicate or foreign Batch result")
            reply = result.get("response")
            if (field == "output_file_id" and result.get("error") is None and type(reply) is dict
                    and reply.get("status_code") == 200 and type(reply.get("body")) is dict):
                replies[cid] = reply["body"]
            else:
                replies[cid] = None
    return replies


def reconcile(state, group, cases, client, now):
    """Safe to retry on transport or structural errors. No new paid work."""
    summary = client.retrieve(group["id"])
    bind(group, summary)
    status = summary["status"]
    group["providerStatus"] = status
    if status in PENDING:
        return
    close(state, group, cases, now, summary, lines(client, summary, group["members"]))


def close(state, group, cases, now, summary, replies):
    bind(group, summary)
    counts, status, members = summary.get("request_counts"), summary["status"], group["members"]
    if status not in TERMINAL or type(replies) is not dict or not replies.keys() <= members.keys():
        raise DraftError("Unexpected or incomplete parent")
    if status == "completed" and (type(counts) is not dict
            or any(type(counts.get(k)) is not int for k in ("total", "completed", "failed"))
            or counts["total"] != len(members) or counts["completed"] + counts["failed"] != len(members)
            or counts["completed"] != sum(v is not None for v in replies.values())):
        raise DraftError("Incomplete Batch account")
    for cid, (k, step) in members.items():
        job = state["jobs"][k]
        if replies.get(cid) is None:
            # A timeout, missing line or cancellation is not proof of a free request.
            quarantine(job, step, "unconfirmed-line", now)
        else:
            settle(state, job, step, replies[cid], cases.get(job["case"]), now)
    group.update(state="closed", collected=now.isoformat())
    started, ended = summary.get("created_at"), summary.get(status + "_at")
    if type(started) is int and type(ended) is int and 0 < started <= ended:
        group["elapsedSeconds"] = ended - started


def post(state, save, client, entries, now):
    rows = [row for _, _, row in entries]
    trace = digest(rows)
    if trace in state["groups"]:
        raise DraftError("Refusing a duplicate batch")
    # Upload is not an inference. A crash here can orphan an expiring file but
    # nothing has been sent to a model. The next save precedes POST /batches.
    input_id = client.upload(rows, digest(["input", trace]))
    members = {r["custom_id"]: [k, step] for k, step, r in entries}
    group = {"members": members, "trace": trace, "input": input_id,
             "state": "sending", "sent": now.isoformat()}
    state["groups"][trace] = group
    for k, step, _ in entries:
        state["jobs"][k]["parts"][step].update(state="sent", group=trace)
    save()
    response = client.submit(input_id, trace)
    bind(group, response)
    group.update(state="sent", providerStatus=response["status"])
    save()
