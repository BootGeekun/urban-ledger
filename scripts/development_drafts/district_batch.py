"""One ordered set of independent readings, settled later by a GET-only workflow.

The signed requests carry hashes, not the raw files, provider IDs, or prose.
All inputs are rebuilt on the runner. Only the local book can choose to spend.
"""
from . import district, handoff, journal, outlook, report
from .costs import DraftError
from .provider import digest, identifier

SUBMIT = "district-batch"
READ = "district-batch-read"
CHANNEL = "actions-batch"
HEX = r"[a-f0-9]{64}"


def book(state, order, statement, now, allow_rewrite):
    entries, deadline = district.prepare(state, outlook.load(journal.ROOT), statement, now, order,
                                         allow_rewrite=allow_rewrite, channel=CHANNEL)
    trace = digest([line for _, _, line in entries])
    members = {line["custom_id"]: [key, step] for key, step, line in entries}
    if trace in state["groups"] or len(members) != len(entries):
        raise DraftError("Duplicate district group or request")
    state["bookedGroups"] = {trace: members}
    return [[key, step, digest(line)] for key, step, line in entries], deadline


def pending(state):
    groups = [g for g in state["groups"].values() if g.get("channel") == CHANNEL
              and g["state"] in {"sending", "sent"}]
    if len(groups) != 1:
        raise DraftError("No unique district Batch to read")
    return handoff.parent_claim(groups[0])


def validate(ticket):
    """Rebuild a single model group. Reads must survive later source withdrawal."""
    requests, parents = ticket["requests"], ticket["parents"]
    if ticket["mode"] == READ:
        if requests != [] or len(parents) != 1:
            raise DraftError("Expected one Batch receipt and no purchases")
        parent = parents[0]
        if (set(parent) != {"members", "recover", "trace", "ident"} or type(parent["recover"]) is not bool
                or type(parent["members"]) is not dict or not 1 <= len(parent["members"]) <= 8):
            raise DraftError("Invalid district receipt")
        identifier(parent["trace"], HEX)
        identifier(parent["ident"], HEX)
        for cid, (key, step) in parent["members"].items():
            identifier(cid, HEX)
            identifier(key, HEX)
            if step != "district":
                raise DraftError("Expected only district readings")
        return {}
    if ticket["mode"] != SUBMIT or parents or not 1 <= len(requests) <= 8:
        raise DraftError("One independent group only")
    cases = {district.key(c): c for c in outlook.load(journal.ROOT).values()}
    seen, entries = set(), []
    for key, step, commitment in requests:
        if key not in cases or key in seen or step != "district":
            raise DraftError("Unapproved or duplicate district")
        line = outlook.request(cases[key])
        if digest(line) != commitment:
            raise DraftError("Reviewed district request changed")
        entries.append((key, step, line))
        seen.add(key)
    return entries


def execute(ticket, selected, client, clock):
    result = {"order": digest(ticket), "started": clock().isoformat(), "groups": {}}
    if ticket["mode"] == READ:
        result["parents"], _ = handoff._parents(ticket, {}, client)
        return result
    if clock() >= journal.stamp(ticket["expires"]):
        return {**result, "attempted": 0, "stopped": "expired"}
    if [[key, step, digest(line)] for key, step, line in selected] != ticket["requests"]:
        raise DraftError("Stale Batch inputs")
    return handoff.submit_groups(ticket, [selected], result, client, clock)


def accept(state, receipt, now):
    """Only a verified upstream stop BEFORE the Batch POST may release a draft."""
    ticket = state["handoff"]
    if ticket["mode"] == READ:
        if (ticket["parents"] != [pending(state)] or receipt.get("groups") != {}
                or set(receipt) != {"order", "started", "groups", "parents"}):
            raise DraftError("Mismatched district collection")
        handoff.accept(state, [], receipt, now)
        return
    trace, = state["bookedGroups"]
    sent, reason, groups = receipt.get("attempted"), receipt.get("stopped"), receipt.get("groups")
    if (type(sent) is not int or sent not in (0, 1) or type(groups) is not dict
            or ("http" in receipt and receipt["http"] is not None
                and (type(receipt["http"]) is not int or not 100 <= receipt["http"] <= 599))):
        raise DraftError("Unverified district send record")
    common = {"order", "started", "groups", "attempted"}
    if sent == 0:
        if (reason not in {"upload", "expired"} or groups
                or set(receipt) - common - {"stopped", "http"}):
            raise DraftError("Missing proof of pre-inference stop")
        # handoff.accept checks the exact booked group, timing and every step.
        jobs = [k for k, _, _ in ticket["requests"]]
        handoff.accept(state, [], receipt, now)
        state["lastPreflight"] = {"at": receipt["started"], "reason": reason, "run": ticket["number"],
                                  "http": receipt.get("http"), "channel": CHANNEL, "count": len(jobs)}
        for key in jobs:
            del state["jobs"][key]
        return
    if reason == "submit":
        if (groups or receipt.get("uncertain") != trace or "input" not in receipt
                or set(receipt) - common - {"uncertain", "input", "http", "stopped"}):
            raise DraftError("Unverified Batch acceptance")
    elif set(receipt) != common or set(groups) != {trace}:
        raise DraftError("Missing district Batch receipt")
    handoff.accept(state, [], receipt, now)


def status(state):
    records = []
    groups = list(state["groups"].values())
    if state.get("handoff", {}).get("mode") == SUBMIT:
        groups.extend({"members": members, "channel": CHANNEL, "state": "awaiting-receipt"}
                      for members in state["bookedGroups"].values())
    for group in groups:
        if group.get("channel") != CHANNEL:
            continue
        rows = []
        for key, step in group["members"].values():
            job = state["jobs"][key]
            part = job["parts"][step]
            rows.append({"case": job["case"], "state": part["state"], "usage": part.get("usage"),
                         "reason": job.get("stop")})
        records.append({"state": group["state"], "remote": group.get("providerStatus"), "rows": rows,
                        "elapsedSeconds": group.get("elapsedSeconds"),
                        "readable": not state.get("handoff") and group["state"] in {"sending", "sent"},
                        "reconciled": report.reconciled(state, group)})
    return records
