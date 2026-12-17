"""One owner-initiated comparison on fixed public statistics. Remove after the trial."""

from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
import base64
import gzip
import hashlib
import json
import os
import subprocess
import sys

from issue_analysis_transport import TransportError, _request_json, create_response, get_access_token


# The digest binds the prompts, area IDs, evidence hashes and public recipient
# certificate together. No owner-provided free text or recipient overrides.
DIGEST = "c4dcc77975f8f4cbcbf0c47427813cd28ec7f470809a62fef11bd8ac8d938823"
INTENTS = ("sell", "buy", "move", "use")
FIELDS = {
    "title": {"type": "string"}, "body": {"type": "string"}, "next": {"type": "string"},
    "evidence": {"type": "array", "items": {"type": "string"}},
}


def read_sample(event, now):
    inputs = event["inputs"]
    if (inputs.get("operation") != "regional-trial" or str(inputs.get("issue_number")) != "0"
            or inputs.get("retry_run_id") or str(inputs.get("show_history_summary", "false")).lower() != "false"
            or now >= datetime(2026, 12, 18, 8, tzinfo=timezone.utc)):
        raise ValueError("Not a trial")
    encoded = inputs["trial_sample"].encode("ascii")
    if hashlib.sha256(encoded).hexdigest() != DIGEST:
        raise ValueError("Not the approved sample")
    sample = json.loads(gzip.decompress(base64.b64decode(encoded, validate=True)))
    cases = sample["cases"]
    questions = sample["questions"]
    if (len(cases) != 60 or len({c["id"] for c in cases}) != 60
            or [q["name"] for q in questions] != list(INTENTS)
            or any(q["type"] != "choice" for q in questions)
            or sum(bool(c["generate"]) for c in cases) != 16
            or any(c["generate"] and list(c["generate"]) != list(INTENTS) for c in cases)):
        raise ValueError("Unexpected scope")
    return cases, questions, sample["certificate"]


def payload(text):
    return {
        "model": "gpt-6.2-sol", "input": text, "tools": [], "store": False,
        "service_tier": "default", "max_output_tokens": 768, "reasoning": {"effort": "low"},
        "text": {"format": {
            "type": "json_schema", "name": "reading", "strict": True,
            "schema": {"type": "object", "additionalProperties": False,
                       "properties": FIELDS, "required": list(FIELDS)},
        }},
    }


def seal(certificate, record):
    return subprocess.run(
        ["openssl", "cms", "-encrypt", "-binary", "-aes-256-gcm", "-outform", "DER", str(certificate)],
        input=json.dumps(record, ensure_ascii=False, allow_nan=False).encode(),
        capture_output=True, check=True, timeout=10,
    ).stdout


def is_complete(record):
    if record["status"] != "completed" or len(record["messages"]) != 1 or not record["usage"]:
        return False
    try:
        result = json.loads(record["messages"][0])
    except (ValueError, TypeError):
        return False
    return (isinstance(result, dict) and result.keys() == FIELDS.keys()
            and all(isinstance(result[k], str) and result[k].strip() for k in ["title", "body", "next"])
            and isinstance(result["evidence"], list) and bool(result["evidence"]))


def decide(token, text, questions):
    return _request_json(
        "OpenAI Decisions", "api.openai.com", "/v1/decisions",
        payload={"model": "gpt-6-luna", "input": text, "questions": questions},
        bearer=token, timeout=60,
    )


def run(cases, questions, certificate, directory):
    seal(certificate, {"test": True})
    deadline = monotonic() + 35 * 60
    refresh = 0
    token = None
    complete = 0
    # Paired observations independent of the router. No generated content is an input.
    plan = [(c, intent) for c in cases for intent in c["generate"]]
    plan.extend((c, None) for c in cases)
    for number, (case, intent) in enumerate(plan, 1):
        if monotonic() >= deadline:
            raise TimeoutError("Reserve time for partial results")
        if token is None or monotonic() >= refresh:
            token = get_access_token()
            refresh = monotonic() + 180
        print(f"Request {number}/{len(plan)}", flush=True)
        started = datetime.now(timezone.utc).isoformat()
        before = monotonic()
        if intent:
            reply = create_response(token, payload(case["generate"][intent]))
        else:
            reply = decide(token, case["decision"], questions)
        record = {
            "area": case["id"], "hash": case["hash"], "intent": intent, "number": number,
            "returned_model": reply.get("model"), "tier": reply.get("service_tier"),
            "startedAt": started, "elapsedMs": round((monotonic() - before) * 1000, 2),
            "usage": reply.get("usage"),
        }
        if intent:
            record["status"] = reply.get("status")
            record["messages"] = [
                part["text"] for entry in reply["output"] if entry["type"] == "message"
                and entry.get("role") == "assistant" for part in entry["content"]
                if part["type"] == "output_text"
            ]
            complete += int(is_complete(record))
        else:
            record["answers"] = [
                {k: a.get(k) for k in ("name", "type", "choice", "confidence")}
                for a in reply["answers"]
            ]
            complete += int(bool(record["usage"]) and len(record["answers"]) == len(INTENTS)
                            and all(a["type"] == "choice" for a in record["answers"]))
        (directory / f"{number:03}.der").write_bytes(seal(certificate, record))
    if complete != len(plan):
        raise ValueError("Some completions require review")


def main():
    if (os.getenv("GITHUB_WORKFLOW_REF") != "BootGeekun/urban-ledger/.github/workflows/analyze-issues.yml@refs/heads/main"
            # One run number binds the entire experiment, even across new dispatches.
            or os.getenv("GITHUB_RUN_NUMBER") != "12"
            or os.getenv("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or os.getenv("GITHUB_ACTOR_ID") != "113949483" or os.getenv("GITHUB_RUN_ATTEMPT") != "1"):
        raise ValueError("Owner main dispatch required")
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    cases, questions, recipient = read_sample(event, datetime.now(timezone.utc))
    directory = Path(os.environ["RUNNER_TEMP"]) / "regional-trial"
    directory.mkdir(mode=0o700)
    certificate = directory / "recipient.crt"
    certificate.write_text(recipient, encoding="ascii")
    run(cases, questions, certificate, directory)


if __name__ == "__main__":
    try:
        main()
    except TransportError as exc:
        print(f"::error::{exc}. No retry.", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"::error::Regional trial stopped ({type(exc).__name__}). No retry.", file=sys.stderr)
        sys.exit(1)
