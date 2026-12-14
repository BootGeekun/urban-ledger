"""Exercise collection incident tracking against a fake GitHub REST API."""

from datetime import datetime, timezone
import sys
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from collection_failure_signals import COMPARE, REGULAR
from collection_incident_issues import BOT_ID, BOT_LOGIN, close_recovered, open_retry_issues, upsert_issue


BOT = {"id": BOT_ID, "login": BOT_LOGIN, "type": "Bot"}
REPO = "owner/ledger"
ISSUES = f"/repos/{REPO}/issues"
BRANCH = "main"
EARLY = datetime(2026, 12, 14, 1, tzinfo=timezone.utc)
LATER = datetime(2026, 12, 14, 2, tzinfo=timezone.utc)
SUCCESS = datetime(2026, 12, 14, 3, tzinfo=timezone.utc)


class FakeGitHub:
    def __init__(self, repo=REPO):
        self.actions_url = f"/repos/{repo}/actions/"
        self.issues_url = f"/repos/{repo}/issues"
        self.actions = {}
        self.logs = {}
        self.issues = []
        self.comments = {}
        self.posts = []
        self.patches = []
        self.lose_response = False

    def __call__(self, method, endpoint, *, payload=None):
        url = urlsplit(endpoint)
        if method == "GET" and url.path.startswith(self.actions_url):
            if url.path not in self.actions:
                raise HTTPError(endpoint, 404, "Not found", None, None)
            return self.actions[url.path]
        if url.path != self.issues_url:
            if not url.path.startswith(f"{self.issues_url}/"):
                raise AssertionError(f"Unexpected endpoint {endpoint}")
            number = int(url.path.removesuffix("/comments").rsplit("/", 1)[-1])
        if method == "GET":
            query = parse_qs(url.query)
            if not query:
                return next(issue for issue in self.issues if issue["number"] == number)
            page = int(query["page"][0])
            per_page = int(query["per_page"][0])
            if url.path == self.issues_url:
                items = self.issues[::-1]
                if query.get("state") == ["open"]:
                    items = [item for item in items if item["state"] == "open"]
                elif query.get("state") != ["all"]:
                    raise AssertionError(f"Unexpected issue state filter {query}")
            else:
                items = self.comments.get(number, [])
            start = (page - 1) * per_page
            return items[start:start + per_page]
        if method == "PATCH":
            self.patches.append((url.path, payload))
            record = next(issue for issue in self.issues if issue["number"] == number)
            record.update(payload)
        elif method == "POST":
            self.posts.append((url.path, payload))
            record = {**payload, "user": BOT}
            if url.path == self.issues_url:
                record.update(number=len(self.issues) + 1, state="open")
                self.issues.append(record)
            else:
                self.comments.setdefault(number, []).append(record)
        else:
            raise AssertionError(f"Unexpected method {method}")
        if self.lose_response:
            self.lose_response = False
            raise TimeoutError("GitHub saved the write, but the response was lost")
        return record

    def log_for(self, job_id):
        return self.logs.get(job_id, "")


