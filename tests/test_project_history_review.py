import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import project_history_review as review


SOURCE = "osaka-naniwasuji"
REVIEW_BRANCH = f"automation/project-history-{SOURCE}"
REVIEW_REF = f"refs/heads/{REVIEW_BRANCH}"
DIRECTORY = f"{review.PUBLISHED}/{SOURCE}"
INDEX = review.index_path(SOURCE)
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
        index = Path(INDEX)
        index.parent.mkdir(parents=True)
        index.write_bytes(review.index_bytes(SOURCE, [(FIRST, path.read_bytes())]))
        Path("scripts").mkdir()
        self.collector_path = "scripts/collect_project_history.py"
        Path(self.collector_path).write_text("# collector v1\n")
        Path("data/unrelated").write_text("unrelated data")
        self.git("add", DIRECTORY, "scripts")
        self.git("commit", "-qm", "Observation before indexes")
        self.git("add", ".")
        self.git("commit", "-qm", "Add index")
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
        def observation(source, history, temp_dir, collector):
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

    def old_candidate(self, base):
        pending = {f"{DIRECTORY}/{SECOND}": review.sha(review.git("hash-object", "-w", "--stdin", input=b'"B"\n'))}
        with TemporaryDirectory() as temp:
            tree = review.review_tree(base, pending, Path(temp))
        tip = review.review_commit(base, tree, "Add observation only\n")
        self.git("push", "-q", "origin", f"{tip}:{REVIEW_REF}")
        self.expected_history[SECOND] = b'"B"\n'
        return tip

    def test_retry_rebuilds_pre_index_pending_observation_when_source_did_not_change(self):
        base = self.git("rev-parse", "main^")
        old = self.old_candidate(base)
        with self.assertRaisesRegex(review.UpdateError, "index does not match"):
            review.append_only_changes(base, old, {DIRECTORY: review.SNAPSHOT}, SOURCE)
        self.publication(THIRD, b'"B"\n')
        tip = self.review_tip()
        self.assertNotEqual(old, tip)
        self.assertEqual(self.git("show", "-s", "--format=%P", tip).split(), [old, self.git("rev-parse", "main")])
        self.assertEqual(self.git("show", f"{tip}:{INDEX}"),
                         review.index_bytes(SOURCE, self.expected_history.items()).decode().strip())
        self.assertFalse(review.read_review(SOURCE).legacy)
        self.assertNotIn("Project-Collection:", self.git("show", "-s", "--format=%B", tip))

        # A manual squash can leave the old branch behind. It now has nothing to resubmit.
        self.git("merge", "--squash", tip)
        self.git("commit", "-qm", "Adopt both")
        self.git("push", "-q", "origin", "main", f"+{old}:{REVIEW_REF}")
        self.pr.reset_mock()
        self.publication(THIRD, b'"B"\n')
        self.pr.assert_not_called()

    def test_never_repairs_missing_indexes_from_a_modern_branch(self):
        self.old_candidate(self.git("rev-parse", "main"))
        with self.assertRaisesRegex(review.UpdateError, "index does not match"):
            review.read_review(SOURCE)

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
            f"M\t{INDEX}", f"A\t{DIRECTORY}/{SECOND}", f"A\t{DIRECTORY}/{THIRD}",
        ])
        indexed = json.loads(self.git("show", f"{tip}:{INDEX}"))["observations"]
        self.assertEqual([record["sha256"] for record in indexed],
                         [hashlib.sha256(raw).hexdigest() for raw in (b'"A"\n', b'"B"\n', b'"A"\n')])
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

    def test_update_keeps_pr_as_first_parent_and_only_observations_in_diff(self):
        self.publication(SECOND, b'"B"\n')
        pending = self.review_tip()
        Path("README.md").write_text("unrelated change\n")
        self.git("add", "README.md")
        self.git("commit", "-qm", "Advance main")
        self.git("push", "-q", "origin", "main")
        base = self.git("rev-parse", "HEAD")

        self.publication(THIRD, b'"C"\n')
        tip = self.review_tip()
        self.assertEqual(self.git("show", "-s", "--format=%P", tip).split(), [pending, base])
        self.assertEqual(self.git("diff", "--name-status", f"{base}...{tip}").splitlines(), [
            f"M\t{INDEX}", f"A\t{DIRECTORY}/{SECOND}", f"A\t{DIRECTORY}/{THIRD}",
        ])
        self.assertEqual(self.git("show", f"{tip}:README.md"), "unrelated change")
        self.assertNotIn("Project-Collection:", self.git("show", "-s", "--format=%B", tip))

    def test_discovery_reads_only_latest_pending_and_keeps_older_observations(self):
        self.publication(SECOND, b'"B"\n')
        previous_tip = self.review_tip()
        settings = (review.DISCOVERY_COLLECTOR, "公表情報", review.DISCOVERY_CODE)

        def observation(source, history, temp_dir, collector):
            self.assertEqual(collector, review.DISCOVERY_COLLECTOR)
            self.assertEqual(history, {SECOND: b'"B"\n'})
            return {THIRD: b'"C"\n'}

        with (patch.object(review, "source_settings", return_value=settings),
              patch.object(review, "collect", side_effect=observation)):
            review.publish(SOURCE)
        tip = self.review_tip()
        self.git("merge-base", "--is-ancestor", previous_tip, tip)
        self.assertEqual(self.git("show", f"{tip}:{DIRECTORY}/{FIRST}"), '"A"')
        self.assertEqual(self.git("show", f"{tip}:{DIRECTORY}/{SECOND}"), '"B"')
        self.assertEqual(self.git("show", f"{tip}:{DIRECTORY}/{THIRD}"), '"C"')

        with (patch.object(review, "source_settings", return_value=settings),
              patch.object(review, "collect", return_value={FIRST: b'"overwrite"\n'})):
            with self.assertRaisesRegex(review.UpdateError, "name of an existing observation"):
                review.publish(SOURCE)
        self.assertEqual(self.review_tip(), tip)

    def test_discovery_pdf_is_validated_and_committed_with_its_observation(self):
        settings = (review.DISCOVERY_COLLECTOR, "公表情報", review.DISCOVERY_CODE)
        pdf = b"%PDF-1.7\nexample"
        digest = hashlib.sha256(pdf).hexdigest()
        original = f"{review.ORIGINALS}/{SOURCE}/{digest}.pdf"

        def capture(date, data):
            def observation(source, history, temp_dir, collector):
                directory = temp_dir / "originals" / source
                directory.mkdir(parents=True)
                (directory / f"{digest}.pdf").write_bytes(data)
                return {date: b'"discovery"\n'} if date else {}
            return observation

        with (patch.object(review, "source_settings", return_value=settings),
              patch.object(review, "ARCHIVE_SOURCE", SOURCE)):
            with patch.object(review, "collect", side_effect=capture(SECOND, b"%PDF-1.7 bad")):
                with self.assertRaisesRegex(review.UpdateError, "does not match its content digest"):
                    review.publish(SOURCE)
            self.assertIsNone(self.review_tip())

            with patch.object(review, "collect", side_effect=capture(SECOND, pdf)):
                review.publish(SOURCE)
            tip = self.review_tip()
            self.assertEqual(self.git("diff", "--name-status", "main", tip).splitlines(), [
                f"M\t{INDEX}", f"A\t{DIRECTORY}/{SECOND}", f"A\t{original}",
            ])
            self.assertEqual(self.git("show", f"{tip}:{original}"), pdf.decode())
            self.assertEqual(self.pr.call_args.args[2], tip)

            with patch.object(review, "collect", side_effect=capture(None, pdf)):
                review.publish(SOURCE)
            self.assertEqual(self.review_tip(), tip)

        with self.assertRaisesRegex(review.UpdateError, "Unexpected review branch change"):
            review.publish(SOURCE)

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

    def test_prepared_observations_never_overwrite_a_new_remote_tip(self):
        candidate = Path(self.enterContext(TemporaryDirectory()))
        with patch.object(review, "collect", return_value={SECOND: b'"B"\n'}):
            review.prepare(SOURCE, candidate)
        self.publication(THIRD, b'"C"\n')
        tip = self.review_tip()
        self.pr.reset_mock()

        with self.assertRaisesRegex(review.UpdateError, "review branch changed"):
            review.publish_candidate(SOURCE, candidate)

        self.assertEqual(self.review_tip(), tip)
        self.pr.assert_not_called()

    def test_discovery_coverage_must_match_the_source_for_a_complete_trailer(self):
        settings = (review.DISCOVERY_COLLECTOR, "公表情報", review.DISCOVERY_CODE)

        def observation(source, history, temp_dir, collector):
            marker = temp_dir / "history" / ".complete"
            marker.parent.mkdir()
            marker.write_text("another-source\n")
            return {SECOND: b'"B"\n'}

        with (patch.object(review, "source_settings", return_value=settings),
              patch.object(review, "collect", side_effect=observation)):
            review.publish(SOURCE)

        self.assertNotIn("Project-Collection:", self.git("show", "-s", "--format=%B", self.review_tip()))

    def test_successful_history_collection_receives_complete_trailer(self):
        self.publication(SECOND, b'"B"\n')

        self.assertIn(f"Project-Collection: {SOURCE} complete",
                      self.git("show", "-s", "--format=%B", self.review_tip()))


    def test_unrelated_default_branch_advance_preserves_observation(self):
        original_base = self.git("rev-parse", "HEAD")
        staging = str(Path.cwd().parent / "staging")

        def observation(source, history, temp_dir, collector):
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
                         f"M\t{INDEX}\nA\t{DIRECTORY}/{SECOND}")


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

        self.git("checkout", "-q", "main")
        self.publication(THIRD, b'"B"\n')
        self.assertEqual(self.review_tip(), tip)
        self.assertEqual(self.pr.call_args.args[2], tip)
        self.publication(THIRD, b'"C"\n')
        new_tip = self.review_tip()
        self.git("merge-base", "--is-ancestor", tip, new_tip)
        self.assertEqual(self.git("show", f"{new_tip}:{DIRECTORY}/{SECOND}"), '"B"')
        self.assertEqual(self.git("show", f"{new_tip}:{DIRECTORY}/{THIRD}"), '"C"')


    def add_shared_validation_dependency(self):
        path = Path("scripts/discovery_validation.py")
        path.write_text("# shared diagnostics v1\n")
        self.git("add", str(path))
        self.git("commit", "-qm", "Add shared validation dependency")
        self.git("push", "-q", "origin", "main")
        return path

    def test_changed_shared_validation_dependency_blocks_stale_pending_review(self):
        dependency = self.add_shared_validation_dependency()
        self.publication(SECOND, b'"B"\n')
        tip = self.review_tip()
        stale_checkout = self.git("rev-parse", "HEAD")
        dependency.write_text("# shared diagnostics v2\n")
        self.git("commit", "-qam", "Update shared validation dependency")
        self.git("push", "-q", "origin", "main")
        self.git("checkout", "-q", "--detach", stale_checkout)
        self.pr.reset_mock()
        with patch.object(review, "collect", side_effect=AssertionError("stale collector was invoked")) as collector:
            with self.assertRaisesRegex(review.UpdateError, "collector code on the default branch has changed"):
                review.publish(SOURCE)
        collector.assert_not_called()
        self.pr.assert_not_called()
        self.assertEqual(self.review_tip(), tip)

    def test_shared_validation_dependency_change_during_collection_blocks_publication(self):
        dependency = self.add_shared_validation_dependency()
        self.publication(SECOND, b'"B"\n')
        tip = self.review_tip()
        staging = str(Path.cwd().parent / "staging")
        self.git("-C", staging, "pull", "-q", "--ff-only", "origin", "main")
        self.pr.reset_mock()

        def observation(source, history, temp_dir, collector):
            Path(staging, dependency).write_text("# shared diagnostics v2\n")
            self.git("-C", staging, "add", str(dependency))
            self.git("-C", staging, "commit", "-qm", "Update shared validation dependency")
            self.git("-C", staging, "push", "-q", "origin", "main")
            return {THIRD: b'"C"\n'}

        with patch.object(review, "collect", side_effect=observation) as collector:
            with self.assertRaisesRegex(review.UpdateError, "collector or accepted history changed during collection"):
                review.publish(SOURCE)
        collector.assert_called_once()
        self.pr.assert_not_called()
        self.assertEqual(self.review_tip(), tip)


