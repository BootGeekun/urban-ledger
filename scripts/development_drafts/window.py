"""One authorized district response, then GET-only collection.

Persist a spending claim before submit. All results are private receipts. Only
the two digests in a checked handle may cross a public workflow dispatch.
https://developers.openai.com/api/docs/guides/background/
"""
from . import locator
from .costs import DraftError, STEPS
from .provider import digest, identifier, packed


def check_handle(handle):
    if type(handle) is not dict or set(handle) != {"file", "response"}:
        raise DraftError("Expected a private locator commitment")
    for value in handle.values():
        identifier(value, locator.HEX)
    return handle


def check_request(line, trace):
    identifier(trace, locator.HEX)
    if (type(line) is not dict or set(line) != {"method", "url", "custom_id", "body"}
            or line["method"] != "POST" or line["url"] != "/v1/responses"):
        raise DraftError("Expected a district response request")
    identifier(line["custom_id"], r"demand-[a-f0-9]{36}")
    body = line["body"]
    limits = STEPS["district"]
    if (type(body) is not dict or set(body) != {
            "model", "tools", "store", "max_output_tokens", "reasoning",
            "prompt_cache_options", "instructions", "input", "text"}
            or body["model"] != limits.model or body["tools"] != [] or body["store"] is not False
            or type(body["max_output_tokens"]) is not int or body["max_output_tokens"] != limits.outputs
            or not isinstance(body["input"], str) or not isinstance(body["instructions"], str)):
        raise DraftError("Unexpected district request or limits")
    payload = {**body, "background": True, "background_options": {"completion_window": "8h"},
               "stream": False, "service_tier": "default", "metadata": {"ledger": trace}}
    if len(packed(payload).encode()) + 3072 > limits.inputs:
        raise DraftError("Background request exceeds the booked input limit")
    return payload


def _uncertain(reason, error=None, **known):
    result = {"state": "uncertain", "reason": reason, **known}
    status = getattr(error, "status", None)
    if type(status) is int and 100 <= status <= 599:
        result["http"] = status
    return result


def _result(reply, trace, rid):
    # The GET schema does not promise a completion_window echo. Reject a
    # contradictory echo and verify the actual tier before estimating a cost.
    if (type(reply) is not dict or reply.get("id") != rid or reply.get("object", "response") != "response"
            or reply.get("model") != STEPS["district"].model or reply.get("metadata") != {"ledger": trace}
            or reply.get("background", True) is not True or reply.get("store", False) is not False
            or reply.get("background_options", {"completion_window": "8h"}) != {"completion_window": "8h"}):
        return _uncertain("identity", response_id=rid)
    status = reply.get("status")
    if status in ("failed", "incomplete", "cancelled"):
        failed = {"state": "failed", "reason": status, "response_id": rid}
        if reply.get("service_tier") == "default" and type(reply.get("usage")) is dict:
            failed["body"] = {k: reply[k] for k in ("model", "service_tier", "usage", "status")}
        return failed
    if reply.get("error") is not None or reply.get("incomplete_details") is not None:
        return _uncertain("status", response_id=rid)
    if status in ("queued", "in_progress"):
        return {"state": "pending", "response_id": rid}
    if status != "completed":
        return _uncertain("status", response_id=rid)
    if reply.get("service_tier") != "default" or type(reply.get("usage")) is not dict:
        return _uncertain("usage", response_id=rid)
    from .handoff import minimal
    row = {"state": "complete", "response_id": rid, "body": minimal(reply)}
    # The time of polling (or receipt import) cannot tell us when generation ended.
    created, completed = reply.get("created_at"), reply.get("completed_at")
    if (type(created) in (int, float) and type(completed) in (int, float)
            and 0 < created <= completed < 253402300800):
        row["completionSeconds"] = round(completed - created, 3)
    return row


def poll(client, trace, rid):
    identifier(rid, locator.RESPONSE)
    identifier(trace, locator.HEX)
    try:
        return _result(client._send("/responses/" + rid), trace, rid)
    except Exception as exc:
        return _uncertain("retrieve", exc, response_id=rid)


def submit(client, line, trace: str) -> dict:
    """POST once. Check a queued request once before creating a short-lived locator."""
    payload = check_request(line, trace)
    try:
        reply = client._send("/responses", body=payload, request_id=trace)
        rid = identifier(reply.get("id"), locator.RESPONSE)
    except Exception as exc:
        return _uncertain("submit", exc)
    try:
        result = _result(reply, trace, rid)
    except Exception as exc:
        return _uncertain("response", exc, response_id=rid)
    if result["state"] != "pending":
        return result
    result = poll(client, trace, rid)
    if result["state"] in ("pending", "uncertain"):
        # A failed GET does not undo the accepted POST. Keep only its original
        # ID, even if the GET returned an unrelated response.
        try:
            file = locator.save(client, trace, rid)
            result["handle"] = check_handle({"file": file, "response": digest(rid)})
        except Exception as exc:
            return _uncertain("locator-save", exc, response_id=rid)
    return result


def retrieve(client, handle, trace: str) -> dict:
    """Use GET only. No download error can cause a new locator or response."""
    identifier(trace, locator.HEX)
    check_handle(handle)
    try:
        rid = identifier(locator.retrieve(client, trace, handle["file"], handle["response"]), locator.RESPONSE)
        if digest(rid) != handle["response"]:
            raise DraftError("Unverified response identifier")
    except locator.ListingError as exc:
        return _uncertain("locator-list", exc, handle=handle)
    except Exception as exc:
        return _uncertain("locator-content", exc, handle=handle)
    result = poll(client, trace, rid)
    if result["state"] in ("pending", "uncertain"):
        result["handle"] = handle
    return result
