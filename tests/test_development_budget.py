"""Private development spending, with synthetic statements and no network."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from development_drafts import costs, journal
from development_drafts.costs import DraftError, amount


NOW = datetime(2026, 12, 25, tzinfo=timezone.utc)
JANUARY = datetime(2027, 1, 1, tzinfo=timezone.utc)
CASE = {"id": "1", "evidence_id": "a" * 64}


def statement(now=NOW, **fields):
    return {"as_of": now.isoformat(), "project_usd": "0", "other_usd": "0", "other_pending_usd": "0",
            "other_planned_usd": "0", "priority_planned_usd": "0", **fields}


def response(step="prepare", **usage):
    return {"model": costs.STEPS[step].model, "usage": {
        "input_tokens": 10, "output_tokens": 0 if step == "decide" else 7,
        "input_tokens_details": {"cached_tokens": 2}, **usage,
    }}


class Tariffs(unittest.TestCase):
    def test_exact_dollar_amounts_and_undiscounted_reservations(self):
        self.assertEqual(amount("0.000000001"), 1)
        self.assertEqual(costs.dollars(1), "0.000000001")
        for bad in ("-1", "1e-3", "0.0000000001", "NaN", 1, True):
            with self.subTest(bad=bad), self.assertRaises(DraftError):
                amount(bad)
        self.assertEqual({k: costs.ceiling(k) for k in costs.TRACKS}, {
            "decision": 1_024_000, "normal": 747_520_000, "deep": 2_037_760_000, "audit": 1_372_160_000,
        })

    def test_cache_breakdown_and_reasoning_counted_once(self):
        detail = {"cached_tokens": 2, "cache_write_tokens": 5}
        self.assertEqual(costs.metered("decide", response("decide", input_tokens_details=detail))["estimated"], 945)
        detail["cache_write_tokens_details"] = {"ttl_12h_tokens": 3, "ttl_30m_tokens": 2}
        for step, expected in (("prepare", 48_100), ("challenge", 192_400)):
            data = response(step, total_tokens=17, input_tokens_details=detail,
                            output_tokens_details={"reasoning_tokens": 5})
            self.assertEqual(costs.metered(step, data), {
                "input": 10, "output": 7, "read": 2, "write30m": 2, "write12h": 3,
                "reasoning": 5, "estimated": expected, "overrun": False,
            })

    def test_inconsistent_usage_cannot_release_a_hold(self):
        for data in (response(input_tokens=True), response(input_tokens=None),
                     response(total_tokens=18), response(total_tokens=17.0), response(output_tokens_details=[]),
                     response(output_tokens_details={"reasoning_tokens": 8}),
                     response(input_tokens_details={"cached_tokens": 11}),
                     response(input_tokens_details={"cached_tokens": 2, "cache_write_tokens": 1}),
                     response("challenge"), response() | {"service_tier": "priority"}):
            with self.subTest(data=data), self.assertRaises(DraftError):
                costs.metered("prepare", data)
        with self.assertRaises(DraftError):
            costs.metered("decide", response("decide", output_tokens=1))
        with self.assertRaises(DraftError):
            costs.metered("decide", response("decide", input_tokens=1, total_tokens=True,
                                             input_tokens_details={"cached_tokens": 0}))
        for usage in ({"input_tokens": 49_153}, {"output_tokens": 3073}):
            self.assertTrue(costs.metered("prepare", response(**usage))["overrun"])


class DevelopmentBudget(unittest.TestCase):
    def setUp(self):
        self.state = journal.fresh()

    def record_decision(self, data, at=NOW):
        self.assertIsNone(journal.claim(self.state, CASE, "decision", data, at))
        job = self.state["jobs"][journal.key(CASE, "decision")]
        job["parts"]["decide"].update(state="complete", debit=amount("0.001"),
                                     billed=(at + timedelta(seconds=1)).isoformat())
        return job

    def test_floor_and_overlapping_provider_total_are_alternative_bounds(self):
        for fields, expected in (
            ({"project_usd": "6", "other_usd": "6"}, "10"),
            ({"project_usd": "12", "other_usd": "12"}, "8"),
            ({"project_usd": "12", "other_usd": "4", "other_pending_usd": "1", "other_planned_usd": "2"}, "5"),
            ({"project_usd": "20"}, "0"),
            ({"project_usd": "50"}, "0"),
        ):
            with self.subTest(fields=fields):
                self.assertEqual(journal.budget(self.state, statement(**fields), NOW)["available"], amount(expected))

    def test_stale_conflicting_and_incomplete_statements(self):
        for data in (statement(NOW + timedelta(hours=1)), statement(NOW - timedelta(hours=25)),
                     statement(renewal_at=JANUARY.isoformat()),
                     statement(other_usd="1"), {}):
            with self.subTest(data=data), self.assertRaises(DraftError):
                journal.budget(self.state, data, NOW)
        self.assertIsNone(journal.claim(self.state, CASE, "normal", statement(), NOW))
        for data in (statement(NOW - timedelta(seconds=1)), statement(project_usd="1")):
            with self.subTest(data=data), self.assertRaises(DraftError):
                journal.budget(self.state, data, NOW)
        with self.assertRaises(DraftError):
            journal.budget(self.state, statement(JANUARY - timedelta(seconds=1)), JANUARY)

    def test_declined_request_still_invalidates_older_balance(self):
        newer = NOW + timedelta(minutes=5)
        empty = statement(newer, project_usd="20")
        self.assertEqual(journal.claim(self.state, CASE, "normal", empty, newer), "budget")
        with self.assertRaises(DraftError):
            journal.claim(self.state, CASE, "normal", statement(), newer)
        newest = newer + timedelta(seconds=1)
        with self.assertRaises(DraftError):
            journal.claim(self.state, CASE, "normal", statement(newest), newest)
        self.assertFalse(self.state["jobs"])
        self.assertIsNone(journal.claim(self.state, CASE, "normal", statement(JANUARY), JANUARY))

    def test_renewal_cannot_disappear_or_move_before_credit_reset(self):
        renewal = NOW + timedelta(minutes=10)
        first = statement(renewal_at=renewal.isoformat(), credit_room_usd="0")
        self.assertEqual(journal.claim(self.state, CASE, "decision", first, NOW), "budget")
        later = NOW + timedelta(seconds=1)
        reset = {"renewal_at": JANUARY.isoformat(), "credit_room_usd": "1"}
        for data in (statement(later), statement(later, **reset)):
            with self.subTest(data=data), self.assertRaises(DraftError):
                journal.budget(self.state, data, later)
        with self.assertRaises(DraftError):
            journal.budget(self.state, statement(later, **reset), renewal)
        self.assertIsNone(journal.claim(self.state, CASE, "decision", statement(renewal, **reset), renewal))

    def test_japanese_new_year_is_still_december_utc(self):
        tokyo = datetime.fromisoformat("2027-01-01T00:00:00+09:00")
        self.assertEqual(journal.month_end(tokyo), JANUARY)
        job = self.record_decision(statement(tokyo), tokyo)
        self.assertEqual(job["start"], "2026-12-31T15:00:00+00:00")
        after = tokyo + timedelta(seconds=2)
        self.assertEqual(journal.snapshot(self.state, after)["month"], "2026-12")
        self.assertEqual(journal.held(self.state, after), (amount("0.001"), 0, False))
        self.assertEqual(journal.held(self.state, JANUARY), (0, 0, False))
        with self.assertRaises(DraftError):
            journal.held(self.state, tokyo.replace(tzinfo=None))

    def test_local_debit_survives_lagging_totals_without_double_counting(self):
        self.record_decision(statement(project_usd="18"))
        for minutes, total in ((0, "18"), (5, "18"), (10, "18"), (15, "18.001")):
            snapshot = statement(NOW + timedelta(minutes=minutes), project_usd=total)
            window = journal.observe(self.state, snapshot, NOW + timedelta(minutes=minutes + 1))
            self.assertEqual(window["available"], amount("1.999"))

    def test_credit_cycle_remembers_local_charge_across_calendar_months(self):
        renewal = (JANUARY + timedelta(days=5)).isoformat()
        self.record_decision(statement(renewal_at=renewal, credit_room_usd="1"))
        for at, credit in ((JANUARY, "1"), (JANUARY + timedelta(hours=1), "0.999")):
            data = statement(at, renewal_at=renewal, credit_room_usd=credit)
            window = journal.observe(self.state, data, at)
            self.assertEqual((window["billed"], window["available"]), (0, amount("0.999")))

    def test_daily_statement_expires_after_24_hours(self):
        cutoff = NOW + timedelta(hours=24)
        self.assertIsNone(journal.admission(self.state, statement(), cutoff, "normal"))
        with self.assertRaises(DraftError):
            journal.admission(self.state, statement(), cutoff + timedelta(seconds=1), "normal")

    def test_all_phases_reserved_before_next_case(self):
        data = statement(project_usd="17.961216")  # One deep article and one decision fit exactly.
        self.assertIsNone(journal.claim(self.state, CASE, "deep", data, NOW))
        self.assertEqual(journal.claim(self.state, CASE, "normal", data, NOW), "known")
        self.assertIsNone(journal.claim(self.state, CASE, "decision", data, NOW))
        self.assertEqual(journal.claim(self.state, CASE | {"id": "2"}, "decision", data, NOW), "budget")
        self.assertEqual(journal.budget(self.state, data, NOW)["available"], 0)

    def test_each_delivery_window_stops_at_the_earlier_renewal(self):
        for track, minimum, reason in (("decision", 5, "period"), ("normal", 84 * 60, "period"),
                                       ("deep", 84 * 60, "period"), ("audit", 56 * 60, "audit-window")):
            boundary = NOW + timedelta(minutes=minimum)
            data = statement(renewal_at=boundary.isoformat(), credit_room_usd="10")
            with self.subTest(track=track):
                self.assertIsNone(journal.admission(self.state, data, NOW, track))
                self.assertEqual(journal.admission(self.state, data, NOW + timedelta(seconds=1), track), reason)

    def test_optional_memo_requires_verified_surplus_and_only_once(self):
        early = NOW - timedelta(seconds=1)
        self.assertEqual(journal.admission(self.state, statement(early), early, "audit"), "audit-window")
        for fields, reason in (({"priority_planned_usd": None}, "check-priority"),
                               ({"other_pending_usd": "1"}, "check-priority"),
                               ({"priority_planned_usd": "9"}, "priority-buffer"),
                               ({"project_usd": "12.514560001"}, "priority-buffer")):
            self.assertEqual(journal.admission(self.state, statement(**fields), NOW, "audit"), reason)
        # Exactly $7.48544 remains, including three priority deep dives.
        self.assertIsNone(journal.admission(self.state, statement(project_usd="12.51456"), NOW, "audit"))
        self.assertIsNone(journal.claim(self.state, CASE, "audit", statement(), NOW))
        self.assertEqual(journal.claim(self.state, CASE | {"id": "2"}, "audit", statement(), NOW), "audit-used")

    def test_stop_releases_only_unsent_work_and_holds_survive_new_year(self):
        self.assertIsNone(journal.claim(self.state, CASE, "deep", statement(), NOW))
        job = self.state["jobs"][journal.key(CASE, "deep")]
        job["parts"]["prepare"].update(state="complete", debit=amount("0.1"), billed=NOW.isoformat())
        job["parts"]["challenge"]["state"] = "sent"
        journal.stop(job, "timeout", NOW)
        held = amount("1.10592")
        self.assertEqual(journal.held(self.state, NOW), (amount("0.1"), held, False))
        self.assertEqual(journal.held(self.state, JANUARY), (0, held, True))
        self.assertEqual(journal.budget(self.state, statement(JANUARY), JANUARY)["available"], amount("10") - held)
        self.assertEqual(journal.claim(self.state, CASE, "normal", statement(JANUARY), JANUARY), "known")

    def test_concurrent_snapshots_cannot_spend_the_same_balance(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        data = statement(renewal_at=JANUARY.isoformat(), credit_room_usd="2.1")
        second = CASE | {"id": "2"}
        with (journal.open_book(root, create=True) as (one, save_one),
              journal.open_book(root, write=True) as (two, save_two)):
            self.assertIsNone(journal.claim(one, CASE, "deep", data, NOW))
            self.assertIsNone(journal.claim(two, second, "deep", data, NOW))
            save_one()
            with self.assertRaises(DraftError):
                save_two()
        with journal.open_book(root) as (stored, save):
            self.assertEqual(journal.claim(stored, second, "deep", data, NOW), "budget")
            self.assertEqual(journal.held(stored, NOW), (0, amount("2.03776"), False))
            with self.assertRaises(DraftError):
                save()


if __name__ == "__main__":
    unittest.main()
