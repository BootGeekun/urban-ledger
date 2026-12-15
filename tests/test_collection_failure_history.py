"""Exercise the consecutive collection attempt policy with fake Actions history."""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from collection_failure_history import RECORD_STEPS, RetryHistoryUnavailable, later_success, previous_matches
from collection_failure_signals import CENSUS, COMPARE, REGULAR, RETAIL, REVIEW, classify_failure, failed_jobs
from collection_retry import Retry

REPO = "owner/ledger"
ACTIONS = f"/repos/{REPO}/actions"
RUNS = f"{ACTIONS}/runs"
HTTP_503 = "Traceback (most recent call last):\nurllib.error.HTTPError: HTTP Error 503: Unavailable\n"
HTTP_429 = "Traceback (most recent call last):\nurllib.error.HTTPError: HTTP Error 429: Too Many Requests\n"
HTTP_403 = "Traceback (most recent call last):\nurllib.error.HTTPError: HTTP Error 403: Forbidden\n"
INVALID = "Traceback (most recent call last):\nValueError: Invalid source\n"


def timestamp(day, hour=0, minute=0):
    when = datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(days=day - 1, hours=hour, minutes=minute)
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def run(run_id, day, conclusion="failure", *, workflow=REGULAR, attempt=1, start_hour=0, end_hour=3):
    return {
        "id": run_id, "run_attempt": attempt, "head_branch": "main", "event": "schedule",
        "head_repository": {"full_name": REPO},
        "path": f".github/workflows/{workflow}", "conclusion": conclusion,
        "created_at": timestamp(day), "run_started_at": timestamp(day, start_hour),
        "updated_at": timestamp(day, end_hour),
    }


def job(job_id, day, conclusion="failure", *, name="check (retail-rent) / check",
        step=COMPARE, step_conclusion=None, start_hour=1, end_hour=2):
    return {
        "id": job_id, "name": name, "conclusion": conclusion,
        "started_at": timestamp(day, start_hour), "completed_at": timestamp(day, end_hour),
        "steps": [{"name": step, "conclusion": step_conclusion or conclusion}],
    }


class FakeActions:
    def __init__(self):
        self.runs = {}
        self.attempts = {}
        self.jobs = {}
        self.reads = []
        self.logs = {}
        self.log_reads = []

    def add(self, record, *jobs):
        run_id = record["id"]
        attempt = record["run_attempt"]
        self.attempts[run_id, attempt] = record
        if self.runs.get(run_id, {}).get("run_attempt", 0) < attempt:
            self.runs[run_id] = record
        self.jobs[run_id, attempt] = jobs

    def __call__(self, method, endpoint):
        assert method == "GET"
        url = urlsplit(endpoint)
        self.reads.append(url.path)
        query = parse_qs(url.query)
        if url.path.startswith(f"{ACTIONS}/workflows/"):
            workflow = url.path.split("/")[-2]
            assert query["branch"] == ["main"]
            created = query["created"][0]
            start, end = (created[2:], "9999") if created.startswith(">=") else created.split("..")
            return {"workflow_runs": [
                row for row in self.runs.values()
                if row["path"].endswith(f"/{workflow}") and start <= row["created_at"] <= end
            ]}
        parts = url.path.removeprefix(f"{RUNS}/").split("/")
        if len(parts) == 1:
            return self.runs[int(parts[0])]
        run_id, _, attempt, *rest = parts
        key = int(run_id), int(attempt)
        if rest == ["jobs"]:
            return {"jobs": self.jobs[key]}
        return self.attempts[key]

    def log_for(self, job_id):
        self.log_reads.append(job_id)
        return self.logs.get(job_id, HTTP_503)


