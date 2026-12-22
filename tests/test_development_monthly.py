"""No network, live secrets, receipts or desktop state in this suite."""
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).parent))

from development_drafts import closure, console, costs, desk, editorial, journal, monthly, pilot, planner, provider, report
from test_development_comparison import reply
from test_development_console import rows
from test_development_drafts import fixture, NOW, STATEMENT, Stub


def reviewed(n):
    return fixture(n) | {"facts": {"area": "【庁 p.1】広場10㎡", "lane": "【県 p.3】歩道の整備を予定"}}


class MonthTest(unittest.TestCase):
    def setUp(self):
        self.cases = [reviewed(1)]
        self.state = journal.fresh()
        self.api = Stub()
        self.work = desk.Desk(self.state, lambda: None, self.api, self.cases, now=lambda: NOW)

    def quote(self, track="normal"):
        row, = monthly.overview(self.state, self.cases, NOW, STATEMENT)["cases"]
        return next(c for c in row["choices"] if c["track"] == track)

    def stage(self, code):
        return list(console.prepare(self.state, self.cases, STATEMENT, NOW, article=code).values())

    def test_no_charge_inventory_shows_unranked_leads_missing_and_prior_records(self):
        for size in [1, 2, 33]:
            leads = [fixture(i) | {"question": ""} for i in range(size)]
            self.assertFalse(planner.select(self.state, leads, mode="regular"))
            result = monthly.overview(self.state, leads, NOW)
            self.assertTrue(result["dryRun"])
            self.assertIsNone(result["availableUsd"])
            self.assertEqual(len(result["cases"]), size)
            self.assertTrue(all(r["status"] == "needs-sources" and not r["choices"] for r in result["cases"]))
        self.assertEqual(self.state, journal.fresh())
        self.assertEqual(monthly.overview(self.state, self.cases, NOW)["cases"][0]["choices"][0]["deferred"],
                         "statement-required")
        self.assertFalse(monthly.overview(self.state, [fixture(1)], NOW)["cases"][0]["choices"])
        self.stage(self.quote()["order"])
        self.assertEqual(monthly.overview(self.state, [], NOW)["priorEvidenceToCheck"], ["1"])

    def test_one_approved_article_without_pilot_or_key_per_wave(self):
        costs_seen, orders = [], set()
        for expected in [["prepare", "challenge"], ["write"], ["verify", "stress"]]:
            q = self.quote("deep")
            self.assertEqual(q["steps"], expected)
            self.assertIsNone(q["deferred"])
            self.assertNotIn(q["order"], orders)
            costs_seen.append(q["newReserveUsd"])
            orders.add(q["order"])
            inputs = self.stage(q["order"])
            for src in inputs:
                self.assertTrue(all("工程表" in r["body"]["instructions"] for r in rows(src)))
                console.collect(self.state, self.cases, NOW, src, reply(src))
            for k in orders:
                with self.assertRaises(costs.DraftError):
                    self.stage(k)
            self.work.send_ready(STATEMENT)
        self.assertFalse(self.api.traces)
        self.assertFalse(self.api.batches)
        self.assertEqual(costs_seen, ["2.037760000", "0.000000000", "0.000000000"])
        self.assertEqual(journal.held(self.state, NOW)[1], 0)
        future = NOW + timedelta(days=31)
        fresh = STATEMENT | {"as_of": future.isoformat()}
        after = monthly.overview(self.state, self.cases, future, fresh)
        self.assertEqual(after["cases"][0]["status"], "private-review")
        self.assertFalse(after["cases"][0]["choices"])
        self.assertFalse(planner.select(self.state, self.cases, mode="regular"))
        changed = [self.cases[0] | {"evidence_id": provider.digest("changed")}]
        after = monthly.overview(self.state, changed, future, fresh)
        self.assertTrue(after["cases"][0]["priorVersion"])
        self.assertEqual(len(after["cases"][0]["choices"]), 2)
        for k in orders:
            with self.assertRaises(costs.DraftError):
                console.prepare(self.state, changed, fresh, future, article=k)

    def test_mode_and_funding_are_explicit(self):
        q = self.quote()
        with self.assertRaises(costs.DraftError):
            console.prepare(self.state, self.cases, STATEMENT, NOW, article=q["order"], compare_holds=True)
        for statement in [STATEMENT | {"other_planned_usd": "19.50"}, STATEMENT | {"other_pending_usd": "1.00"}]:
            with self.assertRaises(costs.DraftError):
                console.prepare(self.state, self.cases, statement, NOW, article=q["order"])
        self.assertEqual(self.state, journal.fresh())
        src, = self.stage(q["order"])
        with self.assertRaises(costs.DraftError):
            self.stage(q["order"])
        with self.assertRaises(costs.DraftError):
            self.work.send_ready(STATEMENT)
        console.collect(self.state, self.cases, NOW, src, reply(src, held=True))
        row, = monthly.overview(self.state, self.cases, NOW)["cases"]
        self.assertEqual(row["status"], "editorial-hold")
        self.assertEqual(row["choices"], [])

    def confirmation(self, src, mode="never-submitted", charges=None):
        return {"inputSha256": sha256(src).hexdigest(), "evidenceSha256": sha256(b"stub").hexdigest(),
                "checkedAt": (NOW + timedelta(minutes=21)).isoformat(), "confirmed": True,
                "outcome": mode, "failedChargesUsd": charges or {}}

    def test_expired_order_requires_matching_confirmation_and_cannot_reopen(self):
        k = self.quote()["order"]
        src, = self.stage(k)
        record = self.confirmation(src)
        later = NOW + timedelta(minutes=24)
        before = deepcopy(self.state)
        for m in ({"checkedAt": NOW.isoformat()}, {"confirmed": False}, {"inputSha256": "0" * 64},
                  {"evidenceSha256": "0" * 64}, {"outcome": "failed-settled"}):
            with self.assertRaises(costs.DraftError):
                closure.reconcile(self.state, record | m, b"stub", later)
            self.assertEqual(self.state, before)
        closure.reconcile(self.state, record, b"stub", later)
        self.assertEqual(journal.held(self.state, later)[:2], (0, 0))
        self.assertFalse(monthly.overview(self.state, self.cases, later)["cases"][0]["choices"])
        with self.assertRaises(costs.DraftError):
            console.prepare(self.state, self.cases, STATEMENT, later, article=k)
        with self.assertRaises(costs.DraftError):
            closure.reconcile(self.state, record, b"stub", later)

    def test_expense_unknown_is_not_settled_and_cannot_be_waived_as_unsent(self):
        src, = self.stage(self.quote()["order"])
        cid = rows(src)[0]["custom_id"]
        error = provider.packed({"custom_id": cid, "error": {"code": "failed"}}).encode()
        console.collect(self.state, self.cases, NOW, src, b"", error)
        status = report.summary(self.state, self.cases, NOW)
        self.assertTrue(status["batches"][0]["outputReceived"])
        self.assertFalse(status["batches"][0]["reconciled"])
        view = monthly.overview(self.state, self.cases, NOW)
        self.assertEqual(view["ordersToCheck"][0]["unsettled"], [cid])
        self.assertTrue(view["needsReconciliation"])
        later = NOW + timedelta(minutes=22)
        for wrong in (self.confirmation(src), self.confirmation(src, "failed-settled", {"other": "0.01"})):
            with self.assertRaises(costs.DraftError):
                closure.reconcile(self.state, wrong, b"stub", later)
        self.assertGreater(journal.held(self.state, later)[1], 0)
        old = deepcopy(self.state)
        for charge, suspended in (("0.01", False), ("1", True)):
            x = deepcopy(old)
            closure.reconcile(x, self.confirmation(src, "failed-settled", {cid: charge}), b"stub", later)
            self.assertEqual(journal.held(x, later)[:2], (costs.amount(charge), 0))
            self.assertEqual(x["suspended"], suspended)
            self.assertTrue(report.summary(x, self.cases, later)["batches"][0]["reconciled"])

    def test_early_certificate_failure_does_not_hold_the_pilot_budget(self):
        cases = [fixture(n) for n in (1, 2, 3)]
        saved = []
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "pilot").mkdir()
            (folder / "pilot/receipt.b64").write_text("test-certificate")
            with (patch.object(pilot, "latest", return_value=("a" * 40, 9)),
                  patch.object(desk, "clock", return_value=NOW),
                  patch.object(pilot.handoff, "sign", return_value={}),
                  patch.object(pilot.handoff, "pin", return_value="stub"),
                  patch.object(pilot.handoff, "check_signature", side_effect=costs.DraftError("expired")) as check,
                  patch.object(pilot, "github") as post):
                with self.assertRaisesRegex(costs.DraftError, "expired"):
                    pilot.issue(folder, self.state, lambda: saved.append(deepcopy(self.state)), cases, "screen", STATEMENT)
                check.assert_called_once()
                post.assert_not_called()
        self.assertTrue(saved)
        for state in [*saved, self.state]:
            self.assertNotIn("handoff", state)
            self.assertNotIn("pilot", state)
            self.assertEqual(journal.held(state, NOW)[:2], (0, 0))

    def test_separate_decision_rounds_or_quotas_cannot_be_ranked_together(self):
        cohorts = []
        for base in (10, 20):
            cases = [fixture(i) | {"question": ""} for i in range(base, base + 5)]
            work = desk.Desk(self.state, lambda: None, self.api, cases, now=lambda: NOW)
            work.reserve(STATEMENT, "regular", seats=3)
            work.send_ready(STATEMENT)
            cohorts.extend(cases)
            self.assertIsNotNone(planner.compare(self.state, cases, 3))
            self.assertIsNone(planner.compare(self.state, cases, 2))
            self.assertIsNone(planner.compare(self.state, cases[:-1], 3))
        self.assertIsNone(planner.compare(self.state, cohorts, 3))
        summary = report.summary(self.state, cohorts, NOW, private=True)
        self.assertEqual([g["seats"] for g in summary["sourceReviewComparisons"]], [3, 3])
        self.assertEqual(len(planner.comparisons(self.state, cohorts[1:])), 1)

    def test_private_language_checks_preserve_the_paid_result(self):
        c = reviewed(1)
        c["facts"]["scope"] = "【県 p.2】事業区域"
        value = dict.fromkeys(editorial.DRAFT_FIELDS, "")
        value.update(verdict="candidate", evidence=["area", "lane"], reading="供用日は未確定",
                     check="営業している開放前後に確認")
        old = deepcopy(value)
        self.assertEqual(len(editorial.review_notes(c, value)), 3)
        self.assertEqual(old, value)
        value.update(evidence=["area", "scope"], reading="工程表では供用日を確認できない", check="現場を比べる")
        self.assertEqual(editorial.review_notes(c, value), [])
        value.update(check="広場開放前後に自店の入店組数と注文待ちを比べる")
        self.assertEqual(len(editorial.review_notes(c, value)), 1)

    def test_unsubmitted_steps_keep_their_reservation_without_counting_as_late(self):
        src, = self.stage(self.quote()["order"])
        later = NOW + timedelta(days=5)
        updated = STATEMENT | {"as_of": later.isoformat()}
        self.assertTrue(journal.held(self.state, later)[2])
        console.collect(self.state, self.cases, NOW, src, reply(src))
        expected = costs.reserve("write") + costs.reserve("verify")
        self.assertEqual(journal.held(self.state, later)[1:], (expected, False))
        view = monthly.overview(self.state, self.cases, later, updated)
        follow, = view["cases"][0]["choices"]
        self.assertIsNone(follow["deferred"])
        files = console.prepare(self.state, self.cases, updated, later, article=[follow["order"]])
        self.assertEqual(len(files), 1)
        self.assertFalse(journal.held(self.state, later)[2])

    def test_dry_run_withdrawal_frees_only_future_steps_and_preserves_state(self):
        src, = self.stage(self.quote()["order"])
        old = deepcopy(self.state)
        view = monthly.overview(self.state, [], NOW, STATEMENT)
        self.assertEqual(view["heldUsd"], costs.dollars(costs.reserve("prepare")))
        self.assertEqual(view["projectedReleaseUsd"], costs.dollars(costs.reserve("write") + costs.reserve("verify")))
        self.assertEqual(self.state, old)
        console.collect(self.state, [], NOW, src, reply(src))
        self.assertEqual(journal.held(self.state, NOW)[1], 0)
        self.assertTrue(journal.held(self.state, NOW)[0])

    def test_owner_cannot_use_same_dashboard_proof_for_a_different_order(self):
        first, second = self.stage(self.quote("deep")["order"])
        later = NOW + timedelta(minutes=22)
        closure.reconcile(self.state, self.confirmation(first), b"stub", later)
        with self.assertRaises(costs.DraftError):
            closure.reconcile(self.state, self.confirmation(second), b"stub", later)
        self.assertEqual(journal.held(self.state, later)[1], costs.reserve("challenge"))

    def test_five_explicit_articles_share_model_files_and_never_reserve_a_subset(self):
        cases = [reviewed(n) for n in range(1, 7)]
        def choices():
            rows = monthly.overview(self.state, cases, NOW, STATEMENT)["cases"]
            return [next(c["order"] for c in row["choices"] if c["track"] == ("deep" if i < 2 else "normal"))
                    for i, row in enumerate(rows[:5])]
        selection = choices()
        alternate = monthly.overview(self.state, cases, NOW, STATEMENT)["cases"][0]["choices"][0]["order"]
        for order in ([], selection + [selection[0]], selection + [alternate], selection + ["bad"],
                      [str(i) for i in range(9)]):
            with self.assertRaises(costs.DraftError):
                console.prepare(self.state, cases, STATEMENT, NOW, article=order)
            self.assertEqual(self.state, journal.fresh())
        with self.assertRaises(costs.DraftError):
            console.prepare(self.state, cases, STATEMENT | {"other_planned_usd": "15"}, NOW, article=selection)
        self.assertEqual(self.state, journal.fresh())
        for sizes in [[5, 2], [5], [7]]:
            files = console.prepare(self.state, cases, STATEMENT, NOW, article=choices())
            self.assertEqual([len(rows(src)) for src in files.values()], sizes)
            for src in files.values():
                console.collect(self.state, cases, NOW, src, reply(src))
        view = monthly.overview(self.state, cases, NOW)
        self.assertEqual([r["status"] for r in view["cases"]], ["private-review"] * 5 + ["reviewed"])
        self.assertFalse(view["needsReconciliation"])
