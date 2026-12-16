"""Only trusted incident numbers cross the analysis dispatch boundary."""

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
from issue_analysis_admission import MARKER, pending_incidents
from report_collection_incidents import GitHub, main


REPO = "BootGeekun/urban-ledger"
ENDPOINT = f"/repos/{REPO}/issues"
BOT = {"login": BOT_LOGIN, "id": BOT_ID, "type": "Bot"}


def response(payload, status=201):
    data = BytesIO(json.dumps(payload).encode())
    data.status = status
    return data


def ticket(number):
    return {"number": number, "state": "open", "user": BOT, "comments": 0,
            "created_at": "2026-12-10T01:03:04Z",
            "body": "<!-- collection-incident:v1:" + "a"*64 + " -->\n<!-- collection-occurrence:v1:10:1:22 -->"}


def sender_code():
    workflow = ROOT / ".github" / "workflows" / "dispatch-issue-analysis.yml"
    text = workflow.read_text()
    snippet = text.split("          python3 -B - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
    return textwrap.dedent(snippet)


def run_sender(candidates, event="schedule", outcomes=None, *, issue="0", retry=""):
    calls = []
    outcomes = list(outcomes or [])

    def fake_run(args, **kwargs):
        calls.append(json.loads(kwargs["input"]))
        outcome = outcomes.pop(0) if outcomes else None
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    env = {"CANDIDATES": candidates, "MANUAL_ISSUE": issue, "GITHUB_EVENT_NAME": event, "RETRY_RUN_ID": retry}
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
        self.assertEqual(self.output.read_text().splitlines(), ["candidates=[11]", "candidates=[11, 12]"])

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
        self.assertEqual(self.output.read_text().splitlines(), ["candidates=[42]"])

    def test_reconcile_only_unreserved_open_incidents_and_ignore_forged_markers(self):
        issues = [
            ticket(1), {**ticket(2), "locked": True}, {**ticket(3), "state": "closed"},
            {**ticket(4), "user": {**BOT, "id": 44}}, {**ticket(5), "pull_request": {}},
            {**ticket(6), "body": ticket(6)["body"] + "\n<!-- collection-recovered:v1:now -->"},
            {**ticket(7), "body": "ordinary issue"}, {**ticket(8), "comments": 1},
            {**ticket(9), "comments": 2}, ticket(10), ticket(11), ticket(12),
        ]
        def read(method, url, payload=None):
            self.assertEqual(method, "GET")
            if "?state=open" in url:
                return response(issues, 200)
            if "/8/comments?" in url:
                return response([{"user": BOT, "body": MARKER}], 200)
            if "/9/comments?" in url:
                return response([{"user": {"id": 44}, "body": MARKER}, {"user": BOT, "body": "再発"}], 200)
            self.assertIn("analyze-issues.yml/runs", url)
            row = {"event": "workflow_dispatch", "head_branch": "main", "actor": BOT,
                   "created_at": "2026-12-12T01:00:00Z"}
            return response({"workflow_runs": [
                {**row, "run_number": 3, "display_title": "Issue analysis / incident / 10", "status": "queued"},
                {**row, "run_number": 2, "display_title": "Issue analysis / incident / 11", "conclusion": "failure"},
                {**row, "run_number": 1, "display_title": "Issue analysis / history / 12",
                 "actor": {"id": 3, "login": "owner"}},
            ]}, 200)
        with patch.object(self.api, "request", side_effect=read):
            self.assertEqual([i["number"] for i in pending_incidents(self.api, REPO, exclude=[1])], [9, 12])

    @patch("report_collection_incidents.report")
    @patch("report_collection_incidents.audit_scheduler_failures", return_value=[])
    @patch("report_collection_incidents.pending_incidents", return_value=[ticket(105)])
    def test_scheduled_audit_finds_missed_incidents_and_manual_reporting_stays_read_only(self, find, audit, report):
        env = {"GITHUB_REPOSITORY": REPO, "GH_TOKEN": "dummy", "DEFAULT_BRANCH": "main",
               "GITHUB_EVENT_NAME": "schedule", "RUN_ID": "22", "ATTEMPT": "1"}
        with patch.dict(os.environ, env), redirect_stdout(StringIO()):
            main()
            self.assertEqual(self.output.read_text(), "candidates=[105]\n")
            report.return_value = ["incident updated"]
            os.environ["GITHUB_EVENT_NAME"] = "workflow_dispatch"
            main()
            find.assert_called_once()
            os.environ["GITHUB_EVENT_NAME"] = "workflow_run"
            main()
            self.assertEqual(find.call_count, 2)
            self.assertEqual(self.output.read_text().splitlines(), ["candidates=[105]"] * 2)
            find.side_effect = TimeoutError("secret")
            with patch("builtins.print") as printer:
                main()
                self.assertIn("::warning::", str(printer.call_args_list))
                self.assertNotIn("secret", str(printer.call_args_list))
            self.assertEqual(self.output.read_text().splitlines(), ["candidates=[105]"] * 2)

    def test_manual_dispatch_accepts_one_number_and_does_not_mask_transport_failures(self):
        calls = run_sender("ignored", "workflow_dispatch", issue="105")
        self.assertEqual(calls, [{"ref": "main", "inputs": {"operation": "incident", "issue_number": "105"}}])
        for issue in ("", "01", "105\n", "105,106", "-1", "9007199254740992"):
            with self.subTest(issue=issue), self.assertRaises(SystemExit):
                run_sender("[]", "workflow_dispatch", issue=issue)
        with self.assertRaisesRegex(SystemExit, "not confirmed"):
            run_sender("[]", "workflow_dispatch", outcomes=[TimeoutError("secret")], issue="105")

    def test_only_manual_dispatch_can_request_recovery_of_a_specific_run(self):
        calls = run_sender("", "workflow_dispatch", issue="105", retry="1234567890")
        self.assertEqual(calls[0]["inputs"],
                         {"issue_number": "105", "operation": "incident", "retry_run_id": "1234567890"})
        for event in ("workflow_run", "schedule"):
            self.assertNotIn("retry_run_id", run_sender("[105]", event, retry="123")[0]["inputs"])
        for number, run_id in (("0", "123"), ("105", "-1"), ("105", "123\n"), ("105", "0")):
            with self.subTest(number=number, run_id=run_id), self.assertRaises(SystemExit):
                run_sender("", "workflow_dispatch", issue=number, retry=run_id)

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
            writer, handoff = text.split(f"\n  {job}:\n", 1)[1].split("\n  analyze-incidents:\n", 1)
            self.assertIn("group: collection-incident-writer", writer)
            self.assertIn("steps.incidents.outputs.candidates", writer)
            self.assertIn("id: incidents", writer)
            self.assertNotIn("actions: write", writer)
            self.assertNotIn("id-token", writer)
            self.assertIn(f"needs: {job}", handoff)
            self.assertIn(f"github.event_name == '{event}'", handoff)
            self.assertIn(f"needs.{job}.outputs.candidates != ''", handoff)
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