class ReviewSourceSettingsTest(unittest.TestCase):
    def test_legacy_source_works_without_discovery_dependencies(self):
        with patch.dict(sys.modules, {"collect_development_discovery": None}):
            self.assertEqual(review.source_settings(SOURCE)[0], review.PROJECT_COLLECTOR)

    def test_discovery_project_comes_from_registry(self):
        registry = SimpleNamespace(SOURCES={"discovery-source": {"project": "公表資料"}})
        with patch.dict(sys.modules, {"collect_development_discovery": registry}):
            self.assertEqual(review.source_settings("discovery-source"),
                             (review.DISCOVERY_COLLECTOR, "公表資料", review.DISCOVERY_CODE))
            with self.assertRaisesRegex(review.UpdateError, "Unknown source"):
                review.source_settings("unknown-source")


class ReviewPullRequestTest(unittest.TestCase):
    OLD = "1" * 40
    CURRENT = "2" * 40

    def open_review(self, commit, *, number=1, base="main", repo="owner/repo", author=review.BOT_NAME):
        return {
            "number": number,
            "head": {"sha": commit, "ref": REVIEW_BRANCH, "repo": {"full_name": repo}},
            "base": {"ref": base, "repo": {"full_name": "owner/repo"}},
            "user": {"login": author},
            "html_url": "https://example.org/1",
        }

    def github(self, responses):
        self.enterContext(patch.dict(os.environ, {
            "GITHUB_REPOSITORY": "owner/repo", "GITHUB_STEP_SUMMARY": "",
        }))
        self.wait = self.enterContext(patch.object(review, "sleep"))
        self.gh = self.enterContext(patch.object(review, "run", side_effect=map(json.dumps, responses)))
        self.refs = self.enterContext(patch.object(review, "branch_tips", return_value={REVIEW_REF: self.CURRENT}))
        self.merge_base = self.enterContext(patch.object(review, "git", return_value=self.OLD.encode()))

    def assert_only_read_pull_requests(self):
        self.assertTrue(self.gh.call_args_list)
        for call in self.gh.call_args_list:
            self.assertIn("GET", call.args)
            self.assertNotIn("POST", call.args)

    def test_retries_only_until_bot_pull_request_matches_the_pushed_head(self):
        stale = self.open_review(self.OLD)
        self.github([[stale], [stale], [self.open_review(self.CURRENT)]])
        review.ensure_pull_request(REVIEW_BRANCH, "main", self.CURRENT, "Title")
        self.assertEqual([call.args for call in self.wait.call_args_list], [(1,), (2,)])
        self.assertEqual(self.refs.call_count, 3)
        self.assert_only_read_pull_requests()

    def test_retries_a_pull_request_created_by_the_configured_app(self):
        slug = "urban-ledger-publisher"
        author = f"{slug}[bot]"
        stale = self.open_review(self.OLD, author=author)
        self.github([[stale], [self.open_review(self.CURRENT, author=author)]])
        with patch.dict(os.environ, {"DATA_PUBLISHER_APP_SLUG": slug}):
            review.ensure_pull_request(REVIEW_BRANCH, "main", self.CURRENT, "Title")

        self.wait.assert_called_once_with(1)
        self.assert_only_read_pull_requests()

    def test_does_not_retry_pull_requests_created_by_an_unrelated_app(self):
        self.github([[self.open_review(self.OLD, author="unrelated[bot]")]])
        with patch.dict(os.environ, {"DATA_PUBLISHER_APP_SLUG": "urban-ledger-publisher"}):
            with self.assertRaisesRegex(review.UpdateError, "existing pull request head changed"):
                review.ensure_pull_request(REVIEW_BRANCH, "main", self.CURRENT, "Title")

        self.wait.assert_not_called()
        self.assert_only_read_pull_requests()

    def test_stale_head_stops_when_the_remote_branch_moves(self):
        stale = self.open_review(self.OLD)
        self.github([[stale], [stale]])
        self.refs.side_effect = [{REVIEW_REF: self.CURRENT}, {REVIEW_REF: "3" * 40}]
        with self.assertRaisesRegex(review.UpdateError, "review branch changed"):
            review.ensure_pull_request(REVIEW_BRANCH, "main", self.CURRENT, "Title")
        self.wait.assert_called_once_with(1)
        self.assert_only_read_pull_requests()

    def test_disappearing_or_replaced_pull_request_is_never_reopened(self):
        stale = self.open_review(self.OLD)
        for replacement in ([], [self.open_review(self.CURRENT, number=2)]):
            with self.subTest(replacement=replacement):
                self.github([[stale], replacement])
                with self.assertRaisesRegex(review.UpdateError, "open pull request changed"):
                    review.ensure_pull_request(REVIEW_BRANCH, "main", self.CURRENT, "Title")
                self.wait.assert_called_once_with(1)
                self.assert_only_read_pull_requests()

    def test_wrong_target_or_non_bot_pull_request_is_not_retried(self):
        for options in ({"base": "other"}, {"repo": "another/repo"}, {"author": "person"}):
            with self.subTest(options=options):
                self.github([[self.open_review(self.OLD, **options)]])
                with self.assertRaisesRegex(review.UpdateError, "existing pull request .* changed"):
                    review.ensure_pull_request(REVIEW_BRANCH, "main", self.CURRENT, "Title")
                self.wait.assert_not_called()
                self.assert_only_read_pull_requests()

    def test_unrelated_reported_head_is_not_retried(self):
        self.github([[self.open_review(self.OLD)]])
        self.merge_base.return_value = ("0" * 40).encode()
        with self.assertRaisesRegex(review.UpdateError, "existing pull request head changed"):
            review.ensure_pull_request(REVIEW_BRANCH, "main", self.CURRENT, "Title")
        self.wait.assert_not_called()
        self.assert_only_read_pull_requests()

    def test_stale_github_response_retry_has_a_limit(self):
        self.github([[self.open_review(self.OLD)]] * 5)
        with self.assertRaisesRegex(review.UpdateError, "has not updated the existing pull request head"):
            review.ensure_pull_request(REVIEW_BRANCH, "main", self.CURRENT, "Title")
        self.assertEqual([call.args for call in self.wait.call_args_list], [(1,), (2,), (4,), (8,)])
        self.assert_only_read_pull_requests()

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
