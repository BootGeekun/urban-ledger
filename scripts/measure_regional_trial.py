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

from issue_analysis_transport import TransportError, create_response, get_access_token


# The digest binds the prompts, area IDs, evidence hashes and public recipient
# certificate together. No owner-provided free text or recipient overrides.
DIGEST = "0c54ae5e0917d83c7e19f3bee7eaae21ef1042fb3cf333587e1158c6176056ca"
MODELS = ("gpt-6-luna", "gpt-6.2-sol", "gpt-6.3-astra")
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
    if len(cases) != 30 or len({c["id"] for c in cases}) != 30:
        raise ValueError("Expected 30 areas")
    return cases, sample["certificate"]


def payload(model, text):
    return {
        "model": model, "input": text, "tools": [], "store": False,
        "service_tier": "default", "max_output_tokens": 2048, "reasoning": {"effort": "low"},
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


def run(cases, certificate, directory):
    # Fail before inference if the local OpenSSL installation is incompatible.
    seal(certificate, {"test": True})
    deadline = monotonic() + 35 * 60
    complete = 0
    refresh = 0
    token = None
    for index, case in enumerate(cases):
        # Rotate first, second and third place evenly. Each request is independent.
        order = MODELS[index % 3:] + MODELS[:index % 3]
        for offset, model in enumerate(order):
            if monotonic() >= deadline:
                raise TimeoutError("Reserve time for partial results")
            number = index * 3 + offset + 1
            body = payload(model, case["prompt"])
            if token is None or monotonic() >= refresh:
                token = get_access_token()
                refresh = monotonic() + 180
            print(f"Request {number}/90 ({model})", flush=True)
            started = datetime.now(timezone.utc).isoformat()
            before = monotonic()
            reply = create_response(token, body)
            elapsed = round((monotonic() - before) * 1000, 2)
            messages = [part["text"] for entry in reply["output"] if entry["type"] == "message"
                        and entry.get("role") == "assistant" for part in entry["content"]
                        if part["type"] == "output_text"]
            record = {
                "area": case["id"], "hash": case["hash"], "model": model, "number": number,
                "returned_model": reply.get("model"), "tier": reply.get("service_tier"),
                "startedAt": started, "elapsedMs": elapsed, "status": reply.get("status"),
                "usage": reply.get("usage"), "messages": messages,
            }
            # Only final text and measurement fields. Never log the response or OIDC data.
            (directory / f"{number:02}.der").write_bytes(seal(certificate, record))
            complete += int(is_complete(record))
            print(f"Recorded {number}/90, complete {complete}", flush=True)
    if complete != 90:
        raise ValueError("Some completions require review")


def main():
    if (os.getenv("GITHUB_WORKFLOW_REF") != "BootGeekun/urban-ledger/.github/workflows/analyze-issues.yml@refs/heads/main"
            # One run number binds the entire experiment, even across new dispatches.
            or os.getenv("GITHUB_RUN_NUMBER") != "11"
            or os.getenv("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or os.getenv("GITHUB_ACTOR_ID") != "113949483" or os.getenv("GITHUB_RUN_ATTEMPT") != "1"):
        raise ValueError("Owner main dispatch required")
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    cases, recipient = read_sample(event, datetime.now(timezone.utc))
    directory = Path(os.environ["RUNNER_TEMP"]) / "regional-trial"
    directory.mkdir(mode=0o700)
    certificate = directory / "recipient.crt"
    certificate.write_text(recipient, encoding="ascii")
    run(cases, certificate, directory)


if __name__ == "__main__":
    try:
        main()
    except TransportError as exc:
        print(f"::error::{exc}. No retry.", file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"::error::Regional trial stopped ({type(exc).__name__}). No retry.", file=sys.stderr)
        sys.exit(1)