class CollectionFailureHistoryTest(unittest.TestCase):
    def setUp(self):
        self.api = FakeActions()
        self.current = run(50, 16)
        self.current_job = job(500, 16)
        self.current_failure = failed_jobs(REGULAR, [self.current_job], "failure")[0]
        self.cause = classify_failure(self.current_failure, HTTP_503)
        self.api.add(self.current, self.current_job)

    def matches(self, *, read_retry=None):
        return previous_matches(self.api, REPO, self.current, self.current_job, self.current_failure,
                                self.cause, "main", self.api.log_for, read_retry=read_retry)

    def add_retries(self, *days, workflow=REGULAR, name="check (retail-rent) / check"):
        for index, day in enumerate(days, 1):
            self.api.add(run(index, day, workflow=workflow), job(index, day, name=name))

    def test_first_failure_avoids_successful_job_history_reads(self):
        self.api.add(run(40, 15, "success"), job(400, 15, "success"))
        self.assertFalse(self.matches())
        self.assertEqual(self.api.reads, [f"{ACTIONS}/workflows/{workflow}/runs" for workflow in (REGULAR, RETAIL)])
        self.assertEqual(self.api.log_reads, [])

    def test_fourth_failure_can_include_other_workflow_manual_attempt_and_mixed_causes(self):
        self.add_retries(7, 10)
        self.api.logs[2] = HTTP_429
        self.api.add({**run(40, 15, workflow=RETAIL), "event": "workflow_dispatch"},
                     job(400, 15, "timed_out", name="update / check"))
        self.assertTrue(self.matches())
        self.assertEqual(self.api.log_reads, [2, 1])

    def test_first_three_failures_never_open_an_issue(self):
        self.assertFalse(self.matches())
        self.add_retries(7)
        self.assertFalse(self.matches())
        self.add_retries(7, 10)
        self.assertFalse(self.matches())

    def test_latest_meaningful_success_resets_failure_streak(self):
        self.add_retries(7, 10, 13)
        self.api.add(run(40, 15, "success"), job(400, 15, "success"))
        self.assertFalse(self.matches())

    def test_success_in_failed_matrix_run_resets_failure_streak(self):
        self.add_retries(7, 10, 13)
        self.api.add(run(40, 15), job(400, 15, "success"),
                     job(401, 15, name="check (land-prices) / check"))
        self.assertFalse(self.matches())
        self.assertNotIn(f"{RUNS}/3/attempts/1/jobs", self.api.reads)

    def test_gated_success_cancelled_run_and_other_source_are_ignored(self):
        self.add_retries(5, 8, 12)
        self.api.add(run(40, 13, "success"), job(400, 13, "success", step_conclusion="skipped"))
        self.api.add(run(41, 14, "cancelled"), job(410, 14, "success"))
        self.api.add(run(42, 15), job(420, 15, name="check (land-prices) / check"))
        self.assertTrue(self.matches())
        self.assertEqual(self.api.log_reads, [3, 2, 1])

    def test_permanent_failure_at_a_different_step_resets_the_streak(self):
        self.add_retries(7, 10, 13)
        self.api.add(run(40, 15), job(400, 15, step="Set up job"))
        self.api.logs[400] = HTTP_429
        self.assertTrue(self.matches())
        self.api.logs[400] = INVALID
        self.assertFalse(self.matches())

    def test_retryable_failure_at_a_different_step_does_not_count(self):
        self.add_retries(7, 10)
        self.api.add(run(40, 15), job(400, 15, step="Set up job"))
        self.assertFalse(self.matches())

    def test_previous_rerun_attempt_is_distinct_and_future_rerun_is_ignored(self):
        self.add_retries(7, 10)
        self.current = {**run(50, 16, attempt=2), "created_at": timestamp(14)}
        self.api.add(run(50, 14), job(501, 14))
        self.api.add(self.current, self.current_job)
        self.api.add({**run(50, 17, "success", attempt=3), "created_at": timestamp(14)},
                     job(503, 17, "success"))
        self.assertTrue(self.matches())
        self.assertEqual(self.api.log_reads, [501, 2, 1])
        self.assertIn(f"{RUNS}/50/attempts/1/jobs", self.api.reads)
        self.assertNotIn(f"{RUNS}/50/attempts/2/jobs", self.api.reads)
        self.assertNotIn(f"{RUNS}/50/attempts/3/jobs", self.api.reads)

    def test_overlap_and_old_failure_do_not_count(self):
        self.add_retries(7, 10)
        self.api.add(run(20, -25), job(200, -25))
        self.api.add(run(40, 16, start_hour=0, end_hour=3), job(400, 16, start_hour=0, end_hour=2))
        self.assertFalse(self.matches())
        self.assertEqual(self.api.log_reads, [2, 1])
        self.assertNotIn(f"{RUNS}/20/attempts/1/jobs", self.api.reads)

    def test_other_repo_event_or_branch_cannot_confirm_a_failure(self):
        self.add_retries(7, 10)
        self.api.add({**run(30, 13), "head_repository": {"full_name": "other/ledger"}}, job(300, 13))
        self.api.add({**run(40, 15), "event": "pull_request"}, job(400, 15))
        self.api.add({**run(41, 15), "head_branch": "other"}, job(410, 15))
        self.assertFalse(self.matches())
        self.assertEqual(self.api.log_reads, [2, 1])

    def test_job_timeout_can_be_confirmed_without_reading_logs(self):
        self.current_job = job(500, 16, "timed_out")
        self.current_failure = failed_jobs(REGULAR, [self.current_job], "failure")[0]
        self.cause = classify_failure(self.current_failure)
        self.api.add(run(20, 7, "timed_out"), job(200, 7, "timed_out"))
        self.api.add(run(30, 10, "timed_out"), job(300, 10, "timed_out"))
        self.api.add(run(40, 15, "timed_out"), job(400, 15, "timed_out"))
        self.assertTrue(self.matches())
        self.assertEqual(self.api.log_reads, [])

    def test_later_unrelated_matrix_job_does_not_shift_order(self):
        self.add_retries(7, 10)
        self.api.add(run(30, 15, end_hour=8), job(300, 15, start_hour=0, end_hour=1))
        self.api.add(run(40, 15, "success", end_hour=4), job(400, 15, "success", start_hour=2, end_hour=3))
        self.assertFalse(self.matches())

    def test_census_uses_four_weekly_checks(self):
        self.current = run(50, 16, workflow=CENSUS)
        self.current_job = job(500, 16, name="check / check")
        self.current_failure = failed_jobs(CENSUS, [self.current_job], "failure")[0]
        self.api.add(self.current, self.current_job)
        self.add_retries(-5, 2, 9, workflow=CENSUS, name="check / check")
        self.assertTrue(self.matches())
        self.assertEqual(self.api.log_reads, [3, 2, 1])

    def test_manual_attempt_inside_cooldown_does_not_count(self):
        self.add_retries(12, 15)
        self.api.add({**run(40, 15, start_hour=2, end_hour=4), "event": "workflow_dispatch"},
                     job(400, 15, start_hour=3, end_hour=4))
        self.assertFalse(self.matches())

    def test_ignored_manual_attempt_does_not_push_back_the_retry(self):
        self.add_retries(7, 10, 15)
        self.api.add({**run(40, 15, start_hour=2, end_hour=4), "event": "workflow_dispatch"},
                     job(400, 15, start_hour=3, end_hour=4))
        self.current_job = {**self.current_job, "started_at": timestamp(15, 15, 13)}
        self.assertTrue(self.matches())

    def test_fourth_and_later_only_count_at_their_due_times(self):
        self.add_retries(7, 10, 15)
        self.current_job = {**self.current_job, "started_at": timestamp(15, 15, 12)}
        self.assertFalse(self.matches())
        self.current_job["started_at"] = timestamp(15, 15, 13)
        self.assertTrue(self.matches())
        self.api.add(run(40, 15, start_hour=16, end_hour=18), job(400, 15, start_hour=16, end_hour=17))
        self.current_job["started_at"] = timestamp(16, 17, 12)
        self.assertFalse(self.matches())
        self.current_job["started_at"] = timestamp(16, 17, 13)
        self.assertTrue(self.matches())

    def test_403_counts_in_the_same_sequence_and_uses_its_longer_cooldown(self):
        self.add_retries(7, 10, 15)
        self.api.logs[3] = HTTP_403
        self.current_job = {**self.current_job, "started_at": timestamp(16, 2, 12)}
        self.assertFalse(self.matches())
        self.current_job["started_at"] = timestamp(16, 2, 13)
        self.assertTrue(self.matches())

    def test_denied_hold_does_not_report_manual_repeats(self):
        self.add_retries(5, 7, 9, 12)
        for occurrence in range(1, 5):
            self.api.logs[occurrence] = HTTP_403
        self.assertFalse(self.matches())

    def test_fourth_denial_opens_an_issue(self):
        self.add_retries(5, 7, 9)
        for occurrence in range(1, 4):
            self.api.logs[occurrence] = HTTP_403
        self.cause = classify_failure(self.current_failure, HTTP_403)
        self.assertTrue(self.matches())

    def test_an_attempt_cannot_supply_two_counted_failures(self):
        self.add_retries(7)
        self.api.add(run(40, 12, end_hour=20), job(400, 12), job(401, 12, start_hour=17, end_hour=18))
        self.assertFalse(self.matches())

    def test_historical_overlap_cannot_supply_two_counted_failures(self):
        self.add_retries(7)
        self.api.add(run(30, 12, end_hour=4), job(300, 12, start_hour=1, end_hour=3))
        self.api.add(run(40, 12, end_hour=18), job(400, 12, start_hour=2, end_hour=17))
        self.assertFalse(self.matches())

    def test_history_reuses_exact_retry_after_instead_of_the_default_delay(self):
        self.add_retries(7, 10, 13)
        self.api.logs[1] = HTTP_429
        failed = int(datetime.fromisoformat(timestamp(7, 2)).timestamp())
        due = int(datetime.fromisoformat(timestamp(17, 2)).timestamp())
        first = Retry("check", 429, 1, failed, failed, due)

        self.assertTrue(self.matches())
        self.assertFalse(self.matches(read_retry=lambda url, candidate, *_: first if candidate.job_id == 1 else None))

    def test_exact_checkpoint_can_establish_a_fourth_failure_after_older_markers_expire(self):
        self.add_retries(13)
        failed = int(datetime.fromisoformat(timestamp(13, 2)).timestamp())
        third = Retry("check", 429, 3, failed - 60000, failed, failed + 86400)
        self.assertFalse(self.matches())
        self.assertTrue(self.matches(read_retry=lambda *_: third))

    def test_missing_modern_record_prevents_using_legacy_timing_to_claim_fourth_failure(self):
        self.add_retries(7, 10, 13)
        first_job, = self.api.jobs[1, 1]
        first_job["steps"].append({"name": RECORD_STEPS["check"], "conclusion": "success"})
        self.api.logs[1] = HTTP_429
        with self.assertRaisesRegex(RetryHistoryUnavailable, "historical retry timing is unavailable"):
            self.matches()

        failed = int(datetime.fromisoformat(timestamp(13, 2)).timestamp())
        third = Retry("check", 429, 3, failed - 60000, failed, failed + 86400)
        self.assertTrue(self.matches(read_retry=lambda url, candidate, *_: third if candidate.job_id == 3 else None))


