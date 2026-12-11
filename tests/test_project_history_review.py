import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import project_history_review as review


SOURCE = "osaka-naniwasuji"
REVIEW_BRANCH = f"automation/project-history-{SOURCE}"
REVIEW_REF = f"refs/heads/{REVIEW_BRANCH}"
DIRECTORY = f"{review.PUBLISHED}/{SOURCE}"
FIRST = "2026-12-11T12-00-00Z.json"
SECOND = "2026-12-18T12-00-00Z.json"
THIRD = "2026-12-25T12-00-00Z.json"


class ProjectHistoryReviewTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        staging = root / "staging"
        staging.mkdir()
        remote = root / "remote.git"
        previous = Path.cwd()
        os.chdir(staging)
        self.addCleanup(os.chdir, previous)
        self.enterContext(patch.dict(os.environ, {"BASE_BRANCH": "main", "GITHUB_STEP_SUMMARY": ""}))
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.org")
        self.git("init", "-q", "-b", "main", "--bare", str(remote))
        self.git("-C", str(remote), "config", "uploadpack.allowFilter", "true")
        self.git("-C", str(remote), "config", "uploadpack.allowAnySHA1InWant", "true")
        self.git("remote", "add", "origin", remote.as_uri())
        path = Path(DIRECTORY, FIRST)
        path.parent.mkdir(parents=True)
        path.write_bytes(b'"A"\n')
        Path("scripts").mkdir()
        self.collector_path = "scripts/collect_project_history.py"
        Path(self.collector_path).write_text("# collector v1\n")
        Path("data/unrelated").write_text("unrelated data")
        self.git("add", ".")
        self.git("commit", "-qm", "Add first observation")
        self.git("push", "-q", "origin", "main")
        self.unrelated_blob = self.git("rev-parse", "main:data/unrelated")
        checkout = root / "checkout"
        self.git("clone", "-q", "--filter=blob:none", "--no-checkout", remote.as_uri(), str(checkout))
        os.chdir(checkout)
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.org")
        self.git("sparse-checkout", "set", "scripts")
        self.git("checkout", "-q", "main")
        self.pr = self.enterContext(patch.object(review, "ensure_pull_request"))
        self.expected_history = {FIRST: b'"A"\n'}

    def git(self, *args):
        return subprocess.check_output(["git", *args]).decode().strip()

    def publication(self, date, value):
        def observation(source, history, temp_dir):
            self.assertEqual(source, SOURCE)
            self.assertEqual(history, self.expected_history)
            if history[max(history)] == value:
                return {}
            self.expected_history = history | {date: value}
            return {date: value}

        with patch.object(review, "collect", side_effect=observation):
            review.publish(SOURCE)

    def review_tip(self):
        return review.branch_tips(REVIEW_REF).get(REVIEW_REF)

    def test_pending_observations_survive_failed_pr_and_value_reversal(self):
        base = self.git("rev-parse", "main")
        self.pr.side_effect = review.UpdateError("PR creation failed")
        with self.assertRaisesRegex(review.UpdateError, "PR creation failed"):
            self.publication(SECOND, b'"B"\n')
        pending_tip = self.review_tip()
        self.assertTrue(pending_tip)
        self.pr.side_effect = None

        self.publication(THIRD, b'"B"\n')
        self.assertEqual(self.review_tip(), pending_tip)
        self.assertEqual(self.pr.call_args.args[2], pending_tip)

        self.publication(THIRD, b'"A"\n')
        tip = self.review_tip()
        self.git("merge-base", "--is-ancestor", pending_tip, tip)
        self.assertEqual(self.git("diff", "--name-status", base, tip).splitlines(), [
            f"A\t{DIRECTORY}/{SECOND}", f"A\t{DIRECTORY}/{THIRD}",
        ])
        self.assertEqual(self.git("show", f"{tip}:{DIRECTORY}/{THIRD}"), '"A"')
        self.assertEqual(review.branch_tips("refs/heads/main")["refs/heads/main"], base)

        self.assertFalse(Path(DIRECTORY).exists())
        self.assertIn(f"?{self.unrelated_blob}", self.git("rev-list", "--objects", "--all", "--missing=print"))
        self.git("merge", "--squash", tip)
        self.git("commit", "-qm", "Review both observations")
        self.git("push", "-q", "origin", "main")
        self.pr.reset_mock()
        self.publication("2027-01-01T12-00-00Z.json", b'"A"\n')
        self.pr.assert_not_called()
        self.assertEqual(self.review_tip(), tip)

    def test_stop_if_review_branch_changes_an_existing_file(self):
        self.git("sparse-checkout", "add", DIRECTORY)
        Path(DIRECTORY, FIRST).write_bytes(b'"edited"\n')
        self.git("commit", "-qam", "Edit an existing observation")
        self.git("push", "-q", "origin", f"HEAD:{REVIEW_REF}")
        with patch.object(review, "collect") as collector:
            with self.assertRaisesRegex(review.UpdateError, "Unexpected review branch change"):
                review.publish(SOURCE)
        collector.assert_not_called()
        self.pr.assert_not_called()


    def test_unrelated_default_branch_advance_preserves_observation(self):
        original_base = self.git("rev-parse", "HEAD")
        staging = str(Path.cwd().parent / "staging")

        def observation(source, history, temp_dir):
            path = Path(staging, "unrelated.txt")
            path.write_text("another update\n")
            self.git("-C", staging, "add", "unrelated.txt")
            self.git("-C", staging, "commit", "-qm", "Update unrelated data")
            self.git("-C", staging, "push", "-q", "origin", "main")
            return {SECOND: b'"B"\n'}

        with patch.object(review, "collect", side_effect=observation) as collector:
            review.publish(SOURCE)

        collector.assert_called_once()
        tip = self.review_tip()
        self.assertEqual(self.git("rev-parse", f"{tip}^"), original_base)
        self.assertEqual(self.git("show", f"{tip}:{DIRECTORY}/{SECOND}"), '"B"')
        self.assertEqual(self.pr.call_args.args[:3], (REVIEW_BRANCH, "main", tip))
        latest = review.branch_tips("refs/heads/main")["refs/heads/main"]
        self.assertNotEqual(latest, original_base)
        self.assertEqual(self.git("diff", "--name-status", f"{latest}...{tip}"),
                         f"A\t{DIRECTORY}/{SECOND}")


    def test_changed_collector_on_default_branch_blocks_review_of_pending_history(self):
        self.publication(SECOND, b'"B"\n')
        tip = self.review_tip()
        stale_checkout = self.git("rev-parse", "HEAD")
        Path(self.collector_path).write_text("# collector v2\n")
        self.git("commit", "-qam", "Update collector")
        self.git("push", "-q", "origin", "main")
        self.git("checkout", "-q", "--detach", stale_checkout)
        self.pr.reset_mock()
        with patch.object(review, "collect") as collector:
            with self.assertRaisesRegex(review.UpdateError, "collector code on the default branch has changed"):
                review.publish(SOURCE)
        collector.assert_not_called()
        self.pr.assert_not_called()
        self.assertEqual(self.review_tip(), tip)


class ReviewPullRequestTest(unittest.TestCase):
    def test_closed_review_is_held_until_a_new_observation(self):
        closed = {"head": {"sha": "old-tip"}, "merged_at": None, "html_url": "https://example.org/1"}
        created = {"head": {"sha": "new-tip"}, "html_url": "https://example.org/2"}
        responses = [[], [closed], [], [closed], created]
        with (
            patch.dict(os.environ, {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_STEP_SUMMARY": ""}),
            patch.object(review, "run", side_effect=[json.dumps(response) for response in responses]) as gh,
        ):
            review.ensure_pull_request(REVIEW_BRANCH, "main", "old-tip", "Title")
            self.assertEqual(gh.call_count, 2)
            review.ensure_pull_request(REVIEW_BRANCH, "main", "new-tip", "Title")
        self.assertEqual(gh.call_count, 5)
        self.assertIn("POST", gh.call_args.args)


if __name__ == "__main__":
    unittest.main()
