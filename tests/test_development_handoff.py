"""No live network or API credential. Same workflow shape as an owner-run test."""
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).parent))

from development_drafts import costs, desk, handoff, journal, pilot, provider, report
from test_development_drafts import NOW, STATEMENT, Stub, fixture


class BatchServer(Stub):
    def find(self, trace, identities, *, recover=False):
        for data in self.batches.values():
            if provider.digest(data["metadata"]["ledger"]) == trace:
                return data
        if recover:
            return None
        raise AssertionError("missing batch")


class PilotTest(unittest.TestCase):
    def setUp(self):
        self.cases = [fixture(i) for i in (1, 2, 3)]
        self.state = journal.fresh()
        self.api = BatchServer()
        self.work = desk.Desk(self.state, lambda: None, None, self.cases, now=lambda: NOW)
        self.work.reserve(STATEMENT, "pilot")
        self.sha = "a" * 40
        self.number = 7

    def order(self, mode, address="test-certificate"):
        self.number += 1
        ticket = handoff.authorize(self.state, self.cases, mode, STATEMENT, self.sha, self.number,
                                   NOW, address)
        handoff.owner_order(ticket, self.sha, self.number, NOW)
        return ticket

    def advance(self, mode):
        ticket = self.order(mode)
        for forbidden in ("file-", "batch_", "広場", "0.25", "headline", "if_true"):
            self.assertNotIn(forbidden, provider.packed(ticket))
        receipt = handoff.run_remote(ticket, self.cases, self.api, lambda: NOW)
        handoff.accept(self.state, self.cases, receipt, NOW)

    def test_dependent_batches_reconstruct_private_inputs_from_the_service(self):
        self.advance("screen")
        self.advance("submit")
        self.advance("read")
        self.assertEqual(len(self.api.batches), 2)
        for _ in range(2):
            self.api.finish()
            self.advance("read")
            self.advance("submit")
        self.api.finish()
        self.advance("read")
        self.assertEqual(len(self.api.traces), 3)
        self.assertEqual([len(r) for r in self.api.uploads.values()], [2, 1, 2, 3])
        result = report.summary(self.state, self.cases, NOW)
        self.assertEqual(result["estimatedUsd"], "0.038800000")
        self.assertEqual(result["heldUsd"], "0.000000000")
        self.assertEqual(sum(t["status"] == "private-review" for t in result["tasks"]), 2)
        for mode in ("screen", "submit", "read"):
            with self.assertRaises(costs.DraftError):
                self.order(mode)

    def test_protected_receipt_and_wrong_recipient(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        first = root / "first"
        second = root / "second"
        ticket = self.order("screen", handoff.recipient(first))
        handoff.recipient(second)
        reply = handoff.run_remote(ticket, self.cases, self.api, lambda: NOW)
        blob = handoff.seal(ticket["recipient"], reply)
        self.assertNotIn(b"probability", blob)
        self.assertEqual(handoff.unseal(first, blob), reply)
        for path, data in ((second, blob), (first, blob[:-1] + bytes([blob[-1] ^ 1]))):
            with self.assertRaises(costs.DraftError):
                handoff.unseal(path, data)
        handoff.accept(self.state, self.cases, reply, NOW)
        with self.assertRaises(costs.DraftError):
            handoff.accept(self.state, self.cases, reply, NOW)

    def test_lost_receipt_blocks_other_writers_and_wrong_run_or_expiry_blocks_network(self):
        ticket = self.order("screen")
        for wrong in (ticket | {"sha": "b" * 40}, ticket | {"number": 100},
                      ticket | {"expires": (NOW - timedelta(minutes=1)).isoformat()}):
            with self.assertRaises(costs.DraftError):
                handoff.owner_order(wrong, self.sha, self.number, NOW)
        with self.assertRaises(costs.DraftError):
            self.order("submit")
        with self.assertRaises(costs.DraftError):
            self.work.send_ready(STATEMENT)
        self.assertTrue(self.state.get("handoff"))
        self.assertFalse(self.api.traces)
        self.assertFalse(self.api.batches)

    def test_evidence_and_body_changes_do_not_authorize_another_post(self):
        ticket = self.order("submit")
        for bad in (ticket | {"evidence": "a" * 64}, ticket | {"mode": "read"}):
            with self.assertRaises(costs.DraftError):
                handoff.run_remote(bad, self.cases, self.api, lambda: NOW)
        altered = deepcopy(ticket)
        altered["requests"][0][-1] = "1" * 64
        with self.assertRaises(costs.DraftError):
            handoff.run_remote(altered, self.cases, self.api, lambda: NOW)
        self.assertFalse(self.api.uploads)
        self.assertFalse(self.api.batches)

    def test_wrong_execution_cannot_deliver_cost_or_readings(self):
        ticket = self.order("screen")
        run = {"run_number": self.number, "run_attempt": 1, "event": "workflow_dispatch",
               "head_branch": "main", "head_sha": self.sha, "path": ".github/workflows/development-drafts.yml",
               "actor": {"login": "BootGeekun"}, "triggering_actor": {"login": "BootGeekun"},
               "head_repository": {"full_name": "BootGeekun/urban-ledger"}}
        for field, value in (("run_attempt", 2), ("head_sha", "b" * 40), ("head_branch", "untrusted"),
                             ("triggering_actor", {"login": "other"}), ("event", "pull_request")):
            with (patch.object(pilot, "github", return_value={"workflow_runs": [run | {field: value}]}),
                  self.assertRaises(costs.DraftError)):
                pilot.get_run(ticket)


    def test_order_signature_requires_the_current_budget_host(self):
        root = Path(self.enterContext(TemporaryDirectory())) / "pilot"
        ticket = self.order("screen", handoff.recipient(root))
        pin = handoff.sha256(handoff.base64.b64decode(ticket["recipient"])).hexdigest()
        signed = handoff.sign(root, ticket)
        self.assertEqual(ticket, handoff.check_signature(signed, pin))
        with self.assertRaises(costs.DraftError):
            handoff.check_signature(signed, "a" * 64)
        ticket["number"] += 1
        with self.assertRaises(costs.DraftError):
            handoff.check_signature(signed, pin)

    def test_one_expensive_decision_stops_remaining_work(self):
        original = self.api.decide

        def excessive(payload, trace):
            record = original(payload, trace)
            record["usage"]["input_tokens"] = 20000
            return record

        self.api.decide = excessive
        self.advance("screen")
        self.assertEqual(len(self.api.traces), 1)
        self.assertTrue(self.state["suspended"])
        self.assertEqual(self.state["orders"][-1]["stopped"], "overrun")
        with self.assertRaises(costs.DraftError):
            self.order("submit")

    def test_partial_submit_preserves_prior_batch_and_stops_after_unknown(self):
        original = self.api.submit

        def receive_first(file_id, trace):
            if self.api.batches:
                raise provider.RequestError()
            return original(file_id, trace)

        self.api.submit = receive_first
        self.advance("submit")
        self.assertEqual({g["state"] for g in self.state["groups"].values()}, {"sent", "sending"})
        self.assertEqual(self.state["orders"][-1]["stopped"], "submit")
        self.api.finish()
        self.advance("read")
        self.assertEqual({g["state"] for g in self.state["groups"].values()}, {"closed", "sending"})
        with self.assertRaises(costs.DraftError):
            self.order("screen")

    def test_removed_case_blocks_sending_but_not_reconciliation(self):
        self.advance("submit")
        self.api.finish()
        self.cases.clear()
        self.advance("read")
        self.assertTrue(all(g["state"] == "closed" for g in self.state["groups"].values()))
        self.assertEqual(journal.held(self.state, NOW)[0], costs.amount("0.021"))
        self.assertNotIn("店先", provider.packed(report.summary(self.state, self.cases, NOW, private=True)))

    def test_poll_hides_all_service_identifiers(self):
        self.advance("submit")
        encoded = provider.packed(self.order("read"))
        for group in self.state["groups"].values():
            for sensitive in (group["trace"], group["input"], group["id"], *group["members"]):
                self.assertNotIn(sensitive, encoded)


    def test_separate_standard_trial_cannot_reuse_same_charge_or_batch_discount(self):
        from test_development_drafts import answer

        calls = []

        def direct(data, trace):
            step = costs.DEEP[len(calls)]
            calls.append(trace)
            return answer({"body": data, "custom_id": step + "-example"})["response"]["body"]

        with patch.object(self.api, "respond", create=True, side_effect=direct):
            self.advance("standard")
        self.assertEqual(len(set(calls)), 5)
        self.assertEqual(journal.held(self.state, NOW)[0], costs.amount("0.056"))
        order = self.order("submit")
        self.assertEqual(len(order["requests"]), 1)
        self.assertEqual(order["requests"][0][1], "prepare")

    def test_withdrawal_between_dispatch_and_receipt_does_not_discard_batch_ids(self):
        ticket = self.order("submit")
        receipt = handoff.run_remote(ticket, self.cases, self.api, lambda: NOW)
        self.cases.clear()
        handoff.accept(self.state, self.cases, receipt, NOW)
        self.assertEqual(len(self.state["groups"]), 2)
        self.api.finish()
        self.advance("read")
        self.assertEqual(journal.held(self.state, NOW)[0], costs.amount("0.021"))
        self.assertNotIn("店先", provider.packed(report.summary(self.state, self.cases, NOW, private=True)))

    def test_all_posted_standard_parts_stay_chargeable_after_withdrawal(self):
        from test_development_drafts import answer
        first = answer({"body": {"model": costs.SOL}, "custom_id": "prepare-stub"})["response"]["body"]
        second = answer({"body": {"model": costs.ASTRA}, "custom_id": "challenge-stub"})["response"]["body"]
        ticket = self.order("standard")
        for other in (second, provider.RequestError()):
            state = deepcopy(self.state)
            with patch.object(self.api, "respond", create=True, side_effect=[first, other, provider.RequestError()]):
                receipt = handoff.run_remote(ticket, self.cases, self.api, lambda: NOW)
            handoff.accept(state, [], receipt, NOW)
            parts = state["jobs"][ticket["requests"][0][0]]["parts"]
            self.assertEqual(parts["prepare"]["state"], "invalid")
            charged = other is second
            self.assertEqual(parts["challenge"]["state"], "invalid" if charged else "unknown")
            self.assertEqual("debit" in parts["challenge"], charged)
            self.assertEqual(journal.held(state, NOW)[0], costs.amount("0.035" if charged else "0.007"))
            if charged:
                self.assertEqual(parts["write"]["state"], "unknown")
                self.assertNotIn("debit", parts["write"])
            self.assertEqual(parts["verify"]["state"], "unused")

    def test_batch_accepted_before_disconnect_can_be_found_without_resending(self):
        original = self.api.submit
        def lose_second(file_id, trace):
            reply = original(file_id, trace)
            if len(self.api.batches) == 2:
                raise provider.RequestError()
            return reply

        self.api.submit = lose_second
        self.advance("submit")
        self.api.finish()
        self.advance("read")
        self.assertEqual([g["state"] for g in self.state["groups"].values()], ["closed", "closed"])
        self.assertEqual(len(self.api.batches), 2)
        self.assertEqual(journal.held(self.state, NOW)[0], costs.amount("0.021"))

    def test_cannot_buy_screen_without_time_to_dispatch_first_wave(self):
        at = journal.month_end(NOW) - timedelta(hours=84, minutes=5)
        statement = STATEMENT | {"as_of": at.isoformat()}
        state = journal.fresh()
        work = desk.Desk(state, lambda: None, None, self.cases, now=lambda: at)
        self.assertTrue(work.reserve(statement, "pilot"))
        self.assertFalse(state.get("pilot"))
        self.assertFalse(state["jobs"])

    def test_new_month_may_resume_fully_unsent_articles_but_never_rebuy_decisions(self):
        self.advance("screen")
        later = journal.month_end(NOW) + timedelta(minutes=1)
        self.work.now = lambda: later
        self.work.expire()
        statement = STATEMENT | {"as_of": later.isoformat()}
        self.assertEqual(journal.held(self.state, later)[1], 0)
        ticket = handoff.authorize(self.state, self.cases, "submit", statement, self.sha,
                                   self.number + 1, later, "cert")
        self.assertEqual([r[1] for r in ticket["requests"]], ["prepare", "challenge", "prepare"])
        self.assertEqual(journal.held(self.state, later)[1], costs.ceiling("normal") + costs.ceiling("deep"))
        self.assertEqual(len(self.api.traces), 3)


    def test_recovery_requires_a_unique_trace_and_input_match_and_complete_search(self):
        client = provider.OpenAI("stub")
        trace = "a" * 64
        good = {"metadata": {"ledger": trace}, "id": "batch_one", "input_file_id": "file-a"}
        other = good | {"id": "batch_two"}
        for rows, more, ok in (([good], False, True), ([good, other], False, False),
                               ([good], True, False), ([good | {"input_file_id": "file-b"}], False, False)):
            page = {"data": rows, "last_id": rows[-1]["id"], "has_more": more}
            with patch.object(client, "_send", return_value=page), patch.object(client, "retrieve", return_value=good) as get:
                result = client.find(provider.digest(trace), provider.digest([None, "file-a"]), recover=True)
                self.assertEqual(result, good if ok else None)
                self.assertEqual(get.call_count, int(ok))

    def test_invalid_read_receipt_only_releases_the_read_and_can_be_rechecked(self):
        self.advance("submit")
        self.api.finish()
        ticket = self.order("read")
        receipt = handoff.run_remote(ticket, self.cases, self.api, lambda: NOW)
        list(receipt["parents"].values())[-1]["data"].clear()
        unchanged = deepcopy(self.state)
        del unchanged["handoff"]
        with (patch.object(pilot, "get_run", return_value={"id": 1, "status": "completed", "conclusion": "success"}),
              patch.object(pilot, "download", return_value=b""), patch.object(handoff, "unseal", return_value=receipt),
              self.assertRaises(costs.DraftError)):
            pilot.receive(Path("not-used"), self.state, lambda: None, self.cases)
        self.assertEqual(self.state, unchanged)
        self.advance("read")
        self.assertEqual(len(self.api.batches), 2)
        self.assertEqual(journal.held(self.state, NOW)[0], costs.amount("0.021"))
