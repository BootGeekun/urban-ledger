"""Exercise the consecutive collection attempt policy with fake Actions history."""

import sys
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from collection_failure_history import previous_matches
from collection_failure_signals import COMPARE, REGULAR, RETAIL, classify_failure, failed_jobs

REPO = "owner/ledger"
ACTIONS = f"/repos/{REPO}/actions"
RUNS = f"{ACTIONS}/runs"
HTTP_503 = "Traceback (most recent call last):\nurllib.error.HTTPError: HTTP Error 503: Unavailable\n"
HTTP_429 = "Traceback (most recent call last):\nurllib.error.HTTPError: HTTP Error 429: Too Many Requests\n"


def timestamp(day, hour=0):
    return f"2026-12-{day:02d}T{hour:02d}:00:00Z"


def run(run_id, day, conclusion="failure", *, workflow=REGULAR, attempt=1, start_hour=0, end_hour=3):
    return {
        "id": run_id, "run_attempt": attempt, "head_branch": "main", "event": "schedule",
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
            start, end = query["created"][0].split("..")
            return {"workflow_runs": [
                row for row in self.runs.values()
                if row["path"].endswith(f"/{workflow}") and start <= row["created_at"] <= end
            ]}
        run_id, _, attempt, *rest = url.path.removeprefix(f"{RUNS}/").split("/")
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

    def matches(self):
        return previous_matches(self.api, REPO, self.current, self.current_job, self.current_failure,
                                self.cause, "main", self.api.log_for)

    def test_first_failure_avoids_successful_job_history_reads(self):
        self.api.add(run(40, 15, "success"), job(400, 15, "success"))
        self.assertFalse(self.matches())
        self.assertEqual(self.api.reads, [f"{ACTIONS}/workflows/{workflow}/runs" for workflow in (REGULAR, RETAIL)])
        self.assertEqual(self.api.log_reads, [])

    def test_previous_failure_can_be_from_another_workflow_and_manual(self):
        self.api.add({**run(40, 15, workflow=RETAIL), "event": "workflow_dispatch"},
                     job(400, 15, name="update / check"))
        self.assertTrue(self.matches())
        self.assertEqual(self.api.log_reads, [400])

    def test_latest_meaningful_success_resets_failure_streak(self):
        self.api.add(run(30, 13), job(300, 13))
        self.api.add(run(40, 15, "success"), job(400, 15, "success"))
        self.assertFalse(self.matches())

    def test_success_in_failed_matrix_run_resets_failure_streak(self):
        self.api.add(run(30, 13), job(300, 13))
        self.api.add(run(40, 15), job(400, 15, "success"),
                     job(401, 15, name="check (land-prices) / check"))
        self.assertFalse(self.matches())

    def test_gated_success_cancelled_run_and_other_source_are_ignored(self):
        self.api.add(run(30, 12), job(300, 12))
        self.api.add(run(40, 13, "success"), job(400, 13, "success", step_conclusion="skipped"))
        self.api.add(run(41, 14, "cancelled"), job(410, 14, "success"))
        self.api.add(run(42, 15), job(420, 15, name="check (land-prices) / check"))
        self.assertTrue(self.matches())
        self.assertEqual(self.api.log_reads, [300])

    def test_different_cause_or_step_breaks_failure_streak(self):
        self.api.add(run(30, 13), job(300, 13))
        self.api.add(run(40, 15), job(400, 15))
        self.api.logs[400] = HTTP_429
        self.assertFalse(self.matches())
        self.api.logs[400] = HTTP_503
        self.api.add(run(40, 15), job(400, 15, step="Set up job"))
        self.assertFalse(self.matches())

    def test_previous_rerun_attempt_is_distinct_and_future_rerun_is_ignored(self):
        self.current = run(50, 16, attempt=2)
        self.api.add(run(50, 14), job(501, 14))
        self.api.add(self.current, self.current_job)
        self.api.add(run(50, 17, "success", attempt=3), job(503, 17, "success"))
        self.assertTrue(self.matches())
        self.assertEqual(self.api.log_reads, [501])
        self.assertIn(f"{RUNS}/50/attempts/1/jobs", self.api.reads)
        self.assertNotIn(f"{RUNS}/50/attempts/2/jobs", self.api.reads)
        self.assertNotIn(f"{RUNS}/50/attempts/3/jobs", self.api.reads)

    def test_overlap_and_old_failure_do_not_count(self):
        self.api.add(run(20, 1), job(200, 1))
        self.api.add(run(40, 16, start_hour=0, end_hour=3), job(400, 16, start_hour=0, end_hour=2))
        self.assertFalse(self.matches())
        self.assertEqual(self.api.log_reads, [])
        self.assertNotIn(f"{RUNS}/20/attempts/1/jobs", self.api.reads)

    def test_other_repo_or_event_cannot_confirm_a_failure(self):
        self.api.add({**run(30, 13), "head_repository": {"full_name": "other/ledger"}}, job(300, 13))
        self.api.add({**run(40, 15), "event": "pull_request"}, job(400, 15))
        self.assertFalse(self.matches())
        self.assertEqual(self.api.log_reads, [])

    def test_job_timeout_can_be_confirmed_without_reading_logs(self):
        self.current_job = job(500, 16, "timed_out")
        self.current_failure = failed_jobs(REGULAR, [self.current_job], "failure")[0]
        self.cause = classify_failure(self.current_failure)
        self.api.add(run(40, 15, "timed_out"), job(400, 15, "timed_out"))
        self.assertTrue(self.matches())
        self.assertEqual(self.api.log_reads, [])

    def test_later_unrelated_matrix_job_does_not_shift_order(self):
        self.api.add(run(30, 15, end_hour=8), job(300, 15, start_hour=0, end_hour=1))
        self.api.add(run(40, 15, "success", end_hour=4), job(400, 15, "success", start_hour=2, end_hour=3))
        self.assertFalse(self.matches())


if __name__ == "__main__":
    unittest.main()
