"""Test the analysis boundary without GitHub or OpenAI calls."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import analyze_issues as analysis


def example_response(**overrides):
    answer = dict(category="unknown", observed="non-public-observation", hypothesis="不明",
                  impact="収集保留", uncertain="障害の所在", checks=["時刻", "工程"])
    answer.update(overrides)
    return {
        "status": "completed", "output": [
            {"type": "reasoning"}, {"type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": json.dumps(answer)}]}],
        "usage": {"input_tokens": 100, "output_tokens": 40,
                  "input_tokens_details": {"cached_tokens": 20},
                  "output_tokens_details": {"reasoning_tokens": 10}},
    }


class AnalyzeTests(unittest.TestCase):
    def setUp(self):
        clock = patch.object(analysis, "datetime")
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.clock.now.return_value = datetime(2026, 12, 14, 10, 0, tzinfo=analysis.JST)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest = Path(temp.name) / "out.der"
        self.auth = Mock(return_value="fake-access-token")
        self.authorize = Mock(return_value=None)
        self.fetch = Mock(return_value={"cause": "http-403"})
        self.respond = Mock(return_value=example_response())

    def invoke(self, operation, number, **kwargs):
        with redirect_stdout(StringIO()) as log:
            analysis.run(operation, number, auth=self.auth, fetch=self.fetch, authorize=self.authorize,
                         respond=self.respond, destination=self.dest, **kwargs)
        self.assertNotIn("non-public-observation", log.getvalue())
        self.assertNotIn("fake-access-token", log.getvalue())
        return log.getvalue()

    def test_connect_only(self):
        self.assertIn("No inference", self.invoke("connect", "0"))
        self.auth.assert_called_once_with()
        self.authorize.assert_not_called()
        self.fetch.assert_not_called()
        self.respond.assert_not_called()
        self.assertFalse(self.dest.exists())

    def test_manual_cases_restricted_before_token_exchange(self):
        for mode, issue in [("connect", "105"), ("history", "1"), ("history", "0105"),
                            ("history", "88\n"), ("other", "76"), ("probe", "9"),
                            ("incident", "0"), ("incident", "10\n"), ("incident", "2e3")]:
            with self.assertRaises(ValueError):
                self.invoke(mode, issue)
        self.fetch.assert_not_called()
        self.auth.assert_not_called()
        self.respond.assert_not_called()

    def test_probe_and_denied_attempt_do_not_get_tokens(self):
        self.assertIn("Bot dispatch", self.invoke("probe", "0"))
        self.authorize.assert_called_once_with("probe", "0", self.clock.now.return_value)
        self.authorize.return_value = "daily limit reached"
        self.assertIn("daily limit reached", self.invoke("incident", "100"))
        self.fetch.assert_not_called()
        self.auth.assert_not_called()
        self.respond.assert_not_called()
        self.assertFalse(self.dest.exists())

    def test_new_incident_uses_live_evidence(self):
        self.invoke("incident", "107")
        self.fetch.assert_called_once_with(107, historical=False)
        self.respond.assert_called_once()
        self.assertTrue(self.dest.exists())

    def test_midnight_between_reservation_and_submission(self):
        for end in (datetime(2026, 12, 14, 23, 59, 59, tzinfo=analysis.JST),
                    datetime(2026, 12, 15, 0, 0, tzinfo=analysis.JST)):
            self.clock.now.side_effect = [self.clock.now.return_value, end]
            self.assertIn("midnight", self.invoke("incident", "107"))
        self.respond.assert_not_called()
        self.assertFalse(self.dest.exists())

    def test_invalid_input_or_recipient_blocks_inference(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke("history", "88", recipient=self.dest)
        self.fetch.return_value = {"example": "街" * 1100}
        with self.assertRaises(ValueError):
            self.invoke("history", "76")
        self.auth.assert_not_called()
        self.respond.assert_not_called()

    def test_only_ciphertext_is_saved_and_usage_is_reported(self):
        cert = self.dest.with_suffix(".crt")
        key = self.dest.with_suffix(".key")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-noenc", "-days", "1",
                        "-subj", "/CN=local-test", "-keyout", str(key), "-out", str(cert)],
                       check=True, capture_output=True, timeout=10)
        log = self.invoke("history", "105", recipient=cert)
        self.fetch.assert_called_once_with(105, historical=True)
        self.auth.assert_called_once_with()
        self.respond.assert_called_once()
        token, payload = self.respond.call_args.args
        self.assertEqual(token, "fake-access-token")
        self.assertEqual(json.loads(payload["input"]), self.fetch.return_value)
        self.assertFalse(payload["store"])
        self.assertEqual(payload["tools"], [])
        self.assertTrue(payload["text"]["format"]["strict"])
        self.assertLessEqual(payload["max_output_tokens"], 1600)
        self.assertIn('"cached_tokens": 20', log)
        encrypted = self.dest.read_bytes()
        self.assertNotIn(b"non-public-observation", encrypted)
        command = ["openssl", "cms", "-decrypt", "-inform", "DER", "-binary", "-inkey", str(key)]
        report = subprocess.run(command, input=encrypted, check=True, capture_output=True, timeout=10)
        self.assertNotIn(b"fake-access-token", report.stdout)
        document = json.loads(report.stdout)
        self.assertEqual(document["issue"], 105)
        self.assertEqual(document["result"]["observed"], "non-public-observation")
        self.assertEqual(document["usage"]["reasoning_tokens"], 10)
        corrupt = encrypted[:-1] + bytes([encrypted[-1] ^ 1])
        self.assertNotEqual(subprocess.run(command, input=corrupt, capture_output=True,
                                           timeout=10).returncode, 0)

    def test_bad_report_or_usage_rejected(self):
        incomplete = example_response()
        incomplete.update(status="incomplete")
        excessive = example_response()
        excessive["usage"]["output_tokens"] = analysis.OUTPUT_LIMIT + 1
        invalid = example_response()
        invalid["usage"]["input_tokens"] = True
        multiple = example_response()
        multiple["output"].append(multiple["output"][1])
        for case in [incomplete, multiple, excessive, invalid, example_response(checks=["確認"]),
                     example_response(impact=""), example_response(category="other"),
                     example_response(action="something")]:
            with self.assertRaises(ValueError):
                analysis.validate_response(case)

    @patch.dict(analysis.os.environ, GH_TOKEN="fake", OPERATION="history", ISSUE_NUMBER="76",
                RUNNER_TEMP="/tmp", GITHUB_RUN_ID="1", GITHUB_RUN_NUMBER="1")
    @patch.object(analysis, "admit", return_value=None)
    @patch.object(analysis, "evidence", return_value={"cause": "job-failed"})
    @patch.object(analysis, "get_access_token", return_value="fake-access-token")
    @patch.object(analysis, "create_response", side_effect=TimeoutError("never-log-me"))
    def test_no_inference_retry_and_no_exception_text(self, respond, auth, evidence, admit):
        with redirect_stderr(StringIO()) as err:
            self.assertEqual(analysis.main(), 1)
        self.assertNotIn("never-log-me", err.getvalue())
        self.assertIn("TimeoutError", err.getvalue())
        respond.assert_called_once()

    def test_pinned_read_only_workflow(self):
        workflow = (ROOT / ".github/workflows/analyze-issues.yml").read_text()
        for token in ["github.ref == 'refs/heads/main'", "github.run_attempt == '1'",
                      "github.actor == github.repository_owner", "vars.ISSUE_ANALYSIS_PAUSED",
                      "persist-credentials: false", "retention-days: 14", "id-token: write"]:
            self.assertIn(token, workflow)
        self.assertEqual(workflow.count(": write"), 1)
        self.assertIn("github.actor_id == '41898282'", workflow)
        self.assertIn("type: number", workflow)
        self.assertIn("if: steps.analyze.outputs.encrypted == 'true'", workflow)
        self.assertNotIn("secrets.", workflow)
        self.assertNotIn("pull_request", workflow)
        for line in workflow.splitlines():
            if "uses:" in line:
                self.assertRegex(line, r"actions/[\w-]+@[0-9a-f]{40} ")


if __name__ == "__main__":
    unittest.main()
