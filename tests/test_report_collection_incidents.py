from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import report_collection_incidents as reporter
from collection_failure_signals import WORKFLOWS


REPO = "example/urban-ledger"
RUN = {"event": "schedule", "head_repository": {"full_name": REPO}, "head_branch": "main",
       "status": "completed", "conclusion": "failure", "run_attempt": 2, "id": 43,
       "path": ".github/workflows/check-data-updates.yml"}
BASE = f"/repos/{REPO}/actions/runs/43/attempts/2"


def job(number, source, conclusion="failure"):
    return {"id": number, "name": f"development-projects / collect ({source})", "conclusion": conclusion,
            "steps": [{"name": "Collect changed notices and submit them for review", "conclusion": conclusion}]}


class FakeGitHub:
    def __init__(self, run=None, jobs=None):
        self.run = RUN if run is None else run
        self.jobs = [job(8, "tokyo-eia")] if jobs is None else jobs
        self.log_for = Mock(return_value="")
        self.calls = []

    def __call__(self, method, path, *, payload=None):
        self.calls.append((method, path))
        if method == "GET" and path == BASE:
            return self.run
        if method == "GET" and path.startswith(BASE + "/jobs?"):
            page = int(path.rsplit("=", 1)[1])
            return {"jobs": self.jobs[(page - 1)*100:page*100]}
        if method == "GET" and path.startswith(f"/repos/{REPO}/issues?"):
            return []
        if method == "POST" and path == f"/repos/{REPO}/issues":
            return {"number": 87}
        raise AssertionError((method, path))


def report(api, dry_run=False):
    return reporter.report(api, REPO, "main", "43", "2", dry_run=dry_run)


class CollectionIncidentReporting(unittest.TestCase):
    @patch.dict(reporter.os.environ, GITHUB_EVENT_NAME="schedule", GITHUB_RUN_ATTEMPT="1",
                GITHUB_WORKFLOW_REF=f"{REPO}/{RUN['path']}@refs/heads/main")
    def test_recovery_audit_only_replays_completed_scheduler_failures(self):
        api = FakeGitHub()
        bot = {**RUN, "event": "workflow_dispatch", "run_number": 5, "run_attempt": 1,
               "display_title": "Scheduler 24/0m", "actor": {"login": "github-actions[bot]", "id": 41898282}}
        excluded = [{"conclusion": "success"}, {"conclusion": "cancelled"}, {"run_attempt": 2},
                    {"head_branch": "other"}, {"head_repository": None}, {"status": "waiting"},
                    {"event": "schedule"}, {"actor": {"login": "operator"}}, {"display_title": "Manual check (all)"},
                    {"display_title": "Scheduler 24/9m"}, {"path": ".github/workflows/another.yml"}]
        rows = [bot, *({**bot, "id": 100 + i, **entry} for i, entry in enumerate(excluded))]
        with patch.object(reporter, "run_history", return_value=rows), patch.object(
                reporter, "report", return_value=["incident"]) as replay:
            self.assertEqual(reporter.audit_scheduler_failures(api, REPO, "main"), ["incident"])
            replay.assert_called_once_with(api, REPO, "main", 43, 1, dry_run=False)
            for change in ({"GITHUB_EVENT_NAME": "workflow_dispatch"}, {"GITHUB_RUN_ATTEMPT": "2"},
                           {"GITHUB_WORKFLOW_REF": f"{REPO}/{RUN['path']}@refs/heads/topic"}):
                with patch.dict(reporter.os.environ, change), self.assertRaises(ValueError):
                    reporter.audit_scheduler_failures(api, REPO, "main")
            self.assertEqual(replay.call_count, 1)

        with patch.object(reporter, "run_history", return_value=[bot, {**bot, "run_number": 6, "id": 44}]), \
                patch.object(reporter, "report", side_effect=[URLError("unavailable"), []]) as replay:
            with self.assertRaisesRegex(RuntimeError, "runs 43"):
                reporter.audit_scheduler_failures(api, REPO, "main")
            self.assertEqual(replay.call_count, 2)
            replay.assert_called_with(api, REPO, "main", 44, 1, dry_run=False)

    def test_dispatch_with_a_real_candidate_has_no_writes(self):
        api = FakeGitHub()
        self.assertIn("would open", report(api, True)[0])
        self.assertTrue(all(method == "GET" for method, _ in api.calls))

    def test_two_matrix_failures_and_successful_sibling(self):
        api = FakeGitHub(jobs=[job(8, "tokyo-eia"), job(9, "aichi-eia"), job(10, "yokohama-eia", "success")])
        self.assertEqual(len(report(api)), 2)
        self.assertEqual(api.log_for.call_count, 2)
        self.assertEqual(sum(method == "POST" for method, _ in api.calls), 2)

    def test_report_other_sources_even_when_an_issue_write_is_ambiguous(self):
        api = FakeGitHub(jobs=[job(8, "tokyo-eia"), job(9, "aichi-eia")])
        with patch.object(reporter, "upsert_issue", side_effect=[URLError("lost"), {"number": 9}]) as upsert:
            with self.assertRaisesRegex(RuntimeError, "tokyo-eia"):
                report(api)
        self.assertEqual(upsert.call_count, 2)

    def test_first_and_repeat_timeout(self):
        for repeated in (False, True):
            with self.subTest(repeated=repeated):
                api = FakeGitHub(jobs=[job(8, "tokyo-eia", "timed_out")])
                with patch.object(reporter, "previous_matches", return_value=repeated):
                    report(api)
                self.assertEqual(any(method == "POST" for method, _ in api.calls), repeated)

    def test_fork_nondefault_pr_and_unmonitored_workflows_are_ineligible(self):
        for overrides in [{"head_repository": {"full_name": "other/fork"}}, {"head_repository": None},
                          {"head_branch": "elsewhere"}, {"event": "pull_request"}, {"run_attempt": 3},
                          {"path": ".github/workflows/report-collection-incidents.yml"},
                          {"path": ".github/workflows/verify-public-data.yml"}]:
            with self.subTest(overrides=overrides):
                api = FakeGitHub({**RUN, **overrides})
                with self.assertRaises(ValueError):
                    report(api)
                self.assertEqual(api.calls, [("GET", BASE)])

    def test_success_cancel_and_pagination(self):
        for conclusion in ["success", "cancelled", "skipped"]:
            api = FakeGitHub({**RUN, "conclusion": conclusion})
            self.assertEqual(report(api), [])
            self.assertEqual(api.calls, [("GET", BASE)])
        skipped = [job(i, "tokyo-eia", "skipped") for i in range(1, 101)]
        self.assertEqual(len(report(FakeGitHub(jobs=[*skipped, job(101, "aichi-eia")]))), 1)

    def test_observer_watches_real_top_level_workflows(self):
        folder = SCRIPTS.parent / ".github" / "workflows"
        config = (folder / "report-collection-incidents.yml").read_text()
        for workflow in WORKFLOWS:
            name = (folder / workflow).read_text().splitlines()[0].removeprefix("name: ")
            self.assertIn(f"      - {name}\n", config)
        self.assertIn("queue: max", config)


if __name__ == "__main__":
    unittest.main()
