"""Publish a diagnosis only to the verified incident and at most once."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from collection_incident_issues import BOT_ID, BOT_LOGIN
from publish_issue_analysis import GitHub, MARKER, main, publish


REPO = "BootGeekun/urban-ledger"
TARGET = f"/repos/{REPO}/issues/42"
COMMENTS = f"{TARGET}/comments"
BOT = {"id": BOT_ID, "login": BOT_LOGIN, "type": "Bot"}
NOW = datetime(2026, 12, 15, 3, tzinfo=timezone.utc)
INCIDENT = "\n".join((
    f"<!-- collection-incident:v1:{hashlib.sha256(b'nta-road-maps|check|compare-source|http-403').hexdigest()} -->",
    "**検出理由** http-403",
    "<!-- collection-occurrence:v1:100:1:200 -->",
))


def response(payload, status=200):
    stream = BytesIO(json.dumps(payload).encode())
    stream.status = status
    return stream


def comment(body=MARKER, user=BOT):
    return {"body": body, "user": user, "issue_url": f"https://api.github.com{TARGET}"}


class PublishTest(unittest.TestCase):
    def setUp(self):
        self.issue = {
            "number": 42, "state": "open", "locked": False, "user": BOT,
            "repository_url": f"https://api.github.com/repos/{REPO}",
            "body": INCIDENT, "created_at": (NOW - timedelta(minutes=10)).isoformat(),
        }
        self.packet = {
            "issue": 42, "body_sha256": hashlib.sha256(INCIDENT.encode()).hexdigest(),
            "started_at": (NOW - timedelta(minutes=2)).isoformat(),
            "report": {
                "category": "access_denied", "observed": "照会先が HTTP 403 を返しました。",
                "impact": "対象の更新確認が滞っています。", "hypothesis": "照会が拒否された可能性があります。",
                "uncertain": "拒否の理由は分かりません。", "checks": ["`照会`の記録を確認する", "運用元の案内を確認する"],
            },
            "usage": {"input_tokens": 125, "cached_tokens": 25, "output_tokens": 300, "reasoning_tokens": 200},
        }
        self.api = GitHub("test token", REPO)
        self.pages = {1: []}
        self.post_result = comment()
        self.post_status = 201
        self.gets = []
        self.posts = []
        request = patch.object(self.api, "request", side_effect=self.github_request)
        request.start()
        self.addCleanup(request.stop)

    def github_request(self, method, endpoint, payload=None):
        if method == "GET":
            self.gets.append(endpoint)
            if endpoint == TARGET:
                return response(self.issue)
            for page, comments in self.pages.items():
                if endpoint == f"{COMMENTS}?per_page=100&page={page}":
                    return response(comments)
        if method == "POST" and endpoint == COMMENTS:
            self.posts.append(payload)
            if isinstance(self.post_result, Exception):
                raise self.post_result
            return response(self.post_result, self.post_status)
        self.fail(f"Unexpected GitHub API call {method} {endpoint}")

    def test_posts_only_a_formatted_comment_on_the_rechecked_incident(self):
        self.pages[1] = [comment(user={**BOT, "id": BOT_ID + 1}), comment(user={**BOT, "type": "User"}),
                         comment(f"引用 {MARKER}")]
        self.assertEqual(publish(self.api, "42", self.packet, now=NOW), "posted")
        self.assertEqual(self.gets, [f"{COMMENTS}?per_page=100&page=1", TARGET])
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.posts[0].keys(), {"body"})
        body = self.posts[0]["body"]
        self.assertIn("照会先が HTTP 403 を返しました。", body)
        self.assertIn(r"\`照会\`", body)
        self.assertEqual(body.splitlines().count(MARKER), 1)
        self.assertTrue(body.endswith(MARKER))
        self.assertNotIn("collection-occurrence", body)

    def test_an_existing_bot_comment_on_a_later_page_prevents_republication(self):
        self.pages = {1: [comment("通常の障害報告")] * 100, 2: [comment(f"診断済み\n\n{MARKER}")]}
        self.assertEqual(publish(self.api, "42", self.packet, now=NOW), "already posted")
        self.assertEqual(self.gets, [f"{COMMENTS}?per_page=100&page=1", f"{COMMENTS}?per_page=100&page=2"])
        self.assertEqual(self.posts, [])

    def test_checks_for_closure_recovery_and_issue_changes_before_posting(self):
        for changes, reason in (
            ({"state": "closed"}, "closed, locked or recovered"),
            ({"locked": True}, "closed, locked or recovered"),
            ({"body": INCIDENT + "\n<!-- collection-recovered:v1:2026-12-15T02:59:00Z -->"},
             "closed, locked or recovered"),
            ({"body": INCIDENT.replace("100:1:200", "100:1:201")}, "issue body changed"),
            ({"created_at": (NOW - timedelta(minutes=1)).isoformat()}, "issue postdates analysis"),
        ):
            with self.subTest(changes=changes), patch.dict(self.issue, changes):
                self.assertEqual(publish(self.api, "42", self.packet, now=NOW), reason)
        self.assertEqual(self.posts, [])

    def test_publish_fresh_analysis_on_an_old_issue_but_never_a_stale_packet(self):
        self.issue["created_at"] = (NOW - timedelta(days=8)).isoformat()
        for stamp in (NOW - timedelta(hours=24), NOW + timedelta(minutes=1), NOW.replace(tzinfo=None)):
            with self.subTest(stamp=stamp), patch.dict(self.packet, started_at=stamp.isoformat()):
                self.assertEqual(publish(self.api, "42", self.packet, now=NOW), "stale analysis")
        self.assertEqual(self.gets, [])
        self.assertEqual(publish(self.api, "42", self.packet, now=NOW), "posted")
        self.assertEqual(len(self.posts), 1)

    def test_rejects_a_different_repository_issue_author_or_pull_request(self):
        for changes in (
            {"repository_url": f"https://api.github.com/repos/another/{REPO.split('/')[1]}"},
            {"number": 43}, {"user": {**BOT, "id": BOT_ID + 1}}, {"pull_request": {}},
        ):
            with self.subTest(changes=changes), patch.dict(self.issue, changes), self.assertRaises(ValueError):
                publish(self.api, "42", self.packet, now=NOW)
        self.assertEqual(self.posts, [])

    def test_rejects_invalid_routing_or_report_before_contacting_github(self):
        unsafe = (
            "担当: ＠someone", "https://example.invalid", MARKER, "別の行\nが入った", "::warning::text",
            "token=abcdef12345", "<!---->",
        )
        for issue, changes in (
            ("42/comments", {}), ("0", {}), ("43", {}), ("42", {"issue": True}),
            ("42", {"body_sha256": "invalid"}), ("42", {"extra": "value"}),
        ):
            with self.subTest(issue=issue, changes=changes), self.assertRaises(ValueError):
                publish(self.api, issue, {**self.packet, **changes}, now=NOW)
        for text in unsafe:
            report = {**self.packet["report"], "checks": ["記録を確かめる", text]}
            with self.subTest(text=text), self.assertRaises(ValueError):
                publish(self.api, "42", {**self.packet, "report": report}, now=NOW)
        self.assertEqual(self.gets, [])
        self.assertEqual(self.posts, [])

    def test_only_a_201_for_this_issue_from_the_bot_confirms_the_comment(self):
        for status, changes in (
            (200, {}), (201, {"issue_url": f"https://api.github.com{TARGET.replace('/42', '/43')}"}),
            (201, {"user": {**BOT, "id": BOT_ID + 1}}), (201, {"body": "マーカーなし"}),
        ):
            with self.subTest(status=status, changes=changes), self.assertRaisesRegex(ValueError, "not confirmed"):
                self.post_status = status
                self.post_result = {**comment(), **changes}
                self.posts.clear()
                publish(self.api, "42", self.packet, now=NOW)
            self.assertEqual(len(self.posts), 1)

    def test_ambiguous_post_failure_is_not_retried_and_only_status_is_logged(self):
        self.post_result = TimeoutError("private details from transport")
        env = {"ISSUE_NUMBER": "42", "ANALYSIS_PACKET": json.dumps(self.packet), "GH_TOKEN": "test token"}
        stdout, stderr = StringIO(), StringIO()
        with patch.dict(os.environ, env), patch("publish_issue_analysis.GitHub", return_value=self.api), \
                patch("publish_issue_analysis.datetime", wraps=datetime) as clock, \
                redirect_stdout(stdout), redirect_stderr(stderr):
            clock.now.return_value = NOW
            self.assertEqual(main(), 1)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("TimeoutError", stderr.getvalue())
        self.assertIn("No automatic retry", stderr.getvalue())
        self.assertNotIn("private details", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
