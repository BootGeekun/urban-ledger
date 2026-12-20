"""Bounded hand-off to a single trusted main workflow. No API credentials cross hosts.

Only public case codes, content commitments, an expiry and a one-use receipt
certificate go to Actions. The local spending book stays authoritative.
"""
import base64
from collections import defaultdict
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from . import editorial, journal, planner, standard
from .costs import DraftError, STEPS, TRACKS
from .provider import digest, identifier, packed, parse_json


DISTRICT = {"district-batch": 28 * 3600, "district-batch-read": 0,
            "district-8h": 25 * 3600, "district-read": 0, "revision-trial": 1200, "revision-transfer": 1200}
READ_ONLY = {"district-read", "district-batch-read", "read"}


def _openssl(*args, data=b""):
    result = subprocess.run(["openssl", *args], input=data, capture_output=True, timeout=15)
    if result.returncode:
        raise DraftError("Cannot protect or recover the private receipt")
    return result.stdout


def recipient(folder):
    """Make a local receipt address. This certificate does not grant API access."""
    folder.mkdir(mode=0o700, parents=False, exist_ok=False)
    cert = _openssl("req", "-new", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                    "-nodes", "-subj", "/CN=local-review", "-keyout", str(folder / "receipt.key"),
                    "-days", "7", "-outform", "DER")
    encoded = base64.b64encode(cert).decode("ascii")
    (folder / "receipt.b64").write_text(encoded)
    return encoded


def sign(folder, ticket):
    return {"ticket": ticket, "signature": base64.b64encode(
        _openssl("dgst", "-sha256", "-sign", str(folder / "receipt.key"),
                 data=packed(ticket).encode())).decode("ascii")}


def check_signature(envelope, pin):
    ticket = envelope["ticket"]
    cert = base64.b64decode(ticket["recipient"], validate=True)
    if sha256(cert).hexdigest() != pin or len(cert) > 1024:
        raise DraftError("Different booking desk")
    # Avoid starting an order whose receipt key cannot last through its waves.
    seconds = {"screen": 85 * 3600, "standard": 1200, "submit": 84 * 3600, "read": 0, **DISTRICT}
    public = _openssl("x509", "-inform", "DER", "-pubkey", "-noout", "-checkend",
                      str(seconds[ticket["mode"]]), data=cert)
    with TemporaryDirectory() as tmp:
        key, sig = Path(tmp) / "sender.pub", Path(tmp) / "request.sig"
        key.write_bytes(public)
        sig.write_bytes(base64.b64decode(envelope["signature"], validate=True))
        _openssl("dgst", "-sha256", "-verify", str(key), "-signature", str(sig), data=packed(ticket).encode())
    return ticket


def pin():
    return (journal.ROOT / "data/reference/development-drafts/receipt.sha256").read_text().strip()


def seal(certificate, receipt):
    der = base64.b64decode(certificate, validate=True)
    if not 200 < len(der) < 1024:
        raise DraftError("Invalid recipient")
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "recipient.der"
        path.write_bytes(der)
        return _openssl("cms", "-encrypt", "-binary", "-aes-256-gcm", "-outform", "DER",
                        "-recip", str(path), data=packed(receipt).encode())


def unseal(folder, content):
    if len(content) > 4 * 1024 * 1024:
        raise DraftError("Receipt too large")
    return parse_json(_openssl("cms", "-decrypt", "-inform", "DER", "-binary",
                               "-inkey", str(folder / "receipt.key"), data=content))


def owner_order(ticket, sha, number, now):
    if (set(ticket) != {"sha", "number", "expires", "recipient", "mode", "requests", "parents", "evidence"}
            or not re.fullmatch("[0-9a-f]{40}", sha) or ticket["sha"] != sha
            or type(number) is not int or type(ticket["number"]) is not int or not 1 <= number == ticket["number"]
            or not now < journal.stamp(ticket["expires"]) <= now + timedelta(minutes=20)
            or ticket["mode"] not in ("screen", "submit", "read", "standard", *DISTRICT)):
        raise DraftError("Workflow revision, attempt, time or order mismatch")


