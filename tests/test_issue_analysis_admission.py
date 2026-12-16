"""The run list is the reservation ledger, including ambiguous network outcomes."""

from datetime import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from collection_incident_issues import BOT_ID, BOT_LOGIN
from issue_analysis_admission import ANALYSIS, JST, MARKER, admit


NOW = datetime(2026, 12, 14, 0, 10, tzinfo=JST)
REPO = "BootGeekun/urban-ledger"
RUNS = f"/repos/{REPO}/actions/workflows/analyze-issues.yml/runs?per_page=100"
BOT = {"login": BOT_LOGIN, "id": BOT_ID}
OWNER = {"login": "BootGeekun", "id": 42}


def reservation(number, operation="incident", issue=None, created_at="2026-12-13T15:09:00Z", **changes):
    return {
        "id": 500 + number, "run_number": number, "run_attempt": 1,
        "event": "workflow_dispatch", "created_at": created_at,
        "display_title": f"Issue analysis / {operation} / {number if issue is None else issue}",
        "head_branch": "main", "path": ANALYSIS,
        "actor": OWNER if operation in {"history", "connect"} else BOT, **changes,
    }


class AdmissionTests(unittest.TestCase):
    def decide(self, rows, operation="incident", number=None, issue=None, **fields):
        number = number or len(rows)
        ticket = {"state": "open", "comments": 0, "created_at": "2026-12-13T15:05:00Z", **fields}
        api = Mock(side_effect=[{"workflow_runs": rows}, ticket])
        return admit(api, REPO, operation, str(number if issue is None else issue),
                     run_id=500 + number, run_number=number, now=NOW)

    def test_fourth_distinct_issue_and_history_are_allowed(self):
        first = reservation(1, "history", issue=105, conclusion="failure")
        rows = [first, reservation(2, status="queued"), reservation(3, conclusion="cancelled")]
        self.assertIsNone(self.decide([reservation(1)]))
        self.assertIsNone(self.decide(rows[::-1]))
        self.assertIsNone(self.decide(rows + [reservation(4)]))
        self.assertIsNone(self.decide(rows + [reservation(4, "history", 88)], "history", issue=88))
        self.assertIsNone(self.decide(rows + [reservation(4, "probe", 0)], "probe", issue=0))

    def test_earlier_reservation_wins_even_if_later_job_starts_first(self):
        for outcome in ({"status": "queued"}, {"conclusion": "failure"}, {"conclusion": "cancelled"}):
            with self.subTest(outcome=outcome):
                rows = [reservation(1, **outcome), reservation(2, issue=1, status="in_progress")]
                self.assertIsNone(self.decide(rows, number=1))
                self.assertEqual(self.decide(rows, issue=1), "duplicate incident")

    def test_same_issue_in_prior_history_or_manual_incident_does_not_reserve_it(self):
        rows = [reservation(1, "history", issue=88),
                reservation(2, issue=88, actor=OWNER),
                reservation(3, issue=88)]
        self.assertIsNone(self.decide(rows, issue=88))

    def test_uncertain_actor_on_same_issue_stops_admission(self):
        for actor in (None, {"id": BOT_ID}, {"id": BOT_ID, "login": "other"},
                      {"id": 42, "login": BOT_LOGIN}):
            with self.subTest(actor=actor), self.assertRaisesRegex(ValueError, "run actor"):
                self.decide([reservation(1, issue=88, actor=actor), reservation(2, issue=88)], issue=88)

    def test_jst_date_rollover_and_duplicate_issues(self):
        yesterday = reservation(1, issue=4, created_at="2026-12-13T14:59:59Z")
        rows = [yesterday, reservation(2), reservation(3)]
        self.assertIsNone(self.decide([yesterday], issue=4, created_at="2026-12-13T14:58:00Z"))
        self.assertIsNone(self.decide(rows + [reservation(4, issue=77)], issue=77))
        self.assertEqual(self.decide(rows + [reservation(4)], created_at="2026-12-13T14:58:00Z"),
                         "duplicate incident")
        self.assertEqual(self.decide([reservation(1), reservation(2, issue=1)], issue=1), "duplicate incident")

    def test_prior_connection_and_probe_can_be_in_history(self):
        rows = [reservation(1, "probe", 0), reservation(2, "connect", 0), reservation(3)]
        self.assertIsNone(self.decide(rows))

    def test_older_incident_can_be_diagnosed_once_even_after_a_history_run(self):
        opened = "2026-12-10T15:10:00Z"
        previous = reservation(1, "history", 105, created_at="2026-12-11T15:10:00Z")
        current = reservation(2, issue=105)
        self.assertIsNone(self.decide([previous, current], issue=105, created_at=opened))
        for state in ("failure", "cancelled", "success", "skipped"):
            earlier = reservation(1, issue=105, conclusion=state, created_at="2026-12-11T15:10:00Z")
            self.assertEqual(self.decide([earlier, current], issue=105, created_at=opened), "duplicate incident")

    def test_posted_marker_prevents_inference_even_if_history_is_unavailable(self):
        comment = {"user": {**BOT, "type": "Bot"}, "body": f"診断済み\n\n{MARKER}"}
        ticket = {"state": "open", "created_at": "2026-12-10T15:10:00Z", "comments": 101}
        rows = {"workflow_runs": [reservation(5, issue=105)]}
        read = Mock(side_effect=[rows, ticket, [{"body": "再発"}] * 100, [comment]])
        self.assertEqual(admit(read, REPO, "incident", "105", run_id=505, run_number=5, now=NOW),
                         "already posted")
        self.assertTrue(read.call_args.args[0].endswith("/issues/105/comments?per_page=100&page=2"))

    def recover(self, *, prior=None, extras=(), retry="501", before=None, jobs=None):
        first = reservation(1, issue=105, status="completed", conclusion="failure")
        first.update(prior or {})
        number = len(extras) + 2
        own = reservation(number, issue=105, display_title=f"Issue analysis / incident / 105 / retry {retry}")
        job = {"name": "diagnose", "run_id": 501, "run_attempt": 1, "status": "completed", "conclusion": "success"}
        job.update(before or {})
        responses = {
            RUNS: {"workflow_runs": [own, *extras, first]},
            f"/repos/{REPO}/issues/105": {"state": "open", "created_at": "2026-12-10T15:00:00Z", "comments": 0},
            f"/repos/{REPO}/actions/runs/501/attempts/1/jobs?per_page=100":
                jobs if jobs is not None else {"total_count": 1, "jobs": [job]},
        }
        return admit(responses.__getitem__, REPO, "incident", "105", run_id=500 + number,
                     run_number=number, now=NOW, retry_run_id=retry)

    def test_explicit_recovery_only_if_the_first_dispatch_failed_before_creating_a_writer(self):
        self.assertIsNone(self.recover())
        self.assertIsNone(self.recover(extras=[reservation(2, issue=105, conclusion="skipped")]))
        for changes in ({"run_attempt": 2}, {"path": "other.yml"}, {"status": "queued"},
                        {"conclusion": "success"}, {"conclusion": "cancelled"}, {"actor": OWNER},
                        {"display_title": "Issue analysis / incident / 88"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.recover(prior=changes), "unverified failed hand-off")
        self.assertEqual(self.recover(retry="502"), "unverified failed hand-off")
        for changes in ({"name": "publish / comment"}, {"run_attempt": 2}, {"run_id": 111},
                        {"conclusion": "failure"}, {"status": "in_progress"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.recover(before=changes), "unverified failed hand-off")
        for jobs in ({"total_count": 2, "jobs": [{}]}, {"total_count": 1, "jobs": [{}, {}]},
                     {"total_count": 0, "jobs": []}):
            self.assertEqual(self.recover(jobs=jobs), "unverified failed hand-off")
        with self.assertRaises(KeyError):
            self.recover(jobs={})

    def test_recovery_is_reserved_before_execution_and_cannot_reset_ordinary_admission(self):
        for state in ("queued", "cancelled", "failure", "success"):
            duplicate = reservation(2, display_title="Issue analysis / incident / 105 / retry 501", status=state)
            self.assertEqual(self.recover(extras=[duplicate]), "duplicate recovery")
            self.assertEqual(self.decide([reservation(1, issue=105), duplicate, reservation(3, issue=105)],
                                         issue=105), "duplicate incident")
        with self.assertRaisesRegex(ValueError, "Invalid hand-off recovery"):
            self.recover(retry="501/jobs")

    def test_reject_stale_requests_closed_or_future_incidents(self):
        self.assertEqual(self.decide([reservation(1)], state="closed"), "incident no longer open")
        self.assertEqual(self.decide([reservation(1)], locked=True), "incident locked")
        self.assertEqual(self.decide([reservation(1)], body="<!-- collection-recovered:v1:now -->"),
                         "incident recovered")
        self.assertEqual(self.decide([reservation(1)], created_at="2026-12-13T15:09:02Z"),
                         "issue postdates dispatch")
        stale = reservation(1, created_at="2026-12-12T15:10:00Z")
        self.assertEqual(self.decide([stale]), "stale dispatch")
        future = reservation(1, created_at="2026-12-13T15:11:01Z")
        self.assertEqual(self.decide([future]), "stale dispatch")

    def test_reads_older_pages_for_duplicates_or_until_leaving_the_window(self):
        for prior_issue, result in ((301, "duplicate incident"), (100, None)):
            with self.subTest(prior_issue=prior_issue):
                issue_path = f"/repos/{REPO}/issues/301"
                pages = {
                    RUNS: {"workflow_runs": [reservation(n) for n in range(301, 201, -1)]},
                    RUNS + "&page=2": {"workflow_runs": [reservation(n) for n in range(201, 101, -1)]},
                    RUNS + "&page=3": {"workflow_runs": [
                        reservation(101),
                        reservation(100, issue=prior_issue, conclusion="failure"),
                    ] + [reservation(n, created_at="2026-12-12T15:09:59Z") for n in range(99, 1, -1)]},
                    issue_path: {"state": "open", "comments": 0, "created_at": "2026-12-13T15:05:00Z"},
                }
                read = Mock(side_effect=pages.__getitem__)
                self.assertEqual(admit(read, REPO, "incident", "301", run_id=801, run_number=301, now=NOW),
                                 result)
                self.assertEqual([call.args[0] for call in read.call_args_list],
                                 [RUNS, issue_path, RUNS + "&page=2", RUNS + "&page=3"])

    def test_own_run_may_also_be_on_a_later_page(self):
        pages = {
            RUNS: {"workflow_runs": [reservation(n) for n in range(101, 1, -1)]},
            RUNS + "&page=2": {"workflow_runs": [reservation(1, "probe", 0)]},
        }
        read = Mock(side_effect=pages.__getitem__)
        self.assertIsNone(admit(read, REPO, "probe", "0", run_id=501, run_number=1, now=NOW))
        self.assertEqual(read.call_count, 2)

    @patch("issue_analysis_admission.time.sleep")
    def test_page_overlap_or_missing_predecessor_cannot_authorize(self, sleep):
        for number, message in ((2, "Ambiguous"), (0, "Incomplete")):
            with self.subTest(number=number):
                pages = {
                    RUNS: {"workflow_runs": [reservation(n) for n in range(101, 1, -1)]},
                    RUNS + "&page=2": {"workflow_runs": [reservation(number)] if number else []},
                }
                pages[RUNS]["workflow_runs"][0] = reservation(101, "probe", 0)
                with self.assertRaisesRegex(ValueError, message):
                    admit(Mock(side_effect=pages.__getitem__), REPO, "probe", "0",
                          run_id=601, run_number=101, now=NOW)

    def test_out_of_order_run_timestamp_cannot_authorize(self):
        rows = [reservation(1, created_at="2026-12-13T15:09:01Z"), reservation(2)]
        with self.assertRaisesRegex(ValueError, "chronology"):
            self.decide(rows)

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
                     {"head_branch": "fork"}, {"display_title": "other"}, {"actor": OWNER}, {"actor": None}]
        for changes in malformed:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.decide([reservation(1, **changes)])
        for rows in [[reservation(3), reservation(3)],
                     [reservation(1), reservation(2, display_title="other"), reservation(3)]]:
            with self.assertRaises(ValueError):
                self.decide(rows, number=3)
        missing = Mock(side_effect=[{"workflow_runs": [reservation(1), reservation(3)]},
                                    {"state": "open", "comments": 0, "created_at": "2026-12-13T15:05:00Z"}] * 6)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            admit(missing, REPO, "incident", "3", run_id=503, run_number=3, now=NOW)
        self.assertEqual(sleep.call_count, 5)
        with self.assertRaises(TimeoutError):
            admit(Mock(side_effect=TimeoutError), REPO, "incident", "1", run_id=501,
                  run_number=1, now=NOW)


if __name__ == "__main__":
    unittest.main()
