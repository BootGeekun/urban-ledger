"""Exercise diagnosis, usage estimates and the read/write boundary without API access."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import analyze_issues as analysis
from issue_analysis_evidence import VerifiedIncident
from issue_analysis_report import estimate_usd, render_report


def example_response(**overrides):
    answer = dict(category="unknown", hypothesis="確認用の診断文",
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
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.summary = Path(temp.name) / "summary"
        self.output = Path(temp.name) / "output"
        env = patch.dict(analysis.os.environ, GH_TOKEN="fake", OPERATION="incident", ISSUE_NUMBER="107",
                         GITHUB_RUN_ID="1", GITHUB_RUN_NUMBER="1", GITHUB_OUTPUT=str(self.output),
                         GITHUB_STEP_SUMMARY=str(self.summary), SHOW_HISTORY_SUMMARY="false")
        env.start()
        self.addCleanup(env.stop)
        self.auth = Mock(return_value="fake-access-token")
        self.authorize = Mock(return_value=None)
        self.incident = VerifiedIncident({
            "source": "nta-road-maps", "stage": "check", "step": "compare-source",
            "cause": "http-403", "failed_at": "2026-12-13T15:32:01Z",
            "observations": {"http_status": 403, "exit_code": 65},
        }, "1" * 64)
        self.fetch = Mock(return_value=self.incident)
        self.respond = Mock(return_value=example_response())

    def invoke(self, operation, number):
        with redirect_stdout(StringIO()) as log:
            packet = analysis.run(operation, number, auth=self.auth, fetch=self.fetch,
                                  authorize=self.authorize, respond=self.respond)
        self.assertNotIn("確認用の診断文", log.getvalue())
        self.assertNotIn("fake-access-token", log.getvalue())
        return packet, log.getvalue()

    def test_connect_only(self):
        packet, message = self.invoke("connect", "0")
        self.assertIn("No inference", message)
        self.assertIsNone(packet)
        self.auth.assert_called_once_with()
        self.authorize.assert_not_called()
        self.fetch.assert_not_called()
        self.respond.assert_not_called()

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
        packet, message = self.invoke("probe", "0")
        self.assertIn("Bot dispatch", message)
        self.assertIsNone(packet)
        self.authorize.return_value = "duplicate incident"
        packet, message = self.invoke("incident", "100")
        self.assertIn("duplicate incident", message)
        self.assertIsNone(packet)
        self.fetch.assert_not_called()
        self.auth.assert_not_called()
        self.respond.assert_not_called()

    @patch.object(analysis, "datetime")
    def test_incident_near_midnight_uses_verified_facts_and_astra(self, clock):
        clock.now.return_value = datetime(2026, 12, 14, 23, 59, 59, tzinfo=analysis.JST)
        packet, log = self.invoke("incident", "107")
        self.authorize.assert_called_once_with("incident", "107", clock.now.return_value)
        self.fetch.assert_called_once_with(107, historical=False)
        self.auth.assert_called_once_with()
        self.respond.assert_called_once()
        token, payload = self.respond.call_args.args
        self.assertEqual(token, "fake-access-token")
        self.assertEqual(json.loads(payload["input"]), self.incident.facts)
        self.assertNotIn(self.incident.body_sha256, json.dumps(payload))
        self.assertFalse(payload["store"])
        self.assertEqual(payload["tools"], [])
        self.assertTrue(payload["text"]["format"]["strict"])
        self.assertEqual(payload["model"], "gpt-6.3-astra")
        self.assertEqual(payload["reasoning"], {"effort": "low"})
        self.assertEqual(payload["max_output_tokens"], 8192)
        self.assertEqual(packet["issue"], 107)
        self.assertEqual(packet["started_at"], clock.now.return_value.isoformat())
        self.assertEqual(packet["body_sha256"], self.incident.body_sha256)
        self.assertEqual(packet["usage"]["reasoning_tokens"], 10)
        self.assertIn('"estimated_usd": "0.002248"', log)
        self.assertFalse(self.summary.exists())

    def test_history_is_never_delivered_and_summary_is_opt_in(self):
        self.assertIsNone(self.invoke("history", "105")[0])
        self.fetch.assert_called_once_with(105, historical=True)
        self.assertFalse(self.summary.exists())
        with patch.dict(analysis.os.environ, SHOW_HISTORY_SUMMARY="true"):
            self.assertIsNone(self.invoke("history", "88")[0])
        summary = self.summary.read_text()
        self.assertIn("過去事例の試験（Issue 88）", summary)
        self.assertIn("確認用の診断文", summary)
        self.assertIn("概算 $0.002248", summary)
        self.assertFalse(self.output.exists())

    def test_invalid_input_blocks_inference(self):
        self.fetch.return_value = VerifiedIncident({"example": "街" * 1100}, "1" * 64)
        with self.assertRaises(ValueError):
            self.invoke("history", "76")
        self.auth.assert_not_called()
        self.respond.assert_not_called()

    def test_cost_charges_cached_input_once_and_includes_reasoning_in_output(self):
        for total, hits, output, reasoning, cost in (
            (713, 0, 311, 0, "0.018144"), (100, 20, 40, 10, "0.002248"),
            (1, 1, 0, 0, "0.0000004"), (1000, 0, 8192, 8000, "0.33568"),
        ):
            self.assertEqual(estimate_usd(dict(input_tokens=total, cached_tokens=hits,
                                               output_tokens=output, reasoning_tokens=reasoning)), cost)

    def test_incomplete_report_records_cost_and_stops(self):
        self.respond.return_value.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})
        with redirect_stdout(StringIO()) as log, self.assertRaises(ValueError):
            analysis.validate_response(self.respond.return_value, self.incident.facts)
        self.assertIn("Output limit reached", log.getvalue())
        self.assertIn('"estimated_usd": "0.002248"', log.getvalue())
        self.assertNotIn("確認用の診断文", log.getvalue())

    def test_bad_report_or_usage_rejected(self):
        excessive = example_response()
        excessive["usage"]["output_tokens"] = analysis.OUTPUT_LIMIT + 1
        invalid = example_response()
        invalid["usage"]["input_tokens"] = True
        multiple = example_response()
        multiple["output"].append(multiple["output"][1])
        for case in [multiple, excessive, invalid, example_response(checks=["確認"]),
                     example_response(impact=""), example_response(category="other"),
                     example_response(action="something"), example_response(observed="全サービスが停止"),
                     example_response(hypothesis="長" * 601)]:
            with redirect_stdout(StringIO()), self.assertRaises(ValueError):
                analysis.validate_response(case, self.incident.facts)

    def test_no_active_markup_or_credential_like_content(self):
        for value in ["@someone", "＠someone", "fixes #12", "\nready=true", "https://example.org",
                      "![x](url)", "<!-- collection-occurrence:v1:1:2:3 -->", "ghp_fakeexample123",
                      "Bearer somesecret", "sk-proj-examplekey", "::warning::", "\u202e文字", "a\x00b"]:
            with self.subTest(value=value), redirect_stdout(StringIO()), self.assertRaises(ValueError):
                analysis.validate_response(example_response(checks=["時刻", value]), self.incident.facts)
        with redirect_stdout(StringIO()):
            report, usage = analysis.validate_response(
                example_response(impact="失敗 **検出** と workflow_dispatch"), self.incident.facts)
        self.assertIn(r"失敗 \*\*検出\*\* と workflow\_dispatch", render_report(report, usage))

    def run_main(self):
        with (patch.object(analysis, "admit", self.authorize), patch.object(analysis, "evidence", self.fetch),
              patch.object(analysis, "get_access_token", self.auth), patch.object(analysis, "create_response", self.respond),
              redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err):
            status = analysis.main()
        log = out.getvalue() + err.getvalue()
        self.assertNotIn("確認用の診断文", log)
        self.assertNotIn("fake-access-token", log)
        return status, log

    def test_only_validated_packet_crosses_job_boundary(self):
        self.assertEqual(self.run_main()[0], 0)
        line, flag = self.output.read_text().splitlines()
        self.assertEqual(flag, "ready=true")
        self.assertTrue(line.startswith("packet="))
        packet = json.loads(line.removeprefix("packet="))
        self.assertEqual(set(packet), {"issue", "body_sha256", "started_at", "report", "usage"})
        self.assertNotIn("http-403", line)
        self.assertNotIn("fake-access-token", line)
        self.assertEqual(packet["report"]["hypothesis"], "確認用の診断文")
        self.assertIn("2026年12月14日 00:32:01（日本時間）", packet["report"]["observed"])
        self.assertIn("HTTP 403、終了コード 65", packet["report"]["observed"])

    def test_no_inference_retry_or_publication_on_error(self):
        self.respond.side_effect = TimeoutError("never-log-me")
        status, log = self.run_main()
        self.assertEqual(status, 1)
        self.assertNotIn("never-log-me", log)
        self.assertIn("TimeoutError", log)
        self.respond.assert_called_once()
        self.assertFalse(self.output.exists())

    def test_workflows_separate_oidc_and_writes(self):
        workflows = ROOT / ".github/workflows"
        workflow = (workflows / "analyze-issues.yml").read_text()
        diagnose, publish = workflow.split("\n  publish:\n")
        for token in ["github.ref == 'refs/heads/main'", "github.run_attempt == '1'",
                      "github.actor == github.repository_owner", "vars.ISSUE_ANALYSIS_PAUSED",
                      "persist-credentials: false", "id-token: write", "issues: read"]:
            self.assertIn(token, diagnose)
        self.assertEqual(diagnose.count(": write"), 1)
        before, trial = diagnose.split("      - name: Measure the fixed public sample")
        trial, normal = trial.split("      - name: Verify the identity")
        self.assertNotIn("upload-artifact", before + normal + publish)
        self.assertIn("if: inputs.operation != 'regional-trial'", normal)
        self.assertIn("if: inputs.operation == 'regional-trial'", trial)
        self.assertIn("!cancelled() && inputs.operation == 'regional-trial'", trial)
        self.assertIn("regional-trial/*.der", trial)
        self.assertNotIn("GH_TOKEN", trial)
        self.assertNotIn("GITHUB_OUTPUT", trial)
        self.assertIn("needs: diagnose", publish)
        self.assertIn("needs.diagnose.outputs.ready == 'true'", publish)
        self.assertIn("needs.diagnose.outputs.packet", publish)
        self.assertIn("uses: ./.github/workflows/comment-issue-analysis.yml", publish)
        writer = (workflows / "comment-issue-analysis.yml").read_text()
        self.assertNotIn("issue_number:", publish)
        self.assertNotIn("issue_number:", writer)
        self.assertIn("ISSUE_NUMBER: ${{ github.event.inputs.issue_number }}", writer)
        self.assertIn("RETRY_RUN_ID: ${{ inputs.retry_run_id }}", diagnose)
        self.assertIn("format(' / retry {0}', inputs.retry_run_id)", workflow)
        for text in (publish, writer):
            for token in ["'incident'", "github.run_attempt == '1'", "github.actor_id == '41898282'",
                          "vars.ISSUE_ANALYSIS_PAUSED", "issues: write"]:
                self.assertIn(token, text)
            self.assertNotIn("id-token", text)
            self.assertNotIn("OPENAI_", text)
            self.assertEqual(text.count(": write"), 1)
        self.assertIn("group: collection-incident-writer", writer)
        self.assertIn("persist-credentials: false", writer)
        self.assertIn("workflow_call:", writer)
        self.assertIn("analyze-issues.yml@refs/heads/main", writer)
        for line in (workflow + writer).splitlines():
            if "uses: actions/" in line:
                self.assertRegex(line, r"actions/[\w-]+@[0-9a-f]{40} ")
            if line.strip().startswith("run:"):
                self.assertNotIn("${{", line)


if __name__ == "__main__":
    unittest.main()
