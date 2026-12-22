"""Offline recovery with synthetic project requests and a disposable shared budget."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_project_link_provider import payload, reply
import draft_regional_insight as draft
from insights import budget
from project_links import follow_budget as recovery, refresh
from project_links.provider import Voter, request_id


class BudgetRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.work / "shared/drafts.sqlite3"
        self.enterContext(patch.object(recovery, "state_path", return_value=self.path))
        self.send = self.enterContext(patch.object(draft, "request_once", return_value=reply()))
        self.vote = ("example", "analyst", payload())
        self.key = request_id(*self.vote)

    def open(self, stack):
        return recovery.open_ledger(stack, self.work, None, self.path)[0]

    def inspect(self, *options):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(StringIO()), patch.object(os, "umask"):
            recovery.main(["--work", str(self.work), *options])
        return json.loads(output.getvalue())["holds"]

    def test_interruption_keeps_reservation_and_cannot_release_an_active_writer(self):
        def interrupt():
            raise OSError("interrupted before sending")

        with ExitStack() as stack:
            db = self.open(stack)
            budget.reserve(db, fingerprint="regional", now=datetime.now(timezone.utc), model=budget.SOL,
                           area_code="13103", purpose="sell", input_estimate=100, output_limit=100)
            with self.assertRaises(OSError):
                Voter(db, key="mock", limit=1, before_send=interrupt).vote(*self.vote)
            with self.assertRaises(SystemExit):
                self.inspect()
            previous = budget.reconciliation_record(db, self.key)
            self.assertEqual(previous["status"], "pending")
        self.send.assert_not_called()
        held, = self.inspect()
        self.assertEqual(held, {"status": "unknown", "fingerprint": self.key,
                                "clientRequestId": previous["clientRequestId"]})
        with self.assertRaises(SystemExit):
            self.inspect("--ack-auth", held["clientRequestId"])
        with ExitStack() as stack:
            db = self.open(stack)
            self.assertEqual(budget.reconciliation_record(db, self.key), {**previous, "status": "unknown"})
            self.assertEqual(budget.reconciliation_record(db, "regional")["status"], "pending")
            self.assertTrue(recovery.suspended(db))
            before = recovery.version(db)
            budget.reconcile(db, self.key, 0, datetime.now(timezone.utc))
            self.assertNotEqual(recovery.version(db), before)
            self.assertFalse(recovery.suspended(db))
            for retry in (True, False):
                voter = Voter(db, key="mock", limit=1, retry_auth=retry)
                self.assertEqual(voter.vote(*self.vote)["status"], "unknown")
            self.send.assert_not_called()
            self.assertEqual(voter.vote("unrelated", "analyst", payload())["status"], "saved")

    def test_acknowledge_one_auth_attempt_without_reissuing_or_approving_a_later_attempt(self):
        self.send.side_effect = draft.AuthenticationRejected
        with ExitStack() as stack:
            db = self.open(stack)
            Voter(db, key="mock", limit=1).vote(*self.vote)
            self.assertTrue(recovery.suspended(db))
            before = recovery.version(db)
        hold, = self.inspect()
        self.assertEqual(hold["status"], "auth_rejected")
        first = hold["clientRequestId"]
        self.assertEqual(self.inspect("--ack-auth", first), [])
        self.send.assert_called_once()
        with ExitStack() as stack:
            db = self.open(stack)
            self.assertNotEqual(recovery.version(db), before)
            self.assertFalse(recovery.suspended(db))
            self.assertEqual(Voter(db, key="mock", limit=1).vote(*self.vote)["status"], "auth_rejected")
            self.send.assert_called_once()
            # Only the manual retry path may reserve another attempt.
            retry = Voter(db, key="mock", limit=1, retry_auth=True)
            with patch.object(budget, "MONTHLY_LIMIT", 0):
                self.assertEqual(retry.vote(*self.vote)["status"], "budget_blocked")
            self.send.assert_called_once()
            self.assertEqual(retry.vote(*self.vote)["status"], "auth_rejected")
            self.assertTrue(recovery.suspended(db))
            self.assertEqual(db.execute("SELECT count(*) FROM auth_failures").fetchone()[0], 2)
        with self.assertRaises(SystemExit):
            self.inspect("--ack-auth", first)
        again, = self.inspect()
        self.assertNotEqual(again["clientRequestId"], first)
        self.assertEqual(again["clientRequestId"], self.send.call_args.args[-1])
        self.assertEqual(again["fingerprint"], self.key)

    def test_recovery_never_bootstraps_a_missing_binding(self):
        with self.assertRaises(SystemExit):
            self.inspect()
        self.assertFalse(self.path.exists())
        self.send.assert_not_called()

    def test_failure_in_the_last_slot_is_not_a_healthy_batch_limit(self):
        with ExitStack() as stack:
            db = self.open(stack)
            self.send.return_value = {**reply(), "output": []}
            voter = recovery.RefreshVoter(db, key="mock", limit=1)
            self.assertEqual(voter.vote(*self.vote)["status"], "rejected")
            self.assertFalse(voter.resume)
            self.send.return_value = reply()
            later = recovery.RefreshVoter(db, key="mock", limit=1)
            self.assertEqual(later.vote(*self.vote)["status"], "rejected")
            self.assertEqual(later.vote("new", "analyst", payload())["status"], "saved")
            self.assertTrue(later.resume)

    def test_old_failed_vote_does_not_block_other_queued_questions_or_monthly_reset(self):
        counts = {"failed": 1, "pending": 5, "blocked": 0}
        old = {"token": "same", "counts": counts, "resume": True, "month": "2026-01"}
        self.assertFalse(refresh._skip(old, "same", True))
        self.assertTrue(refresh._skip({**old, "resume": False}, "same", True))
        counts["blocked"] = 1
        with patch.object(refresh, "_month", return_value="2026-01"):
            self.assertTrue(refresh._skip(old, "same", True))
        with patch.object(refresh, "_month", return_value="2026-02"):
            self.assertFalse(refresh._skip(old, "same", True))
        counts["pending"] = 0
        self.assertTrue(refresh._skip(old, "same", True))
