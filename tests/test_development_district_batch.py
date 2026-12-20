"""Offline exercise of the signed district Batch path, with real local accounting."""
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "scripts"), str(Path(__file__).parent)]

from development_drafts import bridge, costs, district, handoff, journal, monthly, outlook, provider
from test_development_district import ARTICLE, example
from test_development_drafts import NOW, STATEMENT, Stub


class Service(Stub):
    def find(self, trace, ident, *, recover=False):
        matches = [r for r in self.batches.values()
                   if provider.digest(r["metadata"]["ledger"]) == trace and
                   provider.digest([None if recover else r["id"], r["input_file_id"]]) == ident]
        return matches[0] if len(matches) == 1 else None

    def submit(self, name, trace):
        data = super().submit(name, trace)
        for r in self.responses[data["output_file_id"]]:
            r["response"]["body"]["output"][0]["content"][0]["text"] = provider.packed(ARTICLE)
        return data


class DistrictBatch(unittest.TestCase):
    def setUp(self):
        self.cases = {str(n): example(n) for n in range(1, 10)}
        self.enterContext(patch.object(outlook, "load", return_value=self.cases))
        self.state = journal.fresh()
        self.client = Service()
        self.orders = [district.row(self.state, c)["order"] for c in self.cases.values()]
        self.tick = NOW

    def book(self, n=1, *, read=False, statement=None):
        return bridge.book(self.state, "district-batch-read" if read else "district-batch",
                           None if read else self.orders[:n], None if read else (statement or STATEMENT),
                           "a" * 40, 1 if not read else 2, self.tick, "test-cert")

    def run_booked(self, ticket):
        return bridge.execute(ticket, bridge.validate(ticket), self.client, lambda: self.tick)

    def receive(self, receipt):
        trial = deepcopy(self.state)
        bridge.accept(trial, receipt, self.tick)
        self.state = trial

    def test_separate_runs_eight_reversed_rows_and_retired_sources(self):
        ticket = self.book(8)
        self.assertEqual(journal.held(self.state, NOW)[1], 8 * costs.reserve("district"))
        self.assertTrue(monthly.blocked(self.state))
        self.assertEqual(self.client.uploads, {})
        self.assertNotIn("instructions", provider.packed(ticket))
        with self.assertRaises(costs.DraftError):
            self.book()
        self.receive(self.run_booked(ticket))
        self.assertEqual(len(self.client.batches), 1)
        self.assertFalse(self.state.get("operator"))
        self.assertTrue(bridge.status(self.state, self.tick)["batch"][0]["readable"])
        with self.assertRaises(costs.DraftError):
            district.prepare(self.state, self.cases, STATEMENT, NOW, self.orders[8:])
        self.cases.clear()  # old charges must still be accounted for
        for finish in (False, True):
            self.tick += timedelta(minutes=3)
            if finish:
                self.client.finish()
            check = self.book(read=True)
            serialized = provider.packed(check)
            for token in ("file-input", "batch_0", "駅前", "instructions", "usage", "demand-"):
                self.assertNotIn(token, serialized)
            self.receive(self.run_booked(check))
            self.assertEqual(len(self.client.batches), 1)
            self.assertEqual(len(self.client.uploads), 1)
            self.assertEqual(monthly.blocked(self.state), not finish)
        totals = bridge.status(self.state, self.tick)
        self.assertTrue(totals["batch"][0]["reconciled"])
        self.assertEqual(totals["batch"][0]["elapsedSeconds"], 250)
        self.assertEqual(len(totals["batch"][0]["rows"]), 8)
        self.assertNotIn("file-input", provider.packed(totals))
        self.assertNotIn(ARTICLE["headline"], provider.packed(totals))
        self.assertGreater(journal.held(self.state, self.tick)[0], 0)
        self.assertEqual(journal.held(self.state, self.tick)[1], 0)
        for j in self.state["jobs"].values():
            part = j["parts"]["district"]
            self.assertEqual(part["state"], "complete")
            self.assertEqual(part["transport"], "batch")
            self.assertEqual(part["result"]["headline"], ARTICLE["headline"])
        with self.assertRaises(costs.DraftError):
            self.book(read=True)
        with self.assertRaises(costs.DraftError):
            district.prepare(self.state, {"1": example()}, STATEMENT, self.tick, self.orders[:1], channel="8h")

    def test_lost_ack_one_parent_and_get_only(self):
        ticket = self.book()
        def timeout(name, trace):
            Service.submit(self.client, name, trace)
            raise provider.RequestError()
        self.client.submit = timeout
        self.receive(self.run_booked(ticket))
        self.assertTrue(bridge.status(self.state, NOW)["unconfirmed"])
        bid = self.client.batches["batch_0"]
        self.client.batches["batch_1"] = dict(bid, id="batch_1")
        self.receive(self.run_booked(self.book(read=True)))
        self.assertEqual(journal.held(self.state, NOW)[1], costs.reserve("district"))
        del self.client.batches["batch_1"]
        self.client.finish()
        self.receive(self.run_booked(self.book(read=True)))
        self.assertEqual(journal.held(self.state, NOW)[1], 0)
        self.assertNotIn("order", district.row(self.state, example()))
        self.assertEqual(len(self.client.uploads), 1)

    def test_no_cost_on_proven_preflight_failure_only(self):
        ticket = self.book()
        with patch.object(self.client, "upload", side_effect=provider.RequestError(401)):
            r = self.run_booked(ticket)
        self.assertEqual(r["stopped"], "upload")
        self.assertFalse(self.client.batches)
        for change in ({"stopped": "mystery"}, {"attempted": 1}, {"attempted": False}):
            with self.assertRaises(costs.DraftError):
                self.receive(r | change)
        self.receive(r)
        self.assertFalse(monthly.blocked(self.state))
        self.assertEqual(self.state["lastPreflight"]["http"], 401)
        self.assertEqual(journal.held(self.state, NOW)[1], 0)
        self.assertEqual(self.orders[0], district.row(self.state, example())["order"])

    def test_never_reopen_on_ambiguous_acceptance(self):
        t = self.book()
        with patch.object(self.client, "submit", side_effect=provider.RequestError(503)):
            r = self.run_booked(t)
        self.assertEqual(r["attempted"], 1)
        with self.assertRaises(costs.DraftError):
            self.receive(dict(r, stopped="upload", attempted=0))
        self.receive(r)
        self.receive(self.run_booked(self.book(read=True)))
        self.assertTrue(monthly.blocked(self.state))
        self.assertEqual(journal.held(self.state, NOW)[1], costs.reserve("district"))
        with self.assertRaises(costs.DraftError):
            self.book()

    def test_reject_duplicate_changed_or_over_budget(self):
        for n, statement in ((0, STATEMENT), (9, STATEMENT),
                             (1, dict(STATEMENT, project_usd="19.99"))):
            with self.assertRaises(costs.DraftError):
                self.book(n, statement=statement)
            self.assertFalse(self.state["jobs"])
        self.orders[1] = self.orders[0]
        with self.assertRaises(costs.DraftError):
            self.book(2)
        t = self.book()
        self.cases["1"]["facts"]["route"] = "計画変更"
        with self.assertRaises(costs.DraftError):
            self.run_booked(t)
        self.assertFalse(self.client.uploads)

    def test_reject_wrong_or_duplicate_row(self):
        self.receive(self.run_booked(self.book(2)))
        self.client.finish()
        rows = self.client.responses["file-output0"]
        rows[0] = rows[1]
        with self.assertRaises(costs.DraftError):
            self.run_booked(self.book(read=True))
        self.assertEqual(journal.held(self.state, NOW)[1], 2 * costs.reserve("district"))

    def test_meter_success_even_if_expired_and_other_request_missing(self):
        self.receive(self.run_booked(self.book(2)))
        self.client.batches["batch_0"].update(status="expired")
        self.client.responses["file-output0"].pop()
        self.receive(self.run_booked(self.book(read=True)))
        summary = bridge.status(self.state, NOW)
        self.assertFalse(summary["batch"][0]["reconciled"])
        self.assertFalse(summary["batch"][0]["readable"])
        self.assertTrue(summary["unconfirmed"])
        self.assertGreater(journal.held(self.state, NOW)[0], 0)
        self.assertEqual(journal.held(self.state, NOW)[1], costs.reserve("district"))
        with self.assertRaises(costs.DraftError):
            self.book()


    def test_both_transports_and_another_case_blocked_while_pending(self):
        from development_drafts import desk
        self.receive(self.run_booked(self.book()))
        second = self.orders[1]
        with self.assertRaises(costs.DraftError):
            bridge.book(self.state, "district-8h", second, STATEMENT, "a"*40, 2, NOW, "test-cert")
        work = desk.Desk(self.state, lambda: None, self.client, [], now=lambda: NOW)
        with self.assertRaises(costs.DraftError):
            work.reserve(STATEMENT, "pilot")
        with self.assertRaises(costs.DraftError):
            work.send_ready(STATEMENT)
        self.assertEqual(len(self.client.uploads), 1)

    def test_cannot_claim_batch_output_from_another_file_or_identity(self):
        self.receive(self.run_booked(self.book()))
        self.client.finish()
        good = self.run_booked(self.book(read=True))
        for k, v in (("input_file_id", "file-different"), ("id", "batch_different"),
                     ("completion_window", "8h"), ("metadata", {"ledger": "a"*64})):
            altered = deepcopy(good)
            next(iter(altered["parents"].values()))["meta"][k] = v
            with self.assertRaises((costs.DraftError, KeyError)):
                self.receive(altered)
        self.receive(good)
        self.assertEqual(journal.held(self.state, NOW)[1], 0)

    def test_8h_receipt_with_unrecognized_stop_cannot_release_reservation(self):
        ticket = bridge.book(self.state, "district-8h", self.orders[0], STATEMENT, "a"*40, 1, NOW, "test-cert")
        receipt = {"order": provider.digest(ticket), "started": NOW.isoformat(),
                   "stopped": "unknown-reason", "attempted": 0, "rows": {}}
        with self.assertRaises(costs.DraftError):
            self.receive(receipt)
        self.assertEqual(journal.held(self.state, NOW)[1], costs.reserve("district"))

    def test_signed_request_and_receipt_fit_and_bind_the_original_source(self):
        import base64
        from hashlib import sha256
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            folder = Path(tmp) / "pilot"
            cert = handoff.recipient(folder)
            pin = sha256(base64.b64decode(cert)).hexdigest()
            self.book(8)
            self.state["handoff"]["recipient"] = cert
            for index in range(2):
                if index:
                    self.client.finish()
                    self.book(read=True)
                    self.state["handoff"]["recipient"] = cert
                ticket = self.state["handoff"]
                envelope = handoff.sign(folder, ticket)
                size = len(base64.b64encode(provider.packed(envelope).encode()))
                self.assertLess(size, 64000)
                verified = handoff.check_signature(envelope, pin)
                handoff.owner_order(verified, "a" * 40, index + 1, NOW)
                reply = self.run_booked(verified)
                self.receive(handoff.unseal(folder, handoff.seal(cert, reply)))
            self.assertEqual(journal.held(self.state, NOW)[1], 0)


    def test_missing_receipt_reports_pending_and_disallows_inference(self):
        self.book(2)
        info = bridge.status(self.state, NOW)
        self.assertTrue(info["unconfirmed"])
        self.assertEqual(info["pendingHandoff"], "district-batch")
        self.assertEqual(len(info["batch"][0]["rows"]), 2)
        self.assertFalse(info["batch"][0]["readable"])
        self.assertFalse(info["batch"][0]["reconciled"])
        self.assertNotIn("recipient", provider.packed(info))
        with self.assertRaises(costs.DraftError):
            self.book(read=True)

    def test_legacy_recovery_cannot_choose_an_arbitrary_parent(self):
        from development_drafts import desk
        def timeout(name, trace):
            Service.submit(self.client, name, trace)
            raise provider.RequestError()
        self.client.submit = timeout
        self.receive(self.run_booked(self.book()))
        self.client.batches["batch_1"] = dict(self.client.batches["batch_0"], id="batch_1")
        work = desk.Desk(self.state, lambda: None, self.client, [], now=lambda: NOW)
        with self.assertRaises(costs.DraftError):
            work.recover("batch_0")
        self.assertEqual(next(iter(self.state["groups"].values()))["state"], "sending")

    def test_spending_closes_before_a_slow_upload_can_dispatch(self):
        ticket = self.book()
        clock = iter([NOW, NOW, NOW + timedelta(minutes=16)])
        r = bridge.execute(ticket, bridge.validate(ticket), self.client, lambda: next(clock))
        self.assertEqual((r["stopped"], r["attempted"]), ("expired", 0))
        self.receive(r)
        self.assertFalse(self.client.batches)
        self.assertFalse(monthly.blocked(self.state))
