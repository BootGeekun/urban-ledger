from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import report_collection_incidents as reporter
from collection_failure_signals import COMPARE, CONFIRM, OBSERVER, REVIEW, WORKFLOWS
from collection_retry import Retry


REPO = "example/urban-ledger"
ACTIONS = f"/repos/{REPO}/actions"
ISSUES = f"/repos/{REPO}/issues"
RUN = {"event": "schedule", "head_repository": {"full_name": REPO}, "head_branch": "main",
       "status": "completed", "conclusion": "failure", "run_attempt": 2, "id": 43,
       "created_at": "2026-12-10T06:00:00Z",
       "updated_at": "2026-12-10T08:00:00Z",
       "path": ".github/workflows/check-data-updates.yml"}
BASE = f"{ACTIONS}/runs/43/attempts/2"
PERMANENT_LOG = "Traceback (most recent call last):\nValueError: Invalid source format\n"


def job(number, source, conclusion="failure"):
    return {"id": number, "name": f"development-projects / collect ({source})", "conclusion": conclusion,
            "started_at": "2026-12-10T07:00:00Z", "completed_at": "2026-12-10T07:30:00Z",
            "steps": [{"name": OBSERVER, "conclusion": conclusion}]}


def marker(stage, count, *, early=False):
    failed = 1796886000
    return Retry(stage, 503, count, failed, failed, failed + 87180, early=early).encode()


class FakeGitHub:
    def __init__(self, run=None, jobs=None):
        self.run = RUN if run is None else run
        self.jobs = [job(8, "tokyo-eia")] if jobs is None else jobs
        self.log_for = Mock(return_value=PERMANENT_LOG)
        self.calls = []
        self.caches = []
        self.issues = []

    def __call__(self, method, path, *, payload=None):
        self.calls.append((method, path))
        url = urlsplit(path)
        query = parse_qs(url.query)
        base = f"{ACTIONS}/runs/{self.run['id']}/attempts/{self.run['run_attempt']}"
        if method == "GET" and path in {BASE, base, f"{ACTIONS}/runs/{self.run['id']}"}:
            return self.run
        if method == "GET" and url.path == base + "/jobs":
            page = int(query["page"][0])
            return {"jobs": self.jobs[(page - 1)*100:page*100]}
        if method == "GET" and url.path.startswith(f"{ACTIONS}/workflows/"):
            return {"workflow_runs": []}
        if method == "GET" and url.path == f"{ACTIONS}/caches":
            key, = query["key"]
            ref, = query["ref"]
            return {"actions_caches": [entry for entry in self.caches if entry["ref"] == ref
                                       and entry["key"].startswith(key)]}
        if method == "GET" and url.path == ISSUES:
            return [issue for issue in self.issues if query["state"] == ["all"] or issue["state"] == "open"]
        if method == "POST" and path == ISSUES:
            issue = {**payload, "number": 87 + len(self.issues), "state": "open", "comments": 0,
                     "user": {"login": reporter.BOT_LOGIN, "id": reporter.BOT_ID, "type": "Bot"}}
            self.issues.append(issue)
            return issue
        if method in {"GET", "PATCH"} and url.path.startswith(f"{ISSUES}/"):
            issue = self.issues[int(url.path.rsplit("/", 1)[1]) - 87]
            if method == "PATCH":
                issue.update(payload)
            return issue
        raise AssertionError((method, path))


def report(api, dry_run=False):
    return reporter.report(api, REPO, "main", "43", "2", dry_run=dry_run)