class LaterSuccessTest(unittest.TestCase):
    def setUp(self):
        self.api = FakeActions()
        self.current = run(50, 16)
        self.current_job = job(500, 16)
        self.api.add(self.current, self.current_job)

    def recovered(self):
        failed, = failed_jobs(REGULAR, [self.current_job], "failure")
        with patch("collection_failure_history.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 12, 20, tzinfo=timezone.utc)
            return later_success(self.api, REPO, self.current, self.current_job, failed, "main")

    def test_same_source_success_in_another_workflow_needs_no_logs(self):
        self.api.add(run(40, 15, "success"), job(400, 15, "success"))
        self.api.add(run(60, 17, "failure", workflow=RETAIL), job(600, 17, "success", name="update / check"))
        self.assertTrue(self.recovered())
        self.assertEqual(self.api.log_reads, [])
        self.assertNotIn(f"{RUNS}/40/attempts/1/jobs", self.api.reads)

    def test_confirmed_overlapping_step_counts_while_its_matrix_run_is_still_active(self):
        overlapping = job(400, 16, "success", start_hour=1, end_hour=4)
        overlapping["steps"][0]["started_at"] = timestamp(16, 3)
        self.api.add(run(40, 16, None), overlapping)
        self.assertTrue(self.recovered())
        overlapping["steps"][0]["started_at"] = timestamp(16, 1, 30)
        self.assertFalse(self.recovered())

    def test_later_rerun_is_found_even_if_it_is_not_latest_and_was_created_before_the_window(self):
        original = timestamp(-30)
        self.current = {**self.current, "created_at": original}
        self.api.add({**run(50, 17, "success", attempt=2), "created_at": original}, job(502, 17, "success"))
        self.api.add({**run(50, 18, "failure", attempt=3), "created_at": original}, job(503, 18))
        self.assertTrue(self.recovered())
        self.assertEqual(self.api.reads, [f"{RUNS}/50", f"{RUNS}/50/attempts/3/jobs", f"{RUNS}/50/attempts/2",
                                          f"{RUNS}/50/attempts/2/jobs"])

    def test_no_later_rerun_needs_only_the_relevant_workflow_lists(self):
        self.assertFalse(self.recovered())
        self.assertEqual(self.api.reads, [f"{ACTIONS}/workflows/{workflow}/runs" for workflow in (REGULAR, RETAIL)])

    def test_skips_other_sources_and_untrusted_runs_are_not_recovery(self):
        self.api.add(run(60, 17, "success"), job(600, 17, "success", step_conclusion="skipped"))
        self.api.add(run(61, 17, "success"), job(610, 17, "success", name="check (land-prices) / check"))
        self.api.add(run(62, 17, "cancelled"), job(620, 17, "success"))
        for run_id, override in ((63, {"head_branch": "elsewhere"}), (64, {"event": "pull_request"}),
                                 (65, {"head_repository": {"full_name": "fork/ledger"}})):
            self.api.add({**run(run_id, 17, "success"), **override}, job(run_id * 10, 17, "success"))
        self.assertFalse(self.recovered())
        for run_id in range(62, 66):
            self.assertNotIn(f"{RUNS}/{run_id}/attempts/1/jobs", self.api.reads)

    def test_publication_without_a_revision_check_does_not_prove_recovery(self):
        name = "check (retail-rent) / review"
        recheck = "Confirm the source revision before rerunning an older review"
        self.current_job = job(500, 16, name=name, step=recheck)
        later_job = job(600, 17, "success", name=name, step=REVIEW)
        later_job["steps"].insert(0, {"name": recheck, "conclusion": "skipped"})
        self.api.add(run(60, 17, "success"), later_job)
        self.assertFalse(self.recovered())
        later_job["steps"][0]["conclusion"] = "success"
        self.assertTrue(self.recovered())


if __name__ == "__main__":
    unittest.main()