def seed(cases):
    pairs = planner.select(journal.fresh(), cases, mode="pilot")
    return (digest([[c["id"], c["evidence_id"], t] for c, t in pairs]),
            {journal.key(c, t): (c, t) for c, t in pairs})


def _ready(job, step):
    prereqs = editorial.prerequisites(job["track"], step)
    return job["parts"][step]["state"] == "ready" and all(
        job["parts"][p]["state"] == "complete" for p in prereqs)


def parent_claim(group):
    """Only commitments, never a provider ID or an article, enter workflow inputs."""
    return {"trace": digest(group["trace"]), "ident": digest([group.get("id"), group["input"]]),
            "recover": group["state"] == "sending",
            "members": {digest(cid): pair for cid, pair in group["members"].items()}}


def describe(state, cases, mode):
    # Settling old charges must still work after withdrawal of a source.
    evidence, selected = ("", {}) if mode == "read" else seed(cases)
    requests, needed = [], set()
    groups = defaultdict(list)
    if not state.get("pilot") or any(key not in state["jobs"] for key in selected):
        raise DraftError("Book the pilot before authorizing Actions")
    if mode == "read":
        for key in state["pilotKeys"]:
            needed.update(p["group"] for p in state["jobs"][key]["parts"].values()
                          if p["state"] == "sent" and state["groups"][p["group"]]["state"] in {"sent", "sending"})
    for key, (case, track) in selected.items():
        job = state["jobs"][key]
        if job["track"] != track or job["edition"] != editorial.EDITION:
            raise DraftError("Check pilot against current evidence and instructions")
        if not job.get("stop"):
            if (mode == "standard" and track in ("normal", "deep")
                    and all(p["state"] == "ready" for p in job["parts"].values())):
                requests = standard.enter(key, case, track)
                break
            if mode == "screen" and track == "decision" and job["parts"]["decide"]["state"] == "ready":
                requests.append([key, "decide", digest(editorial.decision(case))])
            if mode == "submit" and track != "decision":
                for step in TRACKS[track]:
                    if not _ready(job, step):
                        continue
                    prior = {p: job["parts"][p] for p in editorial.prerequisites(track, step)}
                    if any("operator" in p for p in prior.values()):
                        raise DraftError("Continue the dashboard trial through the same channel")
                    needed.update(p["group"] for p in prior.values())
                    prev = {p: part["result"] for p, part in prior.items()}
                    row = editorial.request(case, track, step, prev)
                    requests.append([key, step, digest(row)])
                    groups[STEPS[step].model].append((key, step, row))
    if not requests and not (mode == "read" and needed):
        raise DraftError("No eligible operation")
    parents = []
    for trace in sorted(needed):
        g = state["groups"][trace]
        parents.append(parent_claim(g))
    # Commit the exact operations locally. A withdrawal after dispatch must
    # not prevent matching paid jobs or force resubmission of old text.
    booked = {digest([r for _, _, r in entries]): {r["custom_id"]: [k, s] for k, s, r in entries}
              for entries in groups.values()}
    return {"mode": mode, "requests": requests, "parents": parents, "evidence": evidence}, booked


