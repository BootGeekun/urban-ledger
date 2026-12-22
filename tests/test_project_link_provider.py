"""Private voting needs no live service, real credential, or personal budget ledger."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import draft_regional_insight as draft
from insights import budget
from project_links.provider import Voter, request_id


ANSWER = {"match": True}


def payload(model=budget.SOL):
    return {
        "model": model, "instructions": "照合してください。", "input": '{"left":"A","right":"B"}',
        "service_tier": "default", "max_output_tokens": 512, "tools": [], "store": False,
        "prompt_cache_options": {"mode": "explicit"}, "reasoning": {"effort": "low"},
        "text": {"format": {
            "name": "vote", "type": "json_schema", "strict": True,
            "schema": {"type": "object", "properties": {"match": {"type": "boolean"}},
                       "required": ["match"], "additionalProperties": False},
        }},
    }


def reply(model=budget.SOL, text=json.dumps(ANSWER)):
    return {
        "status": "completed", "model": model, "service_tier": "default",
        "usage": {
            "input_tokens": 1200, "output_tokens": 350, "total_tokens": 1550,
            "input_tokens_details": {"cached_tokens": 100, "cache_write_tokens": 500,
                                     "cache_write_tokens_details": {"ttl_12h_tokens": 400}},
            "output_tokens_details": {"reasoning_tokens": 200},
        },
        "output": [{"type": "reasoning"}, {"type": "message", "role": "assistant",
                    "content": [{"type": "output_text", "text": text}]}],
    }


class VoteTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "private/drafts.sqlite3"
        self.db = self.enterContext(budget.connect(self.path, create=True))
        self.send = self.enterContext(patch.object(draft, "request_once", return_value=reply()))
        self.voter = Voter(self.db, key="mock-secret", limit=20)
        self.args = ("pair-1", "analyst", payload())

    def row(self, result):
        return self.db.execute("SELECT * FROM drafts WHERE fingerprint = ?", (result["requestId"],)).fetchone()

    def test_missing_key_or_ledger_or_limit_stays_offline(self):
        for voter in (Voter(None, key="mock", limit=1), Voter(self.db, limit=1), Voter(self.db, key="mock")):
            self.assertEqual({"status": "not_requested", "answer": None, "requestId": request_id(*self.args)},
                             voter.vote(*self.args))
            self.assertEqual(voter.sent, 0)
        self.send.assert_not_called()
        self.assertEqual(self.db.execute("SELECT count(*) FROM drafts").fetchone()[0], 0)

    def test_limit_still_allows_cached_answers_but_changes_require_a_new_vote(self):
        voter = Voter(self.db, key="mock", limit=1)
        saved = voter.vote(*self.args)
        self.assertEqual(saved, {"status": "saved", "answer": ANSWER, "requestId": request_id(*self.args)})
        reordered = dict(reversed(list(payload().items())))
        self.assertEqual(voter.vote("pair-1", "analyst", reordered), {**saved, "status": "cached"})
        with budget.connect(self.path) as readonly:
            self.assertEqual(Voter(readonly).vote(*self.args), {**saved, "status": "cached"})
        for args in (("pair-2", "analyst", payload()), ("pair-1", "skeptic", payload()),
                     ("pair-1", "analyst", dict(payload(), input="revised"))):
            result = voter.vote(*args)
            self.assertNotEqual(result["requestId"], saved["requestId"])
            self.assertEqual(result["status"], "not_requested")
        self.assertEqual(voter.sent, voter.limit)
        self.send.assert_called_once()

    def test_reserve_precedes_transport_and_a_second_connection_cannot_resend(self):
        def pending(body, key, reference):
            with budget.connect(self.path, create=True) as other:
                self.assertEqual(Voter(other, key="mock", limit=1).vote(*self.args)["status"], "pending")
                self.assertEqual(reference, budget.client_request_id(other, request_id(*self.args)))
            return reply()

        self.send.side_effect = pending
        self.assertEqual(self.voter.vote(*self.args)["status"], "saved")
        self.send.assert_called_once()

    def test_process_interruption_leaves_a_committed_pending_reservation(self):
        self.send.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.voter.vote(*self.args)
        with budget.connect(self.path, create=True) as reopened:
            result = Voter(reopened, key="mock", limit=1).vote(*self.args)
        self.assertEqual(result["status"], "pending")
        self.assertIsNone(self.row(result)["spent"])
        self.assertGreater(self.row(result)["reserved"], 0)
        self.assertEqual(self.voter.sent, 1)
        self.send.assert_called_once()

    def test_prices_include_cached_input_and_both_write_durations(self):
        for role, model, rate in (("analyst", budget.SOL, 1), ("skeptic", budget.SOL, 1),
                                  ("arbiter", budget.ASTRA, 4)):
            self.send.return_value = reply(model)
            body = payload(model)
            row = self.row(self.voter.vote("pair-1", role, body))
            self.assertEqual(row["status"], "saved")
            self.assertEqual(row["purpose"], "project-link-" + role)
            self.assertEqual(row["spent"], 6_960_000 * rate)
            estimate = len(json.dumps(body).encode()) + draft.INPUT_TOKEN_HEADROOM
            self.assertEqual(row["input_estimate"], estimate)
            self.assertEqual(row["reserved"], (estimate * 5_000 + 512 * 10_000) * rate)
            self.assertEqual(json.loads(row["usage"])["reasoningTokens"], 200)
            self.assertNotIn(body["instructions"], row["draft"])
        summary = budget.report(self.path)["months"][0]
        self.assertEqual(summary["estimatedSpentUsd"], "0.041760000")
        self.assertEqual(summary["requests"], 3)
        self.assertNotIn(b"mock-secret", self.path.read_bytes())

    def test_astra_shares_the_regional_draft_ceiling(self):
        budget.reserve(self.db, fingerprint="regional", now=datetime.now(timezone.utc), model=budget.SOL,
                       area_code="27127", purpose="buy", input_estimate=990_000, output_limit=0)
        blocked = self.voter.vote("pair-1", "arbiter", payload(budget.ASTRA))
        self.assertEqual(blocked["status"], "budget_blocked")
        self.assertIsNone(self.row(blocked))
        self.assertEqual(self.voter.sent, 0)
        self.assertEqual(self.voter.vote(*self.args)["status"], "saved")
        self.send.assert_called_once()

    def test_unsafe_options_or_wrong_model_rejected_before_reservation(self):
        for override in ({"model": budget.ASTRA}, {"store": True}, {"tools": [{"type": "web_search"}]},
                         {"service_tier": "fast"}, {"reasoning": {"effort": "high"}},
                         {"max_output_tokens": True}, {"max_output_tokens": 8193}, {"input": "大" * 12000},
                         {"text": {"format": {"strict": False}}}, {"previous_response_id": "retained"}):
            with self.subTest(changed=list(override)):
                result = self.voter.vote("pair-1", "analyst", payload() | override)
                self.assertEqual(result["status"], "invalid_request")
                self.assertIsNone(self.row(result))
        with self.assertRaises(ValueError):
            Voter(self.db, key="header\ninvalid", limit=1)
        self.send.assert_not_called()

    def test_timeout_bad_usage_or_mismatched_tier_holds_the_full_reservation(self):
        usage = reply()["usage"]
        cases = [
            TimeoutError("mock-secret"), reply() | {"model": budget.ASTRA}, reply() | {"service_tier": "fast"},
            reply() | {"usage": None}, reply() | {"usage": usage | {"output_tokens_details": []}},
            reply() | {"usage": usage | {"input_tokens": True}}, reply() | {"usage": usage | {"total_tokens": 2}},
            reply() | {"usage": usage | {"input_tokens_details": {"cache_write_tokens": 1201}}},
        ]
        self.send.side_effect = cases
        captured = StringIO()
        with redirect_stdout(captured), redirect_stderr(captured):
            for i in range(len(cases)):
                args = (str(i), "analyst", payload())
                voter = Voter(self.db, key="mock-secret", limit=20)
                result = voter.vote(*args)
                self.assertEqual(result["status"], "unknown")
                self.assertEqual(voter.vote(*args), result)
                self.assertEqual(voter.vote("fresh", "analyst", payload())["status"], "not_requested")
                self.assertIsNone(self.row(result)["spent"])
                self.assertGreater(self.row(result)["reserved"], 0)
                self.assertIsNone(self.row(result)["draft"])
        self.assertEqual(captured.getvalue(), "")
        self.assertEqual(self.send.call_count, len(cases))

    def test_incomplete_refused_ambiguous_or_invalid_output_charges_usage_once(self):
        message = reply()["output"][-1]
        cases = [
            reply() | {"status": "incomplete"}, reply() | {"output": [message, message]},
            reply() | {"output": [message, {"type": "function_call"}]},
            reply() | {"output": [message | {"content": [{"type": "refusal"}]}]},
            reply(text='{"a":1,"a":2}'), reply(text='{"a":NaN}'), reply(text='{"a":1e999}'),
            reply(text="[]"), reply(text="not JSON"),
        ]
        self.send.side_effect = cases
        for i in range(len(cases)):
            args = (str(i), "analyst", payload())
            voter = Voter(self.db, key="mock-secret", limit=20)
            result = voter.vote(*args)
            self.assertEqual(result["status"], "rejected")
            self.assertEqual(voter.vote(*args), result)
            self.assertEqual(voter.vote("fresh", "analyst", payload())["status"], "not_requested")
            self.assertIsNone(result["answer"])
            self.assertEqual(self.row(result)["spent"], 6_960_000)
            self.assertIsNone(self.row(result)["draft"])
        self.assertEqual(self.send.call_count, len(cases))

    def test_confirmed_auth_failure_releases_budget_and_only_explicit_retry_can_resend(self):
        self.send.side_effect = [draft.AuthenticationRejected("denied"), reply()]
        result = self.voter.vote(*self.args)
        self.assertEqual(result["status"], "auth_rejected")
        self.assertEqual(self.row(result)["spent"], 0)
        self.assertEqual(self.voter.vote("fresh", "analyst", payload())["status"], "not_requested")
        self.assertEqual(Voter(self.db, key="new", limit=1).vote(*self.args), result)
        retry = Voter(self.db, key="new", limit=1, retry_auth=True)
        self.assertEqual(retry.vote("fresh", "analyst", payload())["status"], "not_requested")
        self.assertEqual(retry.vote(*self.args)["status"], "saved")
        self.assertEqual(self.send.call_count, 2)
        self.assertNotEqual(self.send.call_args_list[0].args[2], self.send.call_args_list[1].args[2])

    def test_excessive_usage_blocks_all_new_reservations(self):
        self.send.return_value = reply() | {"usage": reply()["usage"] | {"output_tokens": 513, "total_tokens": 1713}}
        self.assertEqual(self.voter.vote(*self.args)["status"], "overrun")
        self.assertEqual(self.voter.vote("pair-2", "analyst", payload())["status"], "not_requested")
        other = Voter(self.db, key="mock-secret", limit=1)
        self.assertEqual(other.vote("pair-2", "analyst", payload())["status"], "budget_blocked")
        self.send.assert_called_once()

    def test_cache_cannot_be_rebound_to_another_request_or_trigger_a_new_charge(self):
        self.voter.vote(*self.args)
        with self.db:
            self.db.execute("UPDATE drafts SET draft = ?", (json.dumps({"requestId": "other", "answer": ANSWER}),))
        result = self.voter.vote(*self.args)
        self.assertEqual(result["status"], "invalid_cache")
        self.assertIsNone(result["answer"])
        self.send.assert_called_once()


if __name__ == "__main__":
    unittest.main()
