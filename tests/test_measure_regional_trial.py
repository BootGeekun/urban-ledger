"""Offline checks for the fixed manual sample."""

from contextlib import redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import base64
import gzip
import hashlib
import json
import sys
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import measure_regional_trial as trial


def sample():
    return [{"id": str(i), "prompt": "fixed data " + str(i), "hash": "digest"} for i in range(30)]


class RegionalTrialTest(unittest.TestCase):
    def test_rejects_changed_data_expiration_and_other_operations(self):
        cases = sample()
        payload = gzip.compress(json.dumps({"cases": cases, "certificate": "sample"}).encode())
        encoded = base64.b64encode(payload)
        event = {"operation": "regional-trial", "trial_sample": encoded.decode(), "issue_number": "0"}
        now = datetime(2026, 12, 17, tzinfo=timezone.utc)
        expired = datetime(2026, 12, 18, 8, tzinfo=timezone.utc)
        with patch.object(trial, "DIGEST", hashlib.sha256(encoded).hexdigest()):
            self.assertEqual(trial.read_sample({"inputs": event}, now), (cases, "sample"))
            for override in [{"operation": "incident"}, {"show_history_summary": "true"},
                             {"issue_number": "105"}, {"trial_sample": encoded.decode() + "="}]:
                with self.assertRaises(ValueError):
                    trial.read_sample({"inputs": {**event, **override}}, now)
            with self.assertRaises(ValueError):
                trial.read_sample({"inputs": event}, expired)

    def test_one_call_per_model_and_area_without_publishing(self):
        text = json.dumps({"title": "t", "body": "unreviewed", "next": "n", "evidence": ["e"]})
        record = {"usage": {"input_tokens": 100}, "status": "completed",
                  "output": [{"type": "reasoning"}, {"type": "message", "role": "assistant",
                              "content": [{"type": "output_text", "text": text}]}]}
        with (TemporaryDirectory() as tmp, redirect_stdout(StringIO()) as log,
              patch.object(trial, "seal", return_value=b"sealed"),
              patch.object(trial, "get_access_token", return_value="sensitive"),
              patch.object(trial, "create_response", return_value=record) as respond):
            trial.run(sample(), None, Path(tmp))
            self.assertEqual(len(list(Path(tmp).glob("*.der"))), 90)
            self.assertNotIn("sensitive", log.getvalue())
            self.assertNotIn("unreviewed", log.getvalue())
            calls = [call.args[1] for call in respond.call_args_list]
            self.assertEqual(len(calls), 90)
            self.assertEqual({(p["input"], p["model"]) for p in calls},
                             {(c["prompt"], m) for c in sample() for m in trial.MODELS})
            for p in calls:
                self.assertFalse(p["store"])
                self.assertEqual(p["tools"], [])
                self.assertEqual(p["max_output_tokens"], 2048)

    def test_refusals_empty_and_incomplete_answers_do_not_count(self):
        example = dict(status="completed", messages=["{}"], usage={"input_tokens": 100})
        for changes in [{"messages": []}, {"status": "incomplete"}, {"messages": ["bad"]}, {}]:
            self.assertFalse(trial.is_complete({**example, **changes}))

    def test_repeated_dispatch_or_rerun_rejected_before_reading_sample(self):
        env = {
            "GITHUB_WORKFLOW_REF": "BootGeekun/urban-ledger/.github/workflows/analyze-issues.yml@refs/heads/main",
            "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR_ID": "113949483",
            "GITHUB_RUN_NUMBER": "11", "GITHUB_RUN_ATTEMPT": "1",
        }
        for key, value in [("GITHUB_RUN_NUMBER", "12"), ("GITHUB_RUN_ATTEMPT", "2"),
                           ("GITHUB_ACTOR_ID", "1"), ("GITHUB_EVENT_NAME", "pull_request")]:
            with patch.dict(trial.os.environ, {**env, key: value}, clear=True), self.assertRaises(ValueError):
                trial.main()

    def test_no_replay_after_uncertain_request(self):
        with (TemporaryDirectory() as tmp, redirect_stdout(StringIO()),
              patch.object(trial, "seal", return_value=b"sealed"),
              patch.object(trial, "get_access_token", return_value="sensitive"),
              patch.object(trial, "create_response", side_effect=TimeoutError) as respond):
            with self.assertRaises(TimeoutError):
                trial.run(sample(), None, Path(tmp))
            respond.assert_called_once()
