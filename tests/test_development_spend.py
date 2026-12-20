"""Usage reports never authorize or re-price an order."""
import json
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from development_drafts import costs, journal, spend
from test_development_budget import NOW, JANUARY


def booked(channel, day=NOW, nano=1_200_000):
    return {"state": "complete", "transport": channel, "debit": nano, "billed": day.isoformat(),
            "usage": {"input": 105, "read": 30, "write30m": 10, "write12h": 0, "output": 40,
                      "estimated": nano, "reasoning": 15}, "result": "PRIVATE-ARTICLE"}


class SpendReport(unittest.TestCase):
    def setUp(self):
        self.state = journal.fresh()
        self.state["jobs"] = {
            "SECRET-KEY": {"track": "normal", "start": NOW.isoformat(), "parts": {
                "prepare": booked("batch"), "write": booked("batch"),
                "verify": {"state": "ready", "reserve": 8000000}}},
            "PRIVATE-ORDER": {"track": "revision", "start": NOW.isoformat(), "parts": {
                "decide": booked("decisions", nano=132500)}},
            "OTHER-ID": {"track": "district", "start": NOW.isoformat(), "channel": "8h",
                         "responseId": "PRIVATE-ID", "parts": {
                "district": {"state": "unknown", "reserve": 102400000}}}}

    def test_local_subtotals_missing_provider_and_no_identifiers(self):
        saved = deepcopy(self.state)
        result = spend.summary(self.state, NOW)
        self.assertIsNone(result["project"])
        self.assertEqual(result["estimatedUsd"], "0.002532500")
        self.assertEqual(result["heldUsd"], "0.110400000")
        self.assertEqual(result["unsettledUsd"], "0.102400000")
        self.assertEqual(result["unsentUsd"], "0.008000000")
        self.assertEqual(result["countedUsageRows"], 3)
        self.assertEqual(result["byTransport"]["batch"]["inputTokens"], 210)
        self.assertEqual(result["byTransport"]["batch"]["outputTokens"], 80)
        self.assertEqual(result["byTransport"]["batch"]["cachedInputTokens"], 60)
        self.assertEqual(result["byTransport"]["batch"]["estimatedUsd"], "0.002400000")
        self.assertTrue(result["needsReconciliation"])
        for marker in ("PRIVATE", "SECRET", "OTHER-ID", "responseId"):
            self.assertNotIn(marker, json.dumps(result))
        self.assertEqual(self.state, saved)

    def test_legacy_handoff_is_unsettled_until_receipt_only_for_sent_steps(self):
        parts = self.state["jobs"]["SECRET-KEY"]["parts"]
        parts["write"] = {"state": "ready", "reserve": 3_000_000}
        # A legacy handoff can have been dispatched even though its local
        # state stays ready until receipt. The later verify step is untouched.
        for mode in ("screen", "submit", "standard"):
            with self.subTest(mode=mode):
                self.state["handoff"] = {"mode": mode, "requests": [["SECRET-KEY", "write", "hash"]]}
                r = spend.summary(self.state, NOW)
                self.assertEqual(r["heldUsd"], "0.113400000")
                self.assertEqual(r["unsentUsd"], "0.008000000")
                self.assertEqual(r["unsettledUsd"], "0.105400000")
                self.assertTrue(r["needsReconciliation"])
                self.assertNotIn("SECRET", json.dumps(r))
        self.state["handoff"] = {"mode": "read", "requests": []}
        self.assertEqual(spend.summary(self.state, NOW)["unsentUsd"], "0.011000000")

    def test_same_month_decrease_cannot_inflate_gap_to_target(self):
        self.state["statement"] = {"as_of": NOW.isoformat(), "project": 2_000_000_000}
        later = NOW + timedelta(minutes=2)
        snap = {"as_of": later.isoformat(), "project_usd": "1.97"}
        result = spend.summary(self.state, later, snap)
        self.assertTrue(result["project"]["needsReview"])
        self.assertIsNone(result["project"]["gapToTargetUsd"])
        self.assertEqual(result["project"]["displayedUsd"], "1.970000000")
        snap["as_of"] = JANUARY.isoformat()
        result = spend.summary(self.state, JANUARY, snap)
        self.assertFalse(result["project"]["needsReview"])
        self.assertEqual(result["project"]["gapToTargetUsd"], "18.030000000")

    def test_previous_month_holds_not_usage_and_unsent_cancellation(self):
        job = self.state["jobs"]["SECRET-KEY"]
        job["parts"]["prepare"] = {"state": "unused", "debit": 0, "billed": JANUARY.isoformat()}
        job["parts"]["write"] = {"state": "closed-unusable", "debit": 5000, "billed": JANUARY.isoformat()}
        result = spend.summary(self.state, JANUARY)
        self.assertEqual(result["estimatedUsd"], "0.000005000")
        self.assertEqual(result["countedUsageRows"], 0)
        self.assertEqual(result["heldUsd"], "0.110400000")
        self.assertTrue(result["delayed"])
        self.assertEqual(result["byTransport"]["unclassified"]["estimatedUsd"], "0.000005000")

    def test_snapshot_never_added_to_local_or_mistaken_for_permission(self):
        observation = {"as_of": NOW.isoformat(), "project_usd": "3.42"}
        result = spend.summary(self.state, NOW, observation)
        self.assertEqual(result["project"]["displayedUsd"], "3.420000000")
        self.assertEqual(result["project"]["gapToTargetUsd"], "16.580000000")
        self.assertNotIn("availableUsd", result["project"])
        self.assertTrue(result["needsReconciliation"])
        self.assertEqual(result["unsettledUsd"], "0.102400000")
        self.assertIsNone(self.state["statement"])
        self.assertFalse(spend.summary(self.state, NOW + timedelta(hours=25), observation)["project"]["fresh"])
        self.assertIsNone(spend.summary(self.state, JANUARY, observation)["project"])
        with self.assertRaises(costs.DraftError):
            spend.summary(self.state, NOW - timedelta(seconds=1), observation)
        with self.assertRaises(costs.DraftError):
            spend.summary(self.state, NOW, dict(observation, project_usd="-1"))

    def test_use_existing_observation_until_superseded_never_echo_book(self):
        self.state["statement"] = {"as_of": NOW.isoformat(), "project": 2_000_000_000,
                                   "digest": "PRIVATE-STATEMENT"}
        result = spend.summary(self.state, NOW)
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertEqual(result["project"]["source"], "ledger")
        self.assertEqual(result["project"]["displayedUsd"], "2.000000000")
        self.assertIsNone(spend.summary(self.state, JANUARY)["project"])
        later = NOW + timedelta(minutes=2)
        recent = {"as_of": later.isoformat(), "project_usd": "3"}
        self.assertEqual(spend.summary(self.state, later, recent)["project"]["source"], "snapshot")
        self.assertEqual(self.state["statement"]["project"], 2_000_000_000)
        for earlier in (NOW, NOW - timedelta(seconds=1)):
            with self.assertRaises(costs.DraftError):
                spend.summary(self.state, NOW, dict(recent, as_of=earlier.isoformat()))

    def test_clock_rollback_and_invalid_counts_are_not_reported(self):
        self.state["last"] = (NOW + timedelta(seconds=5)).isoformat()
        with self.assertRaises(costs.DraftError):
            spend.summary(self.state, NOW)
        self.state["last"] = None
        part = self.state["jobs"]["SECRET-KEY"]["parts"]["prepare"]
        part["usage"]["read"] += 100
        with self.assertRaises(costs.DraftError):
            spend.summary(self.state, NOW)

    def test_over_target_shows_no_remaining_and_never_writes(self):
        statement = {"project_usd": "20.01", "as_of": NOW.isoformat()}
        snap = spend.summary(self.state, NOW, statement)
        self.assertEqual(snap["project"]["gapToTargetUsd"], "0.000000000")
        self.assertTrue(snap["project"]["overTarget"])
        self.assertFalse(self.state["suspended"])

    def test_cannot_claim_another_month_or_preview_inconsistent_usage(self):
        self.state["jobs"]["SECRET-KEY"]["parts"]["write"]["debit"] += 1
        with self.assertRaises(costs.DraftError):
            spend.summary(self.state, NOW)
