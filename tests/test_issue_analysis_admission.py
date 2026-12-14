"""The run list is the reservation ledger, including ambiguous network outcomes."""

from datetime import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from issue_analysis_admission import ANALYSIS, JST, admit


NOW = datetime(2026, 12, 14, 0, 10, tzinfo=JST)
REPO = "BootGeekun/urban-ledger"


def reservation(number, operation="incident", issue=None, created_at="2026-12-13T15:09:00Z", **changes):
    return {
        "id": 500 + number, "run_number": number, "run_attempt": 1,
        "event": "workflow_dispatch", "created_at": created_at,
        "display_title": f"Issue analysis / {operation} / {number if issue is None else issue}",
        "head_branch": "main", "path": ANALYSIS, **changes,
    }


class AdmissionTests(unittest.TestCase):
    def decide(self, rows, operation="incident", number=None, issue=None, **fields):
        number = number or len(rows)
        ticket = {"state": "open", "created_at": "2026-12-13T15:05:00Z", **fields}
        api = Mock(side_effect=[{"workflow_runs": rows}, ticket])
        return admit(api, REPO, operation, str(number if issue is None else issue),
                     run_id=500 + number, run_number=number, now=NOW)

    def test_first_and_third_allowed_fourth_denied_even_if_earlier_attempts_uncertain(self):
        first = reservation(1, "history", issue=105, conclusion="failure")
        rows = [first, reservation(2, status="queued"), reservation(3, conclusion="cancelled")]
        self.assertIsNone(self.decide([reservation(1)]))
        self.assertIsNone(self.decide(rows[::-1]))
        self.assertEqual(self.decide(rows + [reservation(4)]), "daily limit reached")
        self.assertEqual(self.decide(rows + [reservation(4, "history", 88)], "history", issue=88),
                         "daily limit reached")
        self.assertIsNone(self.decide(rows + [reservation(4, "probe", 0)], "probe", issue=0))

    def test_later_job_starting_first_cannot_steal_the_earlier_slot(self):
        rows = [reservation(1), reservation(2), reservation(3), reservation(4, status="in_progress")]
        self.assertIsNone(self.decide(rows, number=3))
        self.assertEqual(self.decide(rows), "daily limit reached")

    def test_jst_date_rollover_and_duplicate_issues(self):
        yesterday = reservation(1, issue=4, created_at="2026-12-13T14:59:59Z")
        rows = [yesterday, reservation(2), reservation(3)]
        self.assertEqual(self.decide([yesterday], issue=4), "stale dispatch")
        self.assertIsNone(self.decide(rows + [reservation(4, issue=77)], issue=77))
        self.assertEqual(self.decide(rows + [reservation(4)]), "duplicate incident")
        self.assertEqual(self.decide([reservation(1), reservation(2, issue=1)], issue=1), "duplicate incident")

    def test_prior_date_connection_and_probe_do_not_consume_today(self):
        rows = [reservation(1, "probe", 0), reservation(2, "connect", 0),
                reservation(3, created_at="2026-12-13T14:59:59Z"),
                reservation(4), reservation(5), reservation(6)]
        self.assertIsNone(self.decide(rows))

    def test_reject_stale_closed_or_future_incidents(self):
        self.assertEqual(self.decide([reservation(1)], state="closed"), "incident no longer open")
        for stamp in ("2026-12-12T15:10:00Z", "2026-12-13T15:09:02Z"):
            self.assertEqual(self.decide([reservation(1)], created_at=stamp), "outside the new-issue window")

    @patch("issue_analysis_admission.time.sleep")
    def test_github_indexing_lag_only_repeats_reads(self, sleep):
        row = reservation(1, "probe", 0)
        read = Mock(side_effect=[{"workflow_runs": []},
                                 {"workflow_runs": [{**row, "display_title": "Analyze collection issues"}]},
                                 {"workflow_runs": [row]}])
        self.assertIsNone(admit(read, REPO, "probe", "0", run_id=501, run_number=1, now=NOW))
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(read.call_count, 3)

    @patch("issue_analysis_admission.time.sleep")
    def test_unknown_history_is_not_permission(self, sleep):
        malformed = [{"run_attempt": 2}, {"path": "other"}, {"id": 9}, {"event": "pull_request"},
                     {"head_branch": "fork"}, {"display_title": "other"}]
        for changes in malformed:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.decide([reservation(1, **changes)])
        for rows in [[reservation(3), reservation(3)],
                     [reservation(1), reservation(2, display_title="other"), reservation(3)]]:
            with self.assertRaises(ValueError):
                self.decide(rows, number=3)
        missing = Mock(side_effect=[{"workflow_runs": [reservation(1), reservation(3)]},
                                    {"state": "open", "created_at": "2026-12-13T15:05:00Z"}] * 6)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            admit(missing, REPO, "incident", "3", run_id=503, run_number=3, now=NOW)
        self.assertEqual(sleep.call_count, 5)
        with self.assertRaises(TimeoutError):
            admit(Mock(side_effect=TimeoutError), REPO, "incident", "1", run_id=501,
                  run_number=1, now=NOW)


if __name__ == "__main__":
    unittest.main()
