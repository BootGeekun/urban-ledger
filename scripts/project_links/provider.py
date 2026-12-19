"""Request and cache private project votes. Callers verify every answer against current evidence."""

from datetime import datetime, timezone
from http.client import HTTPException
import json
import re

import draft_regional_insight as draft
from insights import budget
from insights.inputs import digest
from issue_analysis_transport import TransportError


MODELS = {"analyst": budget.SOL, "skeptic": budget.SOL, "arbiter": budget.ASTRA}
MAX_REQUEST_BYTES = 64 * 1024
MAX_OUTPUT_TOKENS = 8192
REQUEST_FIELDS = {
    "model", "instructions", "input", "text", "max_output_tokens", "service_tier", "tools",
    "store", "prompt_cache_options", "reasoning",
}
HELD = {"pending", "unknown", "overrun", "rejected", "auth_rejected"}
INVALID_REPLY = (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError)


def request_id(case_id, role, payload):
    return digest({"caseId": case_id, "role": role, "payload": payload})


def _input_estimate(role, payload):
    # Match the actual transport, including JSON escaping and the output schema.
    size = len(json.dumps(payload, allow_nan=False).encode())
    fmt = payload["text"]["format"]
    if (
        payload.keys() != REQUEST_FIELDS or role not in MODELS or payload["model"] != MODELS[role]
        or not isinstance(payload["instructions"], str) or not isinstance(payload["input"], str)
        or payload["service_tier"] != "default" or payload["tools"] != [] or payload["store"] is not False
        or payload["prompt_cache_options"] != {"mode": "explicit"} or payload["reasoning"] != {"effort": "low"}
        or fmt["type"] != "json_schema" or fmt["strict"] is not True or not isinstance(fmt["schema"], dict)
        or type(payload["max_output_tokens"]) is not int or not 0 < payload["max_output_tokens"] <= MAX_OUTPUT_TOKENS
        or size > MAX_REQUEST_BYTES
    ):
        raise ValueError("Invalid project vote settings")
    return size + draft.INPUT_TOKEN_HEADROOM


def _object(text):
    obj = json.loads(text, object_pairs_hook=draft.unique_json)
    if not isinstance(obj, dict):
        raise ValueError("Expected a project vote object")
    # Reject nonfinite numbers (including floating point overflow) and invalid Unicode.
    draft.compact(obj).encode()
    return obj


def _answer(reply):
    if (reply["status"] != "completed" or reply.get("error") is not None
            or reply.get("incomplete_details") is not None or not isinstance(reply["output"], list)):
        raise ValueError("Incomplete vote")
    message, = [item for item in reply["output"] if item["type"] != "reasoning"]
    if (message["type"] != "message" or message["role"] != "assistant"
            or message.get("status", "completed") != "completed" or not isinstance(message["content"], list)):
        raise ValueError("Unexpected vote message")
    part, = message["content"]
    if part["type"] != "output_text" or not isinstance(part["text"], str):
        raise ValueError("Unexpected vote content")
    return _object(part["text"])


def _read(db, fingerprint, purpose, model):
    row = db.execute(
        "SELECT status, purpose, model, draft FROM drafts WHERE fingerprint = ?", (fingerprint,)
    ).fetchone()
    if row is None:
        return "not_requested", None
    if row["purpose"] != purpose or row["model"] != model:
        return "invalid_cache", None
    if row["status"] in HELD:
        return row["status"], None
    if row["status"] == "saved":
        try:
            saved = _object(row["draft"])
            if (saved.keys() == {"requestId", "answer"} and saved["requestId"] == fingerprint
                    and isinstance(saved["answer"], dict)):
                return "cached", saved["answer"]
        except INVALID_REPLY:
            pass
    return "invalid_cache", None


class Voter:
    """Share the UTC budget with regional drafts, including across concurrent processes."""

    def __init__(self, db, *, key=None, limit=0, retry_auth=False, before_send=None):
        if type(limit) is not int or limit < 0 or type(retry_auth) is not bool:
            raise ValueError("Invalid vote limit or retry mode")
        if key is not None and (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9._~-]+", key)):
            raise ValueError("Invalid API credentials")
        self.db = db
        self.before_send = before_send
        self._key = key
        self.limit = limit
        self.sent = 0
        self.blocked = 0
        self.retry_auth = retry_auth

    def stop_sending(self):
        """An invalid or interrupted response must not drain the rest of a batch."""
        self._key = None

    def vote(self, case_id, role, payload):
        fingerprint = request_id(case_id, role, payload)

        def result(status, answer=None):
            return {"status": status, "requestId": fingerprint, "answer": answer}

        try:
            estimated = _input_estimate(role, payload)
        except INVALID_REPLY:
            return result("invalid_request")
        if not isinstance(case_id, str) or not case_id:
            return result("invalid_request")
        if self.db is None:
            return result("not_requested")
        model, limit = MODELS[role], payload["max_output_tokens"]
        purpose = f"project-link-{role}"
        prior = _read(self.db, fingerprint, purpose, model)
        # Retry mode can only revisit a confirmed zero-cost authentication rejection.
        eligible = "auth_rejected" if self.retry_auth else "not_requested"
        if self._key is None or self.sent >= self.limit or prior[0] != eligible:
            return result(*prior)

        try:
            existing = budget.reserve(
                self.db, fingerprint=fingerprint, now=datetime.now(timezone.utc), model=model,
                area_code="project-link", purpose=purpose, input_estimate=estimated,
                output_limit=limit, retry_auth=self.retry_auth,
            )
        except budget.BudgetError:
            self.blocked += 1
            return result("budget_blocked")
        if existing is not None:
            # Another process acquired this reservation after our earlier read.
            return result(*_read(self.db, fingerprint, purpose, model))

        reference = budget.client_request_id(self.db, fingerprint)
        if self.before_send:
            self.before_send()
        self.sent += 1
        try:
            reply = draft.request_once(payload, self._key, reference)
            counts, spent = draft.usage_from(reply, model=model)
        except draft.AuthenticationRejected:
            budget.auth_rejected(self.db, fingerprint)
            self.stop_sending()
            return result("auth_rejected")
        except (TransportError, HTTPException, OSError, *INVALID_REPLY):
            # One timeout, provider outage or unknown charge must not consume
            # the remaining queue. Continue reading already verified answers.
            self.stop_sending()
            budget.finish(self.db, fingerprint, "unknown")
            return result("unknown")

        accounting = {"spent": spent, "usage": draft.compact(counts)}
        if (counts["inputTokens"] > estimated or counts["outputTokens"] > limit
                or spent > budget.reservation(estimated, limit, model=model)):
            budget.finish(self.db, fingerprint, "overrun", **accounting)
            self.stop_sending()
            return result("overrun")
        try:
            answer = _answer(reply)
        except INVALID_REPLY:
            budget.finish(self.db, fingerprint, "rejected", **accounting)
            self.stop_sending()
            return result("rejected")
        saved = draft.compact({"requestId": fingerprint, "answer": answer})
        budget.finish(self.db, fingerprint, "saved", draft=saved, **accounting)
        return result("saved", answer)
