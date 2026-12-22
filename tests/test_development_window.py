"""Offline, single-submission tests for the eight-hour district request."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from development_drafts import costs, locator, outlook, provider, window

TRACE = provider.digest("one reserved district request")
RID, FID = "resp_private", "file-private"
HANDLE = {"file": provider.digest(FID), "response": provider.digest(RID)}
GET = "/responses/" + RID
LINE = outlook.request({"id": "1", "name": "駅前広場", "area": "甲区", "evidence_id": "b" * 64,
                        "facts": {"scope": "甲区の駅前", "activity": "乗降客数"}, "lines": {}})
QUEUED = {"object": "response", "id": RID, "model": costs.SOL, "background": True, "store": False,
          "status": "queued", "metadata": {"ledger": TRACE}}
COMPLETE = QUEUED | {"status": "completed", "service_tier": "default", "instructions": "Private instructions",
                     "usage": {"input_tokens": 100, "output_tokens": 80,
                               "input_tokens_details": {"cached_tokens": 0}},
                     "output": [{"type": "reasoning", "text": "Private reasoning"},
                                {"type": "message", "role": "assistant", "content": [
                                    {"type": "output_text", "text": "Private article"}]}]}


class WindowTest(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.line = deepcopy(LINE)

    def submit(self, *responses):
        self.client._send.side_effect = responses
        return window.submit(self.client, self.line, TRACE)

    def test_measure_completion_only_from_two_consistent_provider_times(self):
        self.assertEqual(self.submit(COMPLETE | {"created_at": 1000, "completed_at": 1004})["completionSeconds"], 4)
        result = self.submit(COMPLETE | {"created_at": 1000.75, "completed_at": 1004.25})
        self.assertEqual(result["completionSeconds"], 3.5)
        for created, completed in ((True, 200), (3, 2), (None, 10), (1234, "1250"), (0, 6)):
            row = self.submit(COMPLETE | {"created_at": created, "completed_at": completed})
            self.assertNotIn("completionSeconds", row)
            self.assertEqual(row["state"], "complete")
        self.assertNotIn("completionSeconds", self.submit(COMPLETE))

    def test_one_post_keeps_private_input_and_returns_only_clean_final_response(self):
        result = self.submit(COMPLETE)
        self.client._send.assert_called_once_with("/responses", request_id=TRACE, body={
            **LINE["body"], "service_tier": "default", "stream": False,
            "background": True, "background_options": {"completion_window": "8h"},
            "metadata": {"ledger": TRACE}})
        self.assertEqual(self.line, LINE)
        self.assertEqual(result, {"state": "complete", "response_id": RID, "body": {
            "model": costs.SOL, "status": "completed", "service_tier": "default",
            "usage": COMPLETE["usage"], "output": COMPLETE["output"][1:]}})

    def test_queued_response_finishing_on_first_get_needs_no_file(self):
        result = self.submit(QUEUED, COMPLETE)
        self.assertEqual(result["state"], "complete")
        self.assertNotIn("handle", result)
        self.assertEqual(self.client._send.call_args_list[1:], [call(GET)])

    def test_round_trip_via_real_locator_only_transmits_two_digests_between_jobs(self):
        self.enterContext(patch.object(locator, "time", return_value=1800000000))
        content = provider.packed({"trace": TRACE, "response_id": RID}).encode()
        file = {"id": FID, "object": "file", "filename": f"ledger-response-{TRACE}.json",
                "purpose": "user_data", "bytes": len(content), "created_at": 1800000000,
                "expires_at": 1800086400}
        result = self.submit(QUEUED, QUEUED | {"status": "in_progress"}, file)
        self.assertEqual(result, {"state": "pending", "handle": HANDLE, "response_id": RID})
        self.assertEqual([c.args[0] for c in self.client._send.call_args_list], ["/responses", GET, "/files"])
        listing = {"object": "list", "data": [file], "has_more": False}
        for reply, state in ((QUEUED, "pending"), (COMPLETE, "complete")):
            self.client.reset_mock()
            self.client._send.side_effect = [listing, content, reply]
            result = window.retrieve(self.client, result["handle"], TRACE)
            self.assertEqual(result["state"], state)
            self.assertEqual(self.client._send.call_args_list, [
                call("/files?purpose=user_data&limit=100&order=desc"),
                call(f"/files/{FID}/content", raw=True), call(GET)])
        self.assertEqual(result["body"]["usage"], COMPLETE["usage"])
        self.assertNotIn("handle", result)

    def test_untrusted_line_settings_and_handles_stop_before_network(self):
        for edit in ({"model": costs.ASTRA}, {"tools": [{"type": "web_search"}]}, {"store": True},
                     {"service_tier": "priority"}, {"metadata": {}}, {"max_output_tokens": 3000},
                     {"input": "大" * 10000}, {"background_options": {"completion_window": "2h"}}):
            with self.assertRaises(costs.DraftError):
                window.submit(self.client, LINE | {"body": LINE["body"] | edit}, TRACE)
        for edit in ({"method": "GET"}, {"url": "/v1/batches"}, {"custom_id": "prepare-other"}):
            with self.assertRaises(costs.DraftError):
                window.submit(self.client, LINE | edit, TRACE)
        for invalid in (None, {}, HANDLE | {"file": FID}, HANDLE | {"response": RID}, HANDLE | {"extra": TRACE}):
            with self.assertRaises(costs.DraftError):
                window.retrieve(self.client, invalid, TRACE)
        with self.assertRaises(costs.DraftError):
            window.submit(self.client, LINE, "bad")
        with self.assertRaises(costs.DraftError):
            window.retrieve(self.client, HANDLE, "bad")
        self.client._send.assert_not_called()

    def test_missing_or_contradictory_binding_cannot_complete_or_trigger_another_request(self):
        for edit in ({"metadata": {}}, {"metadata": {"ledger": "a" * 64}}, {"model": costs.LUNA},
                     {"store": True}, {"background": False}, {"background_options": {"completion_window": "2h"}},
                     {"service_tier": "batch"}, {"service_tier": None}, {"usage": None},
                     {"object": "file"}, {"status": "unknown"}, {"error": {"message": "private"}}):
            result = self.submit(COMPLETE | edit)
            self.assertEqual(result["state"], "uncertain")
            self.assertEqual(result["response_id"], RID)
            self.assertNotIn("body", result)
            self.client._send.assert_called_once()
            self.client.reset_mock()
        for bad_id in ("resp_../wrong", "file-private", None):
            self.assertEqual(self.submit(QUEUED | {"id": bad_id}), {"state": "uncertain", "reason": "submit"})
            self.client._send.assert_called_once()
            self.client.reset_mock()

    def test_cancelled_incomplete_and_failed_are_not_free_or_usable_output(self):
        for status in ("failed", "incomplete", "cancelled"):
            terminal = COMPLETE | {"status": status, "error": {"message": "Provider detail"}}
            for inputs in ((terminal,), (QUEUED, terminal)):
                result = self.submit(*inputs)
                self.assertEqual((result["state"], result["reason"], result["response_id"]), ("failed", status, RID))
                self.assertEqual(result["body"]["usage"], terminal["usage"])
                self.assertNotIn("output", result["body"])
                self.assertEqual(self.client._send.call_count, len(inputs))
                self.client.reset_mock()

    def test_lost_post_or_failed_file_write_preserves_known_information_without_retry_or_logs(self):
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            lost = self.submit(RuntimeError("Private instructions"))
            self.assertEqual(lost, {"state": "uncertain", "reason": "submit"})
            self.client._send.assert_called_once()
            self.client.reset_mock()
            closed = self.submit(QUEUED, QUEUED, provider.RequestError(403))
            self.assertEqual(closed, {"state": "uncertain", "response_id": RID,
                                      "reason": "locator-save", "http": 403})
            self.assertEqual([c.args[0] for c in self.client._send.call_args_list], ["/responses", GET, "/files"])
        self.assertEqual(out.getvalue(), "")

    def test_first_get_failure_preserves_the_accepted_id_and_never_adopts_another_id(self):
        for failure in (COMPLETE | {"id": "resp_other"}, provider.RequestError(503)):
            with patch.object(locator, "save", return_value=HANDLE["file"]) as save:
                result = self.submit(QUEUED, failure)
                save.assert_called_once_with(self.client, TRACE, RID)
            self.assertEqual(result["state"], "uncertain")
            self.assertEqual(result["response_id"], RID)
            self.assertEqual(result["handle"], HANDLE)
            self.assertNotIn("body", result)
            self.assertEqual(self.client._send.call_args_list[1:], [call(GET)])
            self.client.reset_mock()

    def test_failed_read_keeps_the_handle_and_cannot_create_a_file_or_inference(self):
        for failed in (provider.RequestError(404), "resp_another"):
            with patch.object(locator, "retrieve", side_effect=[failed]):
                result = window.retrieve(self.client, HANDLE, TRACE)
            self.assertEqual(result["state"], "uncertain")
            self.assertEqual(result["handle"], HANDLE)
            self.assertNotIn("response_id", result)
            self.client._send.assert_not_called()
        with patch.object(locator, "retrieve", return_value=RID):
            self.client._send.side_effect = provider.RequestError(401)
            self.assertEqual(window.retrieve(self.client, HANDLE, TRACE),
                             {"state": "uncertain", "reason": "retrieve", "http": 401,
                              "response_id": RID, "handle": HANDLE})
            self.client._send.assert_called_once_with(GET)

    def test_locator_stage_is_fixed_and_content_400_never_retries_or_falls_back(self):
        self.enterContext(patch.object(locator, "time", return_value=1800000000))
        file = {"id": FID, "object": "file", "filename": f"ledger-response-{TRACE}.json",
                "purpose": "user_data", "bytes": 100, "created_at": 1800000000, "expires_at": 1800086400}
        listing = {"object": "list", "data": [file], "has_more": False}
        first = call("/files?purpose=user_data&limit=100&order=desc")
        second = call("/files?purpose=user_data&limit=100")
        read = call(f"/files/{FID}/content", raw=True)
        for replies, reason, calls in (
            ([provider.RequestError(400)] * 2, "locator-list", [first, second]),
            ([listing, provider.RequestError(400)], "locator-content", [first, read]),
            ([provider.RequestError(400), listing, provider.RequestError(400)], "locator-content",
             [first, second, read]),
        ):
            self.client._send.side_effect = replies
            result = window.retrieve(self.client, HANDLE, TRACE)
            self.assertEqual(result, {"state": "uncertain", "reason": reason, "http": 400, "handle": HANDLE})
            self.assertEqual(self.client._send.call_args_list, calls)
            self.client.reset_mock()