class CollectionIncidentIssuesTest(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub()

    def report(self, run_id=42, attempt=1, job_id=91, key="retail-rent:download"):
        return upsert_issue(
            self.github, REPO, key, "retail-rent", "download",
            "Remote service unavailable", run_id, attempt, job_id,
        )

    def retry(self, run_id=42, failed_at=EARLY, *, cause="http-503", source="retail-rent", stage="check", branch=None):
        return upsert_issue(
            self.github, REPO, f"{source}|{stage}|compare-source|retryable", source, f"{stage} / compare-source",
            cause, run_id, 1, run_id + 100, retryable=True, failed_at=failed_at, branch=branch,
        )

    def legacy_issue(self):
        issue = upsert_issue(
            self.github, REPO, "nta-road-maps|check|compare-source|validation-failed",
            "nta-road-maps", "check / compare-source", "validation-failed", 40, 1, 140,
        )
        self.github.comments[issue["number"]] = [{
            "user": BOT, "body": "<!-- collection-occurrence:v1:41:1:141 -->",
        }]
        for run_id, exit_code, when, message in (
            (40, 65, "2026-12-13T15:32:01Z",
             "Unexpected NTA transport response: https://www.rosenka.nta.go.jp/index.htm: HTTP Error 403: Forbidden"),
            (41, 77, "2026-12-13T15:53:31Z",
             "HTTP Error 403: NTA refused access to https://www.rosenka.nta.go.jp/index.htm. No map was verified."),
        ):
            self.github.actions[f"{self.github.actions_url}runs/{run_id}/attempts/1"] = {
                "id": run_id, "run_attempt": 1, "status": "completed", "path": f".github/workflows/{REGULAR}",
                "event": "workflow_dispatch", "head_branch": BRANCH, "head_repository": {"full_name": REPO},
            }
            job_id = run_id + 100
            self.github.actions[f"{self.github.actions_url}jobs/{job_id}"] = {
                "id": job_id, "run_id": run_id, "run_attempt": 1, "status": "completed", "conclusion": "failure",
                "name": "check (nta-road-maps) / check", "completed_at": when,
                "steps": [{"name": COMPARE, "conclusion": "failure", "number": 8, "completed_at": when}],
            }
            self.github.logs[job_id] = (f"update_annual_property.py: {message}\n"
                                       f"##[error]Process completed with exit code {exit_code}.")
        return issue

    def test_replays_keep_one_issue_and_append_distinct_occurrences(self):
        issue = self.report()
        self.assertEqual(self.report(), issue)
        self.assertEqual(self.report(run_id=43, job_id=92), issue)
        self.assertEqual(self.report(run_id=43, job_id=92), issue)
        self.assertEqual(self.report(attempt=2, job_id=93), issue)
        self.assertEqual(len(self.github.issues), 1)
        self.assertEqual(len(self.github.posts), 3)
        self.assertNotIn("labels", self.github.posts[0][1])
        self.assertIn("Remote service unavailable", issue["body"])
        self.assertIn(
            f"https://github.com/{REPO}/actions/runs/43/job/92",
            self.github.comments[1][0]["body"],
        )
        self.assertIn(
            f"https://github.com/{REPO}/actions/runs/42/attempts/2",
            self.github.comments[1][1]["body"],
        )

    def test_replay_uses_the_job_identity_even_if_diagnostic_logs_change(self):
        first = self.report(key="unclassified")
        self.report(run_id=43, job_id=92, key="unclassified")
        self.assertEqual(self.report(key="classified-on-replay"), first)
        self.assertEqual(self.report(run_id=43, job_id=92, key="classified-on-replay"), first)
        self.assertEqual(len(self.github.posts), 2)

    def test_replay_after_closure_finds_occurrences_on_older_issues(self):
        first = self.report()
        self.report(run_id=43, job_id=92)
        first["state"] = "closed"
        self.assertEqual(self.report(), first)
        self.assertEqual(self.report(run_id=43, job_id=92), first)
        second = self.report(run_id=44, job_id=93)
        self.assertNotEqual(first["number"], second["number"])
        self.assertEqual(self.report(), first)
        self.assertEqual(self.report(run_id=43, job_id=92), first)
        self.assertEqual(len(self.github.posts), 3)

    def test_replay_after_either_write_loses_its_response(self):
        self.github.lose_response = True
        with self.assertRaises(TimeoutError):
            self.report()
        issue = self.report()
        self.github.lose_response = True
        with self.assertRaises(TimeoutError):
            self.report(run_id=43, job_id=92)
        self.assertEqual(self.report(run_id=43, job_id=92), issue)
        self.assertEqual(len(self.github.posts), 2)

    def test_ignores_copied_issue_markers_and_paginated_pull_requests(self):
        issue = self.report()
        copied = {**issue, "user": {**BOT, "id": BOT_ID + 1}}
        pull = {**issue, "pull_request": {}}
        self.github.issues.extend([copied, pull] * 50)
        self.assertEqual(self.report(), issue)
        self.assertEqual(self.report(run_id=43, job_id=92), issue)
        self.assertEqual([path for path, _ in self.github.posts], [ISSUES, f"{ISSUES}/1/comments"])

    def test_ignores_copied_comment_markers_and_checks_later_pages(self):
        issue = self.report()
        self.report(run_id=43, job_id=92)
        original = self.github.comments[1].pop()
        copied = {**original, "user": {"id": 1, "login": "owner", "type": "User"}}
        self.github.comments[1].extend([copied] * 100)
        self.assertEqual(self.report(run_id=43, job_id=92), issue)
        self.assertEqual(len(self.github.posts), 3)
        self.assertEqual(self.report(run_id=43, job_id=92), issue)
        self.assertEqual(len(self.github.posts), 3)

    def test_independent_keys_with_same_displayed_source_and_stage(self):
        first = self.report()
        second = self.report(job_id=95, key="retail-rent:alternate")
        self.assertNotEqual(first["number"], second["number"])
        self.assertEqual(self.report(), first)
        self.assertEqual(self.report(job_id=95, key="retail-rent:alternate"), second)

    def test_run_level_fallback_records_attempt_without_a_job_link(self):
        issue = self.report(attempt=2, job_id=None)
        self.assertEqual(self.report(attempt=2, job_id=None), issue)
        self.assertIn(f"https://github.com/{REPO}/actions/runs/42/attempts/2", issue["body"])
        self.assertNotIn("/job/", issue["body"])
        self.assertEqual(len(self.github.posts), 1)

    def test_invalid_ids_stop_before_network_io(self):
        for invalid in (True, 0, -1, "1/2", "3\n"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.report(run_id=invalid)
        self.assertFalse(self.github.posts)

    def test_retryable_causes_share_an_issue_and_latest_failure_controls_recovery(self):
        issue = self.retry(43, LATER)
        self.assertEqual(self.retry(42, EARLY, cause="http-429"), issue)
        self.assertEqual(self.retry(43, LATER), issue)
        self.assertEqual(len(self.github.posts), 2)
        self.report(45, job_id=145, key="retail-rent|check|compare-source|validation-failed")
        recoverable, = open_retry_issues(self.github, REPO)
        self.assertEqual((recoverable.source, recoverable.stage, recoverable.failed_at), ("retail-rent", "check", LATER))
        self.assertFalse(recoverable.denied)
        for successes in (
            {}, {("retail-rent", "check", "compare-source"): EARLY}, {("retail-rent", "check", "compare-source"): LATER},
            {("retail-rent", "prepare"): SUCCESS}, {("census-small-areas", "check"): SUCCESS},
        ):
            with self.subTest(successes=successes):
                self.assertEqual(close_recovered(self.github, REPO, [recoverable], successes, dry_run=False), [])
        successes = {("retail-rent", "check", "compare-source"): SUCCESS}
        self.assertIn("would close issue #1", close_recovered(self.github, REPO, [recoverable], successes, dry_run=True)[0])
        self.assertEqual(self.github.patches, [])
        self.assertIn("closed issue #1", close_recovered(self.github, REPO, [recoverable], successes, dry_run=False)[0])
        self.assertEqual(issue["state_reason"], "completed")
        self.assertEqual([row["state"] for row in self.github.issues], ["closed", "open"])
        self.assertEqual(open_retry_issues(self.github, REPO), [])

    def test_delayed_failures_before_verified_recovery_cannot_open_another_issue(self):
        issue = self.retry()
        close_recovered(self.github, REPO, open_retry_issues(self.github, REPO),
                        {("retail-rent", "check", "compare-source"): SUCCESS}, dry_run=False)
        self.assertEqual(self.retry(), issue)
        self.assertEqual(self.retry(43, LATER), issue)
        self.assertEqual(len(self.github.posts), 1)
        new_issue = self.retry(44, SUCCESS.replace(hour=4))
        self.assertNotEqual(new_issue["number"], issue["number"])

    def test_retry_after_a_lost_close_response_keeps_the_original_recovery(self):
        issue = self.retry()
        successes = {("retail-rent", "check", "compare-source"): SUCCESS}
        self.github.lose_response = True
        with self.assertRaises(TimeoutError):
            close_recovered(self.github, REPO, open_retry_issues(self.github, REPO), successes, dry_run=False)
        self.assertEqual(self.retry(43, LATER), issue)
        self.assertEqual(close_recovered(self.github, REPO, open_retry_issues(self.github, REPO),
                                         successes, dry_run=False), [])
        issue["state"] = "open"
        self.assertEqual(open_retry_issues(self.github, REPO), [])
        self.assertEqual(len(self.github.patches), 1)

    def test_ignores_recovery_markers_copied_by_people_or_into_pull_requests(self):
        issue = self.retry()
        self.github.issues += [
            {**issue, "number": 88, "user": {**BOT, "id": 1}},
            {**issue, "number": 89, "pull_request": {}},
        ]
        self.github.comments[1] = [{
            "user": {"id": 1, "login": "owner", "type": "User"},
            "body": (
                "<!-- collection-occurrence:v1:43:1:143 -->\n"
                "<!-- collection-retryable:v1:retail-rent:check:compare-source:denied:2026-12-14T02:00:00Z -->"
            ),
        }]
        recoverable, = open_retry_issues(self.github, REPO)
        self.assertEqual(recoverable.number, 1)
        self.assertEqual(recoverable.failed_at, EARLY)
        self.assertFalse(recoverable.denied)

    def test_verifies_exact_legacy_occurrences_and_reuses_issue_for_a_new_refusal(self):
        issue = self.legacy_issue()
        self.assertEqual(open_retry_issues(self.github, REPO, holds_only=True), [])
        self.assertEqual(open_retry_issues(self.github, REPO), [])
        self.assertEqual(open_retry_issues(self.github, REPO, branch="other"), [])
        recoverable, = open_retry_issues(self.github, REPO, branch=BRANCH)
        self.assertEqual(recoverable.number, issue["number"])
        self.assertEqual(recoverable.failed_at.isoformat(), "2026-12-13T15:53:31+00:00")
        self.assertFalse(recoverable.denied)
        self.assertEqual(self.retry(cause="http-403", source="nta-road-maps", branch=BRANCH), issue)
        other = upsert_issue(
            self.github, REPO, "nta-road-maps|check|compare-source|validation-failed",
            "nta-road-maps", "check / compare-source", "validation-failed", 44, 1, 144,
            branch=BRANCH,
        )
        self.assertNotEqual(other["number"], issue["number"])
        recoverable, = open_retry_issues(self.github, REPO, branch=BRANCH)
        self.assertTrue(recoverable.denied)
        self.assertEqual(open_retry_issues(self.github, REPO, holds_only=True), [recoverable])
        close_recovered(self.github, REPO, [recoverable],
                        {("nta-road-maps", "check", "compare-source"): SUCCESS}, dry_run=False)
        self.assertEqual(issue["state"], "closed")
        self.assertEqual(other["state"], "open")
        self.assertEqual(open_retry_issues(self.github, REPO, holds_only=True), [])

    def test_only_eligible_bot_refusals_can_pause_a_source(self):
        self.retry(cause="http-429")
        self.assertEqual(open_retry_issues(self.github, REPO, holds_only=True), [])
        self.retry(43, LATER, cause="http-403")
        held, = open_retry_issues(self.github, REPO, holds_only=True)
        self.assertEqual(held.source, "retail-rent")
        self.github.comments[1][0]["user"] = {"login": "owner", "type": "User", "id": 4}
        self.assertEqual(open_retry_issues(self.github, REPO, holds_only=True), [])

    def test_unverified_occurrence_disqualifies_the_old_validation_issue(self):
        issue = self.legacy_issue()
        self.github.logs[141] = "##[error]Process completed with exit code 77."
        self.assertEqual(open_retry_issues(self.github, REPO, branch=BRANCH), [])
        new_issue = self.retry(source="nta-road-maps", branch=BRANCH)
        self.assertNotEqual(new_issue["number"], issue["number"])

    def test_close_preserves_body_edited_after_the_issue_listing(self):
        issue = self.retry()
        recoverable, = open_retry_issues(self.github, REPO)
        issue["body"] += "\n\nMaintainer notes."
        successes = {("retail-rent", "check", "compare-source"): SUCCESS}
        self.assertEqual(close_recovered(self.github, REPO, [recoverable], successes, dry_run=False), [])
        self.assertEqual(self.github.patches, [])
        self.assertTrue(issue["body"].endswith("Maintainer notes."))

    def test_retryable_failure_requires_aware_completion_time(self):
        for invalid in (None, "invalid", EARLY.replace(tzinfo=None)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.retry(failed_at=invalid)
        self.assertFalse(self.github.posts)


if __name__ == "__main__":
    unittest.main()
