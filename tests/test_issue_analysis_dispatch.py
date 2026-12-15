"""New issue creation is the only event allowed to request analysis."""

from contextlib import redirect_stdout
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from collection_incident_issues import BOT_ID, BOT_LOGIN, upsert_issue
from report_collection_incidents import GitHub


REPO = "BootGeekun/urban-ledger"
ENDPOINT = f"/repos/{REPO}/issues"
BOT = {"login": BOT_LOGIN, "id": BOT_ID, "type": "Bot"}


def response(payload, status=201):
    data = BytesIO(json.dumps(payload).encode())
    data.status = status
    return data


def ticket(number):
    return {"number": number, "state": "open", "user": BOT, "comments": 0}


def sender_code():
    workflow = ROOT / ".github" / "workflows" / "dispatch-issue-analysis.yml"
    text = workflow.read_text()
    snippet = text.split("          python3 -B - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
    return textwrap.dedent(snippet)


def run_sender(created, event="schedule", outcomes=None):
    calls = []
    outcomes = list(outcomes or [])

    def fake_run(args, **kwargs):
        calls.append(json.loads(kwargs["input"]))
        outcome = outcomes.pop(0) if outcomes else None
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    env = {"CREATED": created, "GITHUB_EVENT_NAME": event}
    with patch.dict(os.environ, env), patch.object(subprocess, "run", side_effect=fake_run), redirect_stdout(StringIO()):
        exec(compile(sender_code(), "dispatch-issue-analysis.yml", "exec"), {})
    return calls


class DispatchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name) / "job-output"
        env = patch.dict(os.environ, GITHUB_OUTPUT=str(self.output))
        env.start()
        self.addCleanup(env.stop)
        self.api = GitHub("dummy", REPO)

    def test_confirmed_creations_survive_later_failure(self):
        with patch.object(self.api, "request", side_effect=[
            response(ticket(11)), response(ticket(11)), response(ticket(12)), TimeoutError("unknown")
        ]):
            for _ in range(3):
                self.api("POST", ENDPOINT, payload={})
            with self.assertRaises(TimeoutError):
                self.api("POST", ENDPOINT, payload={})
        self.assertEqual(self.output.read_text().splitlines(), ["created=[11]", "created=[11, 12]"])

    def test_non_creations_cannot_enqueue(self):
        for method, suffix, code, change in [
            ("GET", "/1", 200, {}), ("PATCH", "/1", 200, {}),
            ("POST", "/1/comments", 201, {}), ("POST", "", 202, {}),
            ("POST", "", 201, {"user": {**BOT, "id": 4}}),
            ("POST", "", 201, {"state": "closed"}), ("POST", "", 201, {"pull_request": {}}),
            ("POST", "", 201, {"number": "1\ncreated=2"}), ("POST", "", 201, {"number": True}),
        ]:
            with patch.object(self.api, "request", return_value=response({**ticket(1), **change}, code)):
                self.api(method, ENDPOINT + suffix)
        self.assertFalse(self.output.exists())

    def test_duplicate_occurrence_and_follow_up_comment_do_not_redispatch(self):
        issues = []
        def github(method, url, payload=None):
            if method == "GET" and url.startswith(ENDPOINT + "?"):
                return response(issues, 200)
            if method == "POST" and url == ENDPOINT:
                issues.append({**ticket(42), **payload})
                return response(issues[0])
            if method == "POST" and url == ENDPOINT + "/42/comments":
                return response({"id": 9088})
            raise AssertionError((method, url))

        with patch.object(self.api, "request", side_effect=github):
            for run in (209, 209, 210):
                upsert_issue(self.api, REPO, "source|check|compare-source|job-failed",
                             "source", "check", "job-failed", run, 1, 22)
        self.assertEqual(self.output.read_text().splitlines(), ["created=[42]"])

    def test_sender_dispatches_all_distinct_incidents_in_order(self):
        calls = run_sender("[51, 52, 53, 54, 55, 51]", "workflow_run")
        self.assertEqual([c["inputs"]["issue_number"] for c in calls], ["51", "52", "53", "54", "55"])
        self.assertTrue(all(c["inputs"]["operation"] == "incident" for c in calls))

    def test_sender_failures_are_not_retried_and_siblings_continue_without_exception_text(self):
        with patch("builtins.print") as output:
            calls = run_sender("[61, 62, 63]", outcomes=[TimeoutError("secret"), None, None])
        self.assertEqual([c["inputs"]["issue_number"] for c in calls], ["61", "62", "63"])
        self.assertIn("::warning::", str(output.call_args_list))
        self.assertNotIn("secret", str(output.call_args_list))

    def test_sender_can_exit_before_job_timeout_without_resending(self):
        with patch("time.monotonic", side_effect=[0, 0, 3600]), patch("builtins.print") as output:
            calls = run_sender("[61, 62, 63]")
        self.assertEqual([c["inputs"]["issue_number"] for c in calls], ["61"])
        self.assertIn("2 incidents were not sent", str(output.call_args_list))

    def test_sender_probe_sends_zero_and_rejects_malformed_numbers(self):
        self.assertEqual(run_sender("not-json", "workflow_dispatch")[0]["inputs"]["issue_number"], "0")
        for malformed in ("{}", "[]", "[true]", "[0]", '["4"]'):
            with self.subTest(malformed=malformed), self.assertRaises((SystemExit, TypeError)):
                run_sender(malformed)

    def test_writers_release_the_lock_and_have_no_oidc_or_dispatch_permission(self):
        workflows = ROOT / ".github" / "workflows"
        for path, job, event in [("report-collection-incidents", "report", "workflow_run"),
                                 ("check-data-updates", "audit", "schedule")]:
            text = (workflows / f"{path}.yml").read_text()
            writer, handoff = text.split(f"\n  {job}:\n", 1)[1].split("\n  analyze-new:\n", 1)
            self.assertIn("group: collection-incident-writer", writer)
            self.assertIn("steps.incidents.outputs.created", writer)
            self.assertIn("id: incidents", writer)
            self.assertNotIn("actions: write", writer)
            self.assertNotIn("id-token", writer)
            self.assertIn(f"needs: {job}", handoff)
            self.assertIn(f"github.event_name == '{event}'", handoff)
            self.assertIn(f"needs.{job}.outputs.created != ''", handoff)
            self.assertIn("uses: ./.github/workflows/dispatch-issue-analysis.yml", handoff)
            self.assertNotIn("issues: write", handoff)
        sender = (workflows / "dispatch-issue-analysis.yml").read_text()
        self.assertIn("actions: write", sender)
        self.assertEqual(sender.count(": write"), 1)
        for token in ["id-token", "actions/checkout", "secrets.", "OPENAI_", "eval("]:
            self.assertNotIn(token, sender)
        self.assertIn('"probe" if probe else "incident"', sender)
        self.assertIn('github.run_attempt == \'1\'', sender)
        self.assertIn('vars.ISSUE_ANALYSIS_PAUSED', sender)


if __name__ == "__main__":
    unittest.main()