def authorize(state, cases, mode, statement, sha, number, now, certificate):
    if state.get("handoff"):
        raise DraftError("Reconcile the earlier remote operation first")
    if mode != "read":
        journal.require_settled_districts(state)
    if mode in {"submit", "standard"}:
        planner.renew_unused(state, cases, statement, now)
    plan, booked = describe(state, cases, mode)
    end = now + timedelta(minutes=15)
    if mode != "read":
        window = journal.observe(state, statement, now)
        if (window["over"] or any(g["state"] == "sending" for g in state["groups"].values())
                or any(p["state"] in {"sending", "unknown"}
                       for j in state["jobs"].values() for p in j["parts"].values())):
            raise DraftError("Cannot authorize further work")
        from .desk import _time_left
        end = min(end, journal.stamp(statement["as_of"]) + timedelta(hours=24))
        if any(not _time_left(state["jobs"][key], step, window["end"], end)
               for key, step, _ in plan["requests"]):
            raise DraftError("Insufficient time to complete this stage")
    ticket = dict(plan, sha=sha, number=number, expires=end.isoformat(), recipient=certificate)
    owner_order(ticket, sha, number, now)
    state["handoff"] = ticket
    if booked:
        state["bookedGroups"] = booked
    return ticket


def public_order(ticket, cases):
    """No arbitrary model, input, URLs or files. Rebuild requests from pinned evidence."""
    evidence, selected = ("", {}) if ticket["mode"] == "read" else seed(cases)
    if evidence != ticket["evidence"]:
        raise DraftError("Source review changed")
    requested = ticket["requests"]
    keys = set()
    for key, step, expected in requested:
        case, track = selected[key]
        identifier(expected, r"[a-f0-9]{64}")
        if (step not in TRACKS[track] or (key, step) in keys
                or (step == "decide") != (ticket["mode"] == "screen")):
            raise DraftError("Not an approved pilot operation")
        keys.add((key, step))
    if (ticket["mode"] == "read") != (len(keys) == 0):
        raise DraftError("Read-only orders cannot generate")
    if len(ticket["parents"]) > 6 or (ticket["mode"] == "screen" and ticket["parents"]):
        raise DraftError("Unexpected number of dependencies")
    if ticket["mode"] == "standard":
        standard.validate(ticket, selected)
    return selected


def _parents(ticket, selected, client):
    from . import batches
    from .provider import TERMINAL
    results = {}
    previous = {}
    for parent in ticket["parents"]:
        members = parent["members"]
        trace = identifier(parent["trace"], r"[a-f0-9]{64}")
        known = identifier(parent["ident"], r"[a-f0-9]{64}")
        if not 1 <= len(members) <= (8 if ticket["mode"] == "district-batch-read" else 4) or trace in results:
            raise DraftError("Unexpected parent or group size")
        recover = parent.get("recover", False)
        if recover and ticket["mode"] not in READ_ONLY:
            raise DraftError("Recovery is read-only")
        remote = client.find(trace, known, recover=recover)
        if recover and remote is None:
            results[trace] = None
            continue
        if digest([None if recover else remote["id"], remote["input_file_id"]]) != known:
            raise DraftError("Parent does not match receipt")
        original = identifier(remote["metadata"]["ledger"], r"[a-f0-9]{64}")
        if digest(original) != trace:
            raise DraftError("Unexpected Batch trace")
        batches.bind({"input": remote["input_file_id"], "trace": original}, remote)
        data = {}
        if remote["status"] in TERMINAL:
            data = batches.lines(client, remote, members, key_of=digest)
        for cid, body in data.items():
            if ticket["mode"] in READ_ONLY:
                continue
            key, step = members[digest(cid)]
            case, track = selected[key]
            if (step not in TRACKS[track] or step == "decide" or (key, step) in previous
                    or not re.fullmatch(step + r"-[a-f0-9]{36}", cid)):
                raise DraftError("Unrecognized dependency")
            if body:
                previous[(key, step)] = body
        results[trace] = {"meta": metadata(remote), "data": {k: minimal(v) for k, v in data.items()}}
    return results, previous


def minimal(body):
    if body is None:
        return None
    # Reasoning traces, prompt echoes and server identifiers aren't draft text.
    public = {key: body[key] for key in ("model", "usage", "service_tier", "status", "answers") if key in body}
    if "output" in body:
        public["output"] = [msg for msg in body["output"] if msg.get("type") != "reasoning"]
    if body.get("error") is not None or body.get("incomplete_details") is not None:
        public["error"] = True
    return public


