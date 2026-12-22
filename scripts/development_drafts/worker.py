"""Owner-dispatched pilot only. Never print source text, credentials or exception bodies."""
import base64
import os
from pathlib import Path
import sys

from issue_analysis_transport import get_draft_access_token, TransportError
from . import desk, evidence, handoff, journal
from .provider import OpenAI, parse_json, RequestError


def run():
    reference = os.environ.pop("DRAFT_RECEIPT_REFERENCE", "")
    event = parse_json(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    if (os.environ["GITHUB_EVENT_NAME"] != "workflow_dispatch"
            or os.environ["GITHUB_WORKFLOW_REF"] !=
            "BootGeekun/urban-ledger/.github/workflows/development-drafts.yml@refs/heads/main"
            or os.environ["GITHUB_REF"] != "refs/heads/main" or os.environ["GITHUB_RUN_ATTEMPT"] != "1"
            or os.environ["GITHUB_REPOSITORY"] != "BootGeekun/urban-ledger"
            or os.environ["GITHUB_ACTOR"] != "BootGeekun" or os.environ["GITHUB_TRIGGERING_ACTOR"] != "BootGeekun"
            or event["inputs"]["operation"] not in ("pilot", "receipt")):
        raise ValueError
    envelope = parse_json(base64.b64decode(event["inputs"]["order"], validate=True))
    ticket = handoff.check_signature(envelope, handoff.pin())
    handoff.owner_order(ticket, os.environ["GITHUB_SHA"], int(os.environ["GITHUB_RUN_NUMBER"]), desk.clock())
    recovery = event["inputs"]["operation"] == "receipt"
    if recovery != bool(reference) or (recovery and ticket["mode"] != "district-read"):
        raise ValueError
    if ticket["mode"] in handoff.DISTRICT:
        from . import bridge
        selected = bridge.validate(ticket)
    else:
        cases = evidence.load_cases(journal.ROOT)
        handoff.public_order(ticket, cases)
    # Validate delivery before allowing a paid operation.
    handoff.seal(ticket["recipient"], {"ok": True})
    client = OpenAI(get_draft_access_token())
    if ticket["mode"] in handoff.DISTRICT:
        receipt = bridge.execute(ticket, selected, client, desk.clock, reference=reference)
    else:
        receipt = handoff.run_remote(ticket, cases, client, desk.clock)
    blob = handoff.seal(ticket["recipient"], receipt)
    with (Path(os.environ["RUNNER_TEMP"]) / "receipt.der").open("xb") as stream:
        stream.write(blob)
    print("Private partial receipt prepared." if receipt.get("stopped") else "Private receipt prepared.")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        run()
    except (RequestError, TransportError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except Exception:
        print("Cannot verify order or delivery. Keep the local reservation.", file=sys.stderr)
        sys.exit(1)
