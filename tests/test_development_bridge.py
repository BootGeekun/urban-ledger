"""No real service, secrets, Actions, journal, or source downloads."""
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "scripts"), str(Path(__file__).parent)]

from development_drafts import bridge, costs, district, handoff, journal, monthly, outlook, provider, window
from test_development_district import example, response, ARTICLE
from test_development_drafts import NOW, STATEMENT, Stub
from test_development_window import RID, HANDLE

SHA = "a" * 40


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.cases = {"1": example()}
        self.enterContext(patch.object(outlook, "load", return_value=self.cases))
        self.state = journal.fresh()
        self.key = district.key(self.cases["1"])
        self.order = district.row(self.state, self.cases["1"])["order"]
        line = outlook.request(self.cases["1"])
        self.body = provider.parse_json(response(provider.packed(line), ARTICLE))["response"]["body"]
        self.body.update(service_tier="default")
        self.done = {"state": "complete", "response_id": RID, "body": self.body}

    def book(self, mode="district-8h"):
        return bridge.book(self.state, mode, self.order if mode == "district-8h" else None,
                           None if mode == "district-read" else STATEMENT, SHA, 18, NOW, "certificate")

    def execution(self, ticket, client=None, clock=lambda: NOW):
        with patch.object(window.locator, "probe"):
            return bridge.execute(ticket, bridge.validate(ticket), client or Mock(), clock, pause=Mock())

    def pending(self):
        ticket = self.book()
        with patch.object(window, "submit", return_value={"state": "pending", "response_id": RID,
                                                         "handle": HANDLE}), patch.object(
                window, "poll", return_value={"state": "pending", "response_id": RID}):
            receipt = self.execution(ticket)
        bridge.accept(self.state, receipt, NOW)
        self.assertTrue(monthly.blocked(self.state))
        self.assertEqual(journal.held(self.state, NOW)[1], costs.reserve("district"))

    def test_unreadable_handoff_stops_before_inference_and_allows_separate_batch_approval(self):
        ticket = self.book()
        client = Mock()
        client._send.side_effect = provider.RequestError(400)
        receipt = bridge.execute(ticket, bridge.validate(ticket), client, lambda: NOW)
        self.assertEqual(receipt.get("stopped"), "preflight")
        self.assertEqual(receipt.get("http"), 400)
        self.assertEqual(receipt["attempted"], 0)
        self.assertEqual([call.args[0] for call in client._send.call_args_list], ["/files"])
        bridge.accept(self.state, receipt, NOW)
        self.assertEqual(journal.held(self.state, NOW), (0, 0, False))
        self.assertFalse(monthly.blocked(self.state))
        self.assertEqual(bridge.status(self.state, NOW)["lastPreflight"]["http"], 400)
        self.assertNotIn(self.key, self.state["jobs"])
        self.assertEqual(district.row(self.state, self.cases["1"])["order"], self.order)
        district.prepare(self.state, self.cases, STATEMENT, NOW, [self.order])

    def test_preflight_must_finish_inside_order_window(self):
        ticket = self.book()
        clock = Mock(side_effect=[NOW, NOW, NOW + timedelta(minutes=30)])
        with patch.object(window.locator, "probe") as proof, patch.object(window, "submit") as submit:
            receipt = bridge.execute(ticket, bridge.validate(ticket), Mock(), clock)
        self.assertEqual(receipt["stopped"], "expired")
        self.assertEqual(receipt["attempted"], 0)
        proof.assert_called_once()
        submit.assert_not_called()
        bridge.accept(self.state, receipt, NOW + timedelta(minutes=30))
        self.assertEqual(district.row(self.state, self.cases["1"])["order"], self.order)
        self.assertEqual(bridge.status(self.state, NOW)["lastPreflight"]["reason"], "expired")

    def test_slow_preflight_stops_in_time_to_deliver_a_receipt(self):
        ticket = self.book()
        with patch.object(window.locator, "probe"), patch.object(window, "submit") as submit, patch.object(
                bridge, "monotonic", side_effect=[1, 80, 81]):
            receipt = bridge.execute(ticket, bridge.validate(ticket), Mock(), lambda: NOW)
        self.assertEqual(receipt["attempted"], 0)
        self.assertEqual(receipt["stopped"], "preflight-timeout")
        submit.assert_not_called()
        bridge.accept(self.state, receipt, NOW + timedelta(seconds=81))
        self.assertEqual(journal.held(self.state, NOW), (0, 0, False))

    def test_only_explicit_zero_attempts_can_cancel_a_preflight(self):
        ticket = self.book()
        client = Mock()
        client._send.side_effect = provider.RequestError(400)
        receipt = bridge.execute(ticket, bridge.validate(ticket), client, lambda: NOW)
        for change in ({"attempted": 1}, {"attempted": False}, {"rows": {self.key: self.done}}):
            with self.assertRaises(costs.DraftError):
                bridge.accept(deepcopy(self.state), receipt | change, NOW)
        self.assertTrue(monthly.blocked(self.state))
        self.assertGreater(journal.held(self.state, NOW)[1], 0)

    def test_failed_preflight_cannot_release_a_previously_sent_read(self):
        self.pending()
        ticket = self.book("district-read")
        with patch.object(window, "retrieve", return_value=self.done), patch.object(
                window.locator, "probe", side_effect=AssertionError):
            receipt = bridge.execute(ticket, bridge.validate(ticket), Mock(), lambda: NOW)
        with self.assertRaises(costs.DraftError):
            bridge.accept(self.state, receipt | {"stopped": "preflight", "attempted": 0, "rows": {}}, NOW)
        self.assertTrue(monthly.blocked(self.state))
        self.assertGreater(journal.held(self.state, NOW)[1], 0)

    def test_remote_duration_is_independent_of_polling_and_receipt_delays(self):
        self.pending()
        ticket = self.book("district-read")
        with patch.object(window, "retrieve", return_value=self.done | {"completionSeconds": 63}):
            receipt = self.execution(ticket)
        bridge.accept(self.state, receipt, NOW + timedelta(hours=1))
        stats = bridge.status(self.state, NOW + timedelta(hours=1))["district"][0]
        self.assertEqual(stats["completionSeconds"], 63)
        self.assertNotEqual(stats["ms"], 63000)

    def test_one_frozen_order_no_plaintext_no_repost_and_get_only(self):
        self.pending()
        with self.assertRaises(costs.DraftError):
            self.book()
        t = self.book("district-read")
        self.assertNotIn(RID, provider.packed(t))
        self.assertNotIn(ARTICLE["headline"], provider.packed(t))
        with patch.object(window, "submit") as create, patch.object(window, "retrieve", return_value=self.done):
            receipt = self.execution(t)
            create.assert_not_called()
        self.cases.clear()
        bridge.accept(self.state, receipt, NOW)
        self.assertEqual(journal.held(self.state, NOW), (4200000, 0, False))
        self.assertFalse(district.review(self.state, self.cases)["drafts"])
        self.assertNotIn(RID, provider.packed(bridge.status(self.state, NOW)))
        self.assertFalse(monthly.blocked(self.state))

    def test_unconfirmed_locator_retains_id_and_uses_only_a_get(self):
        t = self.book()
        result = {"state": "uncertain", "reason": "locator-save", "http": 403, "response_id": RID}
        with patch.object(window, "submit", return_value=result) as post, patch.object(
                window, "poll", return_value={"state": "pending", "response_id": RID}) as get:
            bridge.accept(self.state, self.execution(t), NOW)
            self.assertEqual(get.call_count, 3)
            post.assert_called_once()
        self.assertTrue(bridge.status(self.state, NOW)["unconfirmed"])
        with self.assertRaises(costs.DraftError):
            self.book("district-read")
        with patch.object(window, "poll", return_value=self.done) as read:
            bridge.local_read(self.state, Mock(), lambda: NOW)
            self.assertEqual(read.call_count, 1)
        self.assertFalse(monthly.blocked(self.state))

    def test_response_id_must_match_without_secrets_in_new_receipt(self):
        self.pending()
        t = self.book("district-read")
        with patch.object(window, "retrieve", return_value=self.done | {"response_id": "resp_other"}):
            with self.assertRaises(costs.DraftError):
                bridge.accept(self.state, self.execution(t), NOW)
        self.assertEqual(journal.held(self.state, NOW)[0], 0)

    def test_bad_usage_keeps_handle_for_another_read(self):
        self.pending()
        bad = self.done | {"body": self.body | {"usage": {}}}
        with patch.object(window, "retrieve", return_value=bad):
            bridge.accept(self.state, self.execution(self.book("district-read")), NOW)
        self.assertTrue(bridge.status(self.state, NOW)["unconfirmed"])
        with patch.object(window, "retrieve", return_value=self.done):
            bridge.accept(self.state, self.execution(self.book("district-read")), NOW)
        self.assertFalse(monthly.blocked(self.state))
        self.assertEqual(len(district.review(self.state, self.cases)["drafts"]), 1)

    def test_terminal_incomplete_can_cost_tokens_but_cannot_supply_a_draft(self):
        incomplete = self.done | {"state": "failed", "body": self.body | {"status": "incomplete"}}
        with patch.object(window, "submit", return_value=incomplete):
            bridge.accept(self.state, self.execution(self.book()), NOW)
        self.assertEqual(journal.held(self.state, NOW), (4200000, 0, False))
        self.assertFalse(district.review(self.state, self.cases)["drafts"])

    def test_expired_before_inference_is_not_an_unknown_charge(self):
        client = Mock()
        receipt = self.execution(self.book(), client, clock=lambda: NOW + timedelta(minutes=16))
        client._send.assert_not_called()
        bridge.accept(self.state, receipt, NOW + timedelta(minutes=16))
        self.assertEqual(journal.held(self.state, NOW), (0, 0, False))

    def test_no_mix_and_match_between_authorized_packets(self):
        ticket = self.book()
        for field, value in (("evidence", "a" * 64), ("mode", "revision-trial"), ("parents", [HANDLE])):
            with self.assertRaises(costs.DraftError):
                bridge.validate(ticket | {field: value})
        for change in ({"number": 17}, {"sha": "b" * 40}):
            with self.assertRaises(costs.DraftError):
                handoff.owner_order(ticket | change, SHA, 18, NOW)
        with self.assertRaises(costs.DraftError):
            bridge.accept(self.state, {"order": "invalid"}, NOW)
        self.cases["1"]["name"] = "別の町"
        with self.assertRaises(costs.DraftError):
            bridge.validate(ticket)

    def test_six_fixture_study_once_and_no_invalid_discount(self):
        ticket = self.book("revision-trial")
        client = Stub()
        r = self.execution(ticket, client)
        self.assertEqual(len(client.traces), 6)
        bridge.accept(self.state, r, NOW)
        self.assertEqual(len(bridge.status(self.state, NOW)["comparison"]), 6)
        self.assertEqual(journal.held(self.state, NOW), (600000, 0, False))
        with self.assertRaises(costs.DraftError):
            self.book("revision-trial")
        with self.assertRaises(costs.DraftError):
            costs.metered("district", self.body, batch=True, eight=True)
        with self.assertRaises(costs.DraftError):
            costs.metered("decide", self.body, batch=False, eight=True)

    def test_unknown_request_not_free_but_unattempted_tail_is_not_charged(self):
        client = Mock()
        client.decide.side_effect = provider.RequestError(503)
        r = self.execution(self.book("revision-trial"), client)
        bridge.accept(self.state, r, NOW)
        client.decide.assert_called_once()
        self.assertEqual(journal.held(self.state, NOW), (0, costs.reserve("decide"), False))
        self.assertTrue(bridge.status(self.state, NOW)["unconfirmed"])
        self.assertTrue(monthly.blocked(self.state))
        with self.assertRaises(costs.DraftError):
            self.book()

    def test_truncated_export_cannot_release_attempted_charges(self):
        r = self.execution(self.book("revision-trial"), Stub())
        r["rows"].pop(next(iter(r["rows"])))
        r["stopped"] = "expired"
        with self.assertRaises(costs.DraftError):
            bridge.accept(self.state, r, NOW)
        self.assertEqual(journal.held(self.state, NOW)[1], costs.reserve("decide") * 6)

    def test_same_job_retrieves_same_response_before_using_a_locator(self):
        ticket = self.book()
        pending = {"state": "pending", "response_id": RID, "handle": HANDLE}
        client = Mock()
        with patch.object(window, "submit", return_value=pending) as submit, patch.object(
                window, "poll", return_value=self.done) as get:
            bridge.accept(self.state, self.execution(ticket, client), NOW)
        submit.assert_called_once()
        get.assert_called_once_with(client, self.key, RID)
        self.assertEqual(journal.held(self.state, NOW), (4200000, 0, False))
        self.assertFalse(monthly.blocked(self.state))
        self.assertNotIn("handle", self.state["jobs"][self.key])

    def test_transient_get_failure_does_not_lose_original_ticket(self):
        ticket = self.book()
        pending = {"state": "pending", "response_id": RID, "handle": HANDLE}
        with patch.object(window, "submit", return_value=pending), patch.object(
                window, "poll", return_value={"state": "uncertain", "http": 500}):
            bridge.accept(self.state, self.execution(ticket), NOW)
        self.assertEqual(self.book("district-read")["parents"], [HANDLE])

    def test_content_requests_accept_the_original_media_type(self):
        client = provider.OpenAI("mock")
        client._opener = Mock()
        reply = client._opener.open.return_value.__enter__ = Mock()
        client._opener.open.return_value.__exit__ = Mock()
        reply.return_value.read.return_value = b'{}'
        self.assertEqual(client.content("file-test"), b'{}')
        req = client._opener.open.call_args.args[0]
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.get_header("Accept"), "*/*")

    def test_initial_short_poll_keeps_locator_until_usage_is_settled(self):
        for unpriced in (self.done | {"body": self.body | {"usage": {}}},
                         {"state": "failed", "reason": "failed", "response_id": RID}):
            with self.subTest(state=unpriced["state"]):
                self.state = journal.fresh()
                pending = {"state": "pending", "response_id": RID, "handle": HANDLE}
                with patch.object(window, "submit", return_value=pending), patch.object(
                        window, "poll", return_value=unpriced):
                    bridge.accept(self.state, self.execution(self.book()), NOW)
                self.assertEqual(journal.held(self.state, NOW)[1], costs.reserve("district"))
                ticket = self.book("district-read")
                self.assertEqual(ticket["parents"], [HANDLE])
                with patch.object(window, "retrieve", return_value=self.done):
                    bridge.accept(self.state, self.execution(ticket), NOW)
                self.assertEqual(journal.held(self.state, NOW), (4200000, 0, False))
                self.assertNotIn("handle", self.state["jobs"][self.key])

    def test_private_reference_only_allows_the_previously_accepted_get(self):
        self.pending()
        t = self.book("district-read")
        client = Mock()
        client._send.return_value = self.body | {
            "id": RID, "object": "response", "background": True, "store": False,
            "metadata": {"ledger": self.key}}
        self.assertNotIn(RID, provider.packed(t))
        private = bridge.execute(t, bridge.validate(t), client, lambda: NOW, reference=RID)
        client._send.assert_called_once_with("/responses/" + RID)
        bridge.accept(self.state, private, NOW)
        self.assertEqual(journal.held(self.state, NOW), (4200000, 0, False))
        self.assertNotIn(RID, provider.packed(bridge.status(self.state, NOW)))

    def test_private_reference_cannot_pay_or_read_another_response(self):
        client = Mock()
        paid = self.book()
        with self.assertRaises(costs.DraftError):
            bridge.execute(paid, bridge.validate(paid), client, lambda: NOW, reference=RID)
        self.state = journal.fresh()
        self.pending()
        t = self.book("district-read")
        for ref in ("resp_other", "secret", "resp_path/other"):
            with self.assertRaises(costs.DraftError):
                bridge.execute(t, bridge.validate(t), client, lambda: NOW, reference=ref)
        client._send.assert_not_called()

    def test_direct_get_failure_still_does_not_burn_the_reservation(self):
        self.pending()
        t = self.book("district-read")
        client = Mock()
        client._send.side_effect = provider.RequestError(404)
        private = bridge.execute(t, bridge.validate(t), client, lambda: NOW, reference=RID)
        bridge.accept(self.state, private, NOW)
        self.assertEqual(journal.held(self.state, NOW)[1], costs.reserve("district"))
        self.assertEqual(self.book("district-read")["parents"], [HANDLE])

    def test_held_out_comparisons_cannot_be_swapped_for_training_examples(self):
        ticket = self.book("revision-transfer")
        self.assertEqual(len(ticket["requests"]), 6)
        with self.assertRaises(costs.DraftError):
            bridge.validate(ticket | {"mode": "revision-trial"})
        bridge.accept(self.state, self.execution(ticket, Stub()), NOW)
        comparisons = bridge.status(self.state, NOW)["comparison"]
        self.assertEqual({x["study"] for x in comparisons}, {"revision-transfer"})
        self.assertEqual({x["protocol"] for x in comparisons}, {"delta-v2"})
        first = self.book("revision-trial")
        self.assertTrue({t[0] for t in first["requests"]}.isdisjoint(t[0] for t in ticket["requests"]))
        bridge.accept(self.state, self.execution(first, Stub()), NOW)
        with self.assertRaises(costs.DraftError):
            self.book("revision-transfer")