def metadata(response):
    fields = ("endpoint", "metadata", "completion_window", "id", "input_file_id", "request_counts",
              "status", "created_at", "completed_at", "cancelled_at", "failed_at", "expired_at")
    return {k: response[k] for k in fields if k in response}


def build(requests, selected, previous):
    decisions = {}
    grouped = defaultdict(list)
    for key, step, expected in requests:
        case, track = selected[key]
        if step == "decide":
            item = editorial.decision(case)
            decisions[key] = item
        else:
            prior = {p: editorial.reading(case, p, previous[key, p]) for p in editorial.prerequisites(track, step)}
            item = editorial.request(case, track, step, prior)
            grouped[STEPS[step].model].append((key, step, item))
        if digest(item) != expected:
            raise DraftError("Request differs from the booked material")
    return decisions, grouped


def run_remote(ticket, cases, client, clock):
    """Called inside the owner-only workflow after checking the GitHub run number."""
    from . import costs
    selected = public_order(ticket, cases)
    parents, previous = _parents(ticket, selected, client)
    result = {"order": digest(ticket), "decisions": {}, "groups": {}, "started": clock().isoformat()}
    if ticket["mode"] == "read":
        result["parents"] = parents
        return result
    if ticket["mode"] == "standard":
        return standard.run(ticket, selected, client, clock, result)
    decisions, grouped = build(ticket["requests"], selected, previous)
    for key, payload in decisions.items():
        case, _ = selected[key]
        start = clock()
        if start >= journal.stamp(ticket["expires"]):
            result["stopped"] = "expired"
            return result
        try:
            reply = client.decide(payload, digest([case["evidence_id"], payload]))
            result["decisions"][key] = {"body": minimal(reply),
                                        "elapsedMs": max(0, round((clock() - start).total_seconds() * 1000))}
            if costs.metered("decide", reply)["overrun"]:
                result["stopped"] = "overrun"
                return result
            editorial.scores(reply)
        except Exception as exc:
            result["stopped"] = "screen"
            result["http"] = getattr(exc, "status", None)
            if key not in result["decisions"]:
                result["uncertain"] = key
            return result
    return submit_groups(ticket, grouped.values(), result, client, clock)


def submit_groups(ticket, groups, result, client, clock):
    from . import batches
    result["attempted"] = 0
    for entries in groups:
        rows = [r for _, _, r in entries]
        trace = digest(rows)
        try:
            input_id = client.upload(rows, digest(["input", trace]))
        except Exception as exc:
            result["stopped"] = "upload"
            result["http"] = getattr(exc, "status", None)
            return result
        if clock() >= journal.stamp(ticket["expires"]):
            result["stopped"] = "expired"
            return result
        result["attempted"] += 1
        try:
            response = client.submit(input_id, trace)
            batches.bind({"trace": trace, "input": input_id}, response)
            result["groups"][trace] = metadata(response)
        except Exception as exc:
            result.update(stopped="submit", http=getattr(exc, "status", None),
                          uncertain=trace, input=input_id)
            return result
    return result


def _booked_step(job, step, mode):
    if mode == "district-batch":
        return (step == "district" and job.get("channel") == "actions-batch"
                and job["parts"][step]["state"] == "sending" and "debit" not in job["parts"][step])
    return _ready(job, step)