class CollectionIncidentReporting(unittest.TestCase):
    @patch.dict(reporter.os.environ, GITHUB_EVENT_NAME="schedule", GITHUB_RUN_ATTEMPT="1",
                GITHUB_WORKFLOW_REF=f"{REPO}/{RUN['path']}@refs/heads/main")
    def test_audit_replays_failures_and_actual_recovery_batches_but_not_successful_timers(self):
        api = FakeGitHub()
        bot = {**RUN, "event": "workflow_dispatch", "run_number": 5, "run_attempt": 1,
               "display_title": "Scheduler 24/0m", "actor": {"login": "github-actions[bot]", "id": 41898282}}
        success = {**bot, "id": 45, "run_number": 6, "conclusion": "success"}
        excluded = [{"conclusion": "success", "display_title": "Scheduler 24/73m"}, {"conclusion": "cancelled"}, {"run_attempt": 2},
                    {"head_branch": "other"}, {"head_repository": None}, {"status": "waiting"},
                    {"event": "schedule"}, {"actor": {"login": "operator"}}, {"display_title": "Manual check (all)"},
                    {"display_title": "Scheduler 24/9m"}, {"path": ".github/workflows/another.yml"}]
        rows = [success, bot, *({**bot, "id": 100 + i, **entry} for i, entry in enumerate(excluded))]
        with patch.object(reporter, "run_history", return_value=rows), patch.object(
                reporter, "report", return_value=["incident"]) as replay:
            self.assertEqual(reporter.audit_scheduler_failures(api, REPO, "main"), ["incident", "incident"])
            self.assertEqual([call.args[3] for call in replay.call_args_list], [43, 45])
            for change in ({"GITHUB_EVENT_NAME": "workflow_dispatch"}, {"GITHUB_RUN_ATTEMPT": "2"},
                           {"GITHUB_WORKFLOW_REF": f"{REPO}/{RUN['path']}@refs/heads/topic"}):
                with patch.dict(reporter.os.environ, change), self.assertRaises(ValueError):
                    reporter.audit_scheduler_failures(api, REPO, "main")
            self.assertEqual(replay.call_count, 2)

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

    def test_retry_markers_at_the_real_cache_prefix_wait_until_the_fourth_failure(self):
        cases = [
            ("check", "check (retail-rent) / check", COMPARE, "Save this source's timing state",
             "source-check-v1-retail-rent-43-2-initial-"),
            ("prepare", "check (retail-rent) / prepare", "Prepare the source update",
             "Save the retry separately from successful checks", "source-check-v1-retail-rent-43-2-initial-"),
            ("review", "check (retail-rent) / review", CONFIRM, "Save the retry separately from successful checks",
             "source-check-v1-retail-rent-43-2-initial-"),
            ("collect", "development-projects / collect (tokyo-eia)", OBSERVER,
             "Record success or keep the source eligible to retry", "project-collection-retry-v1-tokyo-eia-43-2-"),
        ]
        for stage, name, step, save, prefix in cases:
            for count in range(1, 5):
                with self.subTest(stage=stage, count=count):
                    current = {**job(8, "tokyo-eia"), "name": name, "steps": [
                        {"name": step, "conclusion": "failure"}, {"name": save, "conclusion": "success"},
                    ]}
                    api = FakeGitHub(jobs=[current])
                    api.log_for.return_value = ""
                    api.caches = [{"ref": "refs/heads/main", "key": prefix + marker(stage, count)}]
                    if count == 4:
                        self.assertIn("would open", report(api, dry_run=True)[0])
                        self.assertEqual(api.issues, [])
                    result, = report(api)
                    self.assertIn("recorded in issue" if count == 4 else "wait for failure 4", result)
                    self.assertEqual(len(api.issues), int(count == 4))
                    api.log_for.assert_not_called()

    def test_audit_records_fourth_failure_once_and_ignores_an_early_probe(self):
        bot = {**RUN, "event": "workflow_dispatch", "run_number": 5, "run_attempt": 1,
               "display_title": "Scheduler 24/0m", "actor": {"login": reporter.BOT_LOGIN, "id": reporter.BOT_ID}}
        current = job(8, "tokyo-eia")
        current["steps"].append({"name": "Record success or keep the source eligible to retry", "conclusion": "success"})
        api = FakeGitHub(run=bot, jobs=[current])
        api.log_for.return_value = ""
        prefix = "project-collection-retry-v1-tokyo-eia-43-1-"
        with patch.dict(reporter.os.environ, GITHUB_EVENT_NAME="schedule", GITHUB_RUN_ATTEMPT="1",
                        GITHUB_WORKFLOW_REF=f"{REPO}/{RUN['path']}@refs/heads/main"), \
                patch.object(reporter, "run_history", return_value=[bot]):
            api.caches = [{"ref": "refs/heads/main", "key": prefix + marker("collect", 4, early=True)}]
            self.assertIn("not counted again during cooldown", reporter.audit_scheduler_failures(api, REPO, "main")[0])
            self.assertEqual(api.issues, [])
            api.caches[0]["key"] = prefix + marker("collect", 4)
            self.assertIn("recorded in issue #87", reporter.audit_scheduler_failures(api, REPO, "main")[0])
            api.calls.clear()
            self.assertIn("recorded in issue #87", reporter.audit_scheduler_failures(api, REPO, "main")[0])
            self.assertFalse(any("/workflows/" in path for _, path in api.calls))
        self.assertEqual(len(api.issues), 1)

    def test_missing_marker_and_log_fail_monitoring_without_an_issue(self):
        current = job(8, "tokyo-eia")
        current["steps"].append({"name": "Record success or keep the source eligible to retry", "conclusion": "success"})
        api = FakeGitHub(jobs=[current])
        api.log_for.return_value = ""
        with self.assertRaisesRegex(RuntimeError, "no timing marker or failure log"):
            report(api)
        self.assertEqual(api.issues, [])
        self.assertTrue(all(method == "GET" for method, _ in api.calls))

    def test_review_closes_the_incident_only_after_the_revision_check_succeeds(self):
        review = {**job(8, "tokyo-eia", "success"), "name": "check (retail-rent) / review", "steps": [
            {"name": CONFIRM, "conclusion": "skipped"}, {"name": REVIEW, "conclusion": "success"},
        ]}
        api = FakeGitHub(run={**RUN, "conclusion": "success"}, jobs=[review])
        issue = reporter.upsert_issue(api, REPO, "retail-rent|review|confirm-revision|retryable", "retail-rent",
                                      "review / confirm-revision", "http-403", 42, 1, 7, retryable=True,
                                      failed_at="2026-12-09T08:00:00Z")
        self.assertEqual(report(api), [])
        self.assertEqual(issue["state"], "open")
        review["steps"][0]["conclusion"] = "success"
        self.assertIn("would close issue #87", report(api, dry_run=True)[0])
        self.assertEqual(issue["state"], "open")
        self.assertIn("closed issue #87", report(api)[0])
        self.assertEqual(issue["state"], "closed")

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
        success = FakeGitHub({**RUN, "conclusion": "success"}, [job(11, "tokyo-eia", "success")])
        self.assertEqual(report(success), [])
        self.assertTrue(all(method == "GET" for method, _ in success.calls))
        for conclusion in ["cancelled", "skipped"]:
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
