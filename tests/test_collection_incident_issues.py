"""Exercise collection incident tracking against a fake GitHub REST API."""

import sys
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from collection_incident_issues import BOT_ID, BOT_LOGIN, upsert_issue


BOT = {"id": BOT_ID, "login": BOT_LOGIN, "type": "Bot"}
REPO = "owner/ledger"
ISSUES = f"/repos/{REPO}/issues"


class FakeGitHub:
    def __init__(self):
        self.issues = []
        self.comments = {}
        self.posts = []
        self.lose_response = False

    def __call__(self, method, endpoint, *, payload=None):
        url = urlsplit(endpoint)
        if url.path != ISSUES:
            if not url.path.startswith(f"{ISSUES}/") or not url.path.endswith("/comments"):
                raise AssertionError(f"Unexpected endpoint {endpoint}")
            number = int(url.path.split("/")[-2])
        if method == "GET":
            query = parse_qs(url.query)
            page = int(query["page"][0])
            per_page = int(query["per_page"][0])
            if url.path == ISSUES:
                if query.get("state") != ["all"]:
                    raise AssertionError("Closed issues are required for replay detection")
                items = self.issues[::-1]
            else:
                items = self.comments.get(number, [])
            start = (page - 1) * per_page
            return items[start:start + per_page]
        if method != "POST":
            raise AssertionError(f"Unexpected method {method}")
        self.posts.append((url.path, payload))
        record = {**payload, "user": BOT}
        if url.path == ISSUES:
            record.update(number=len(self.issues) + 1, state="open")
            self.issues.append(record)
        else:
            self.comments.setdefault(number, []).append(record)
        if self.lose_response:
            self.lose_response = False
            raise TimeoutError("GitHub saved the write, but the response was lost")
        return record


class CollectionIncidentIssuesTest(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub()

    def report(self, run_id=42, attempt=1, job_id=91, key="retail-rent:download"):
        return upsert_issue(
            self.github, REPO, key, "retail-rent", "download",
            "Remote service unavailable", run_id, attempt, job_id,
        )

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


if __name__ == "__main__":
    unittest.main()