def accept(state, cases, receipt, now):
    """Local side. Recheck everything before the caller commits the new revision."""
    from . import batches
    from .provider import FILE, PENDING
    ticket = state.get("handoff")
    if not ticket or receipt.get("order") != digest(ticket):
        raise DraftError("Missing or wrong receipt")
    at = journal.stamp(receipt["started"])
    expires = journal.stamp(ticket["expires"])
    unused = (ticket["mode"] == "district-batch" and receipt.get("stopped") == "expired"
              and receipt.get("attempted") == 0 and receipt.get("groups") == {})
    if (not expires - timedelta(minutes=25) <= at <= now + timedelta(minutes=2)
            or (at > expires and not unused)):
        raise DraftError("Check remote start time")
    lookup = {c["id"]: c for c in cases}
    jobs = state["jobs"]
    mode = ticket["mode"]
    if mode in {"read", "district-batch-read"}:
        if set(receipt["parents"]) != {p["trace"] for p in ticket["parents"]}:
            raise DraftError("Missing parent from receipt")
        for trace, result in receipt["parents"].items():
            if result is None:
                if not any(p["trace"] == trace and p.get("recover") for p in ticket["parents"]):
                    raise DraftError("Missing confirmed parent")
                continue  # Keep the reservation without resubmitting.
            original = result["meta"]["metadata"]["ledger"]
            if digest(original) != trace:
                raise DraftError("Wrong parent in receipt")
            group = state["groups"][original]
            summary = result["meta"]
            batches.bind(group, summary)
            group["providerStatus"] = summary["status"]
            if group["state"] not in {"sent", "sending"}:
                raise DraftError("Unexpected prior settlement")
            group["state"] = "sent"
            if summary["status"] not in PENDING:
                batches.close(state, group, lookup, now, summary, result["data"])
    elif mode == "standard":
        standard.accept(state, jobs, lookup, ticket, receipt, now)
    elif mode == "screen":
        expected = {k for k, _, _ in ticket["requests"]}
        if not set(receipt["decisions"]) <= expected or (
                not receipt.get("stopped") and set(receipt["decisions"]) != expected):
            raise DraftError("Incomplete screening")
        if receipt.get("uncertain"):
            key = receipt["uncertain"]
            if key not in expected or key in receipt["decisions"]:
                raise DraftError("Unknown charge")
            jobs[key]["parts"]["decide"]["state"] = "unknown"
            journal.stop(jobs[key], "request-unknown", now)
        for key, result in receipt["decisions"].items():
            job = jobs[key]
            part = job["parts"]["decide"]
            part.update(state="sent", elapsedMs=result["elapsedMs"], sent=at.isoformat())
            batches.settle(state, job, "decide", result["body"], lookup.get(job["case"]), now)
    else:
        booked = state["bookedGroups"]
        expected = sorted([k, s] for k, s, _ in ticket["requests"])
        seen = sorted(pair for members in booked.values() for pair in members.values())
        unknown = receipt.get("uncertain")
        if (expected != seen or not receipt["groups"].keys() <= booked.keys()
                or any(not _booked_step(jobs[k], s, mode) for k, s in seen)
                or (unknown and unknown not in booked.keys() - receipt["groups"].keys())):
            raise DraftError("Receipt differs from the booked operations")
        if not receipt.get("stopped") and len(receipt["groups"]) != len(booked):
            raise DraftError("Incomplete Batch receipt")
        for trace, members in booked.items():
            if trace in state["groups"]:
                raise DraftError("Repeated Batch")
            group = {"members": members, "trace": trace, "sent": at.isoformat()}
            if mode == "district-batch":
                group["channel"] = "actions-batch"
            remote = receipt["groups"].get(trace)
            if remote:
                group.update(input=identifier(remote["input_file_id"], FILE), state="sent",
                             providerStatus=remote["status"])
                batches.bind(group, remote)
            elif receipt.get("uncertain") == trace:
                group.update(state="sending", input=identifier(receipt["input"], FILE))
            elif receipt.get("stopped"):
                continue
            else:
                raise DraftError("Missing Batch receipt")
            state["groups"][trace] = group
            for k, step in members.values():
                jobs[k]["parts"][step].update(state="sent", group=trace)
        del state["bookedGroups"]
    state.setdefault("orders", []).append({"number": ticket["number"], "digest": receipt["order"],
                                            "at": now.isoformat(), "mode": mode, "stopped": receipt.get("stopped"),
                                            "http": receipt.get("http")})
    del state["handoff"]
