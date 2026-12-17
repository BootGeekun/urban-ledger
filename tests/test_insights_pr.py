from contextlib import chdir
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import insights_pr as review
from insights.inputs import DATASETS


CATALOG = Path(review.CATALOG.decode())
AREAS = CATALOG.parent / "areas"
VERSION = "a" * 64
NEXT_VERSION = "b" * 64
SUMMARY = {"total": 986, "changed": 1, "removed": 0, "withdrawn": 0, "withheld": 1,
           "version": NEXT_VERSION, "coverage": {"common": 985, "sell": 913, "buy": 911, "move": 984},
           "evidenceCounts": {"plan_revisions": 2}, "planRevisionDistricts": 7,
           "payloadBytes": 8500, "catalogBytes": 500}


class InsightsTreeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        review.git("init", "--quiet", "--initial-branch=main")
        review.git("config", "user.name", "Insights test")
        review.git("config", "user.email", "test@example.com")
        review.git("config", "commit.gpgsign", "false")
        AREAS.mkdir(parents=True)
        (AREAS / "13101.json").write_text("{}\n")
        Path("unrelated.txt").write_text("tracked\n")
        self.write_catalog(VERSION)
        review.git("add", "--all")
        review.git("commit", "--quiet", "-m", "Initial release")
        self.base = review.sha(review.git("rev-parse", "HEAD"))

    def write_catalog(self, version):
        CATALOG.write_text(json.dumps({"version": version}) + "\n")

    def test_unchanged_tree_needs_no_review(self):
        tree = review.prepare_tree(self.base)
        self.assertFalse(review.verify_tree(self.base, tree, {"changed": 0, "removed": 0, "version": VERSION}))

    def test_reproduce_catalog_only_change_in_sparse_checkout(self):
        review.git("sparse-checkout", "set", str(CATALOG.parent))
        self.write_catalog(NEXT_VERSION)
        tree = review.prepare_tree(self.base)
        self.assertEqual(review.prepare_tree(self.base), tree)
        self.assertTrue(review.verify_tree(self.base, tree, {"changed": 0, "removed": 0, "version": NEXT_VERSION}))
        self.assertEqual(review.git("diff", "--cached", "--name-only"), b"")

    def test_count_added_and_removed_regions_separately(self):
        (AREAS / "13101.json").unlink()
        (AREAS / "13102.json").write_text("{}\n")
        self.write_catalog(NEXT_VERSION)
        tree = review.prepare_tree(self.base)
        self.assertTrue(review.verify_tree(self.base, tree, {"changed": 1, "removed": 1, "version": NEXT_VERSION}))
        with self.assertRaisesRegex(review.UpdateError, "summary does not match"):
            review.verify_tree(self.base, tree, {"changed": 2, "removed": 1, "version": NEXT_VERSION})

    def test_reject_changes_outside_the_publication_contract(self):
        (AREAS / "draft.json").write_text("{}\n")
        with self.assertRaisesRegex(review.UpdateError, "Unexpected file"):
            review.prepare_tree(self.base)

    def test_reject_unrelated_path_in_an_already_prepared_tree(self):
        Path("unrelated.txt").write_text("changed\n")
        review.git("add", "unrelated.txt")
        tree = review.sha(review.git("write-tree"))
        with self.assertRaisesRegex(review.UpdateError, "Unexpected file"):
            review.verify_tree(self.base, tree, {"changed": 0, "removed": 0, "version": VERSION})

    def test_reject_symlinks_in_allowed_paths(self):
        (AREAS / "13102.json").symlink_to("13101.json")
        self.write_catalog(NEXT_VERSION)
        tree = review.prepare_tree(self.base)
        with self.assertRaisesRegex(review.UpdateError, "Unexpected file mode"):
            review.verify_tree(self.base, tree, {"changed": 1, "removed": 0, "version": NEXT_VERSION})

    def test_recover_a_verified_orphan_after_an_unrelated_main_advance(self):
        self.enterContext(patch.dict(os.environ, GITHUB_REPOSITORY="example/urban-ledger", BASE_BRANCH="main"))
        publisher = review.InsightsReview(NEXT_VERSION)
        self.write_catalog(NEXT_VERSION)
        old_tree = review.prepare_tree(self.base)
        trailer = publisher.trailer(self.base, old_tree)
        tip = review.review_commit(self.base, old_tree, f"{review.TITLE}\n\n{trailer}\n")
        self.write_catalog(VERSION)
        Path("unrelated.txt").write_text("Unrelated change on main\n")
        review.git("add", "--", "unrelated.txt")
        review.git("commit", "--quiet", "-m", "Advance main")
        new_base = review.sha(review.git("rev-parse", "HEAD"))
        self.write_catalog(NEXT_VERSION)
        tree = review.prepare_tree(new_base)
        self.assertNotEqual(old_tree, tree)
        other_commit = {"parents": [{"sha": self.base}], "tree": {"sha": old_tree}, "message": trailer}
        comparison = {"status": "ahead", "merge_base_commit": {"sha": self.base}}
        pr = {"head": {"sha": tip}, "html_url": "https://example.com/review"}
        summary = {**SUMMARY, "changed": 0}
        with (patch.object(publisher, "verify_base"),
              patch.object(publisher, "open_pr", return_value=None),
              patch.object(publisher, "latest_closed_review", return_value=None),
              patch.object(publisher, "branch_tip", return_value=tip),
              patch.object(publisher, "api", side_effect=(other_commit, comparison, pr)) as api,
              patch.object(publisher, "remote_git") as remote,
              patch.object(review, "review_commit") as make_commit,
              patch.object(review, "report")):
            publisher.submit(new_base, tree, summary)
        remote.assert_called_once_with("fetch", "--no-tags", "--no-write-fetch-head", "--depth=2", "--filter=blob:none",
                                       publisher.repository, tip)
        make_commit.assert_not_called()
        self.assertEqual(api.call_args_list[:2], [call(f"git/commits/{tip}"),
                                                  call(f"compare/{self.base}...{new_base}", "per_page=1")])
        self.assertEqual(api.call_args.kwargs["method"], "POST")

    def test_reject_an_orphan_if_main_changed_the_previous_publication(self):
        self.enterContext(patch.dict(os.environ, GITHUB_REPOSITORY="example/urban-ledger", BASE_BRANCH="main"))
        publisher = review.InsightsReview(NEXT_VERSION)
        self.write_catalog(NEXT_VERSION)
        old_tree = review.prepare_tree(self.base)
        trailer = publisher.trailer(self.base, old_tree)
        tip = review.review_commit(self.base, old_tree, f"{review.TITLE}\n\n{trailer}\n")
        self.write_catalog("c" * 64)
        review.git("add", "--", str(CATALOG))
        review.git("commit", "--quiet", "-m", "Adopt another publication")
        new_base = review.sha(review.git("rev-parse", "HEAD"))
        self.write_catalog(NEXT_VERSION)
        tree = review.prepare_tree(new_base)
        commit = {"parents": [{"sha": self.base}], "tree": {"sha": old_tree}, "message": trailer}
        comparison = {"status": "ahead", "merge_base_commit": {"sha": self.base}}
        with (patch.object(publisher, "api", side_effect=(commit, comparison)),
              patch.object(publisher, "remote_git") as remote):
            self.assertFalse(publisher.matches_unsubmitted(tip, new_base, tree, {**SUMMARY, "changed": 0}))
        self.assertEqual(remote.call_args.args[0], "fetch")


class InsightsSubmissionTests(unittest.TestCase):
    def setUp(self):
        self.base = "1" * 40
        self.tree = "2" * 40
        self.head = "3" * 40
        self.enterContext(patch.dict(os.environ, GITHUB_REPOSITORY="example/urban-ledger", BASE_BRANCH="main"))
        self.review = review.InsightsReview(NEXT_VERSION)
        self.trailer = f"Regional-Insights: {NEXT_VERSION} {self.base} {self.tree}"
        self.pr = {"head": {"sha": self.head}, "html_url": "https://example.com/review"}
        self.verify_base = self.enterContext(patch.object(self.review, "verify_base"))
        self.open_pr = self.enterContext(patch.object(self.review, "open_pr", return_value=None))
        self.closed_pr = self.enterContext(patch.object(self.review, "latest_closed_review", return_value=None))
        self.branch_tip = self.enterContext(patch.object(self.review, "branch_tip"))
        self.push = self.enterContext(patch.object(self.review, "remote_git"))
        self.api = self.enterContext(patch.object(self.review, "api", return_value=self.pr))
        self.enterContext(patch.object(review, "report"))

    def test_branch_creation_requires_an_empty_lease(self):
        self.branch_tip.side_effect = (None, self.head)
        with patch.object(review, "review_commit", return_value=self.head) as make_commit:
            self.review.submit(self.base, self.tree, SUMMARY)
        self.assertEqual(self.review.branch, f"insights/regional-{NEXT_VERSION}")
        self.assertNotEqual(self.review.branch, review.InsightsReview(VERSION).branch)
        make_commit.assert_called_once_with(self.base, self.tree, f"{review.TITLE}\n\n{self.trailer}\n")
        self.push.assert_called_once_with("push", f"--force-with-lease={self.review.ref}:",
                                          self.review.repository, f"{self.head}:{self.review.ref}")
        self.assertEqual(self.api.call_args.kwargs["method"], "POST")

    def test_open_review_keeps_the_current_human_edited_branch_across_main_advances(self):
        self.open_pr.return_value = self.pr
        self.branch_tip.return_value = self.head
        new_base, new_tree = "4" * 40, "5" * 40
        self.review.submit(new_base, new_tree, SUMMARY)
        self.verify_base.assert_called_once_with(new_base)
        self.push.assert_not_called()
        self.api.assert_not_called()

    def test_existing_branch_is_reused_only_for_the_exact_proposal(self):
        self.branch_tip.return_value = self.head
        self.api.return_value = {"tree": {"sha": "4" * 40}, "parents": [{"sha": self.base}],
                                 "message": self.trailer}
        with self.assertRaisesRegex(review.UpdateError, "contains other changes"):
            self.review.submit(self.base, self.tree, SUMMARY)
        self.push.assert_not_called()

    def test_retry_can_open_review_after_exact_branch_was_created(self):
        self.branch_tip.return_value = self.head
        commit = {"tree": {"sha": self.tree}, "parents": [{"sha": self.base}],
                  "message": self.trailer}
        self.api.side_effect = (commit, self.pr)
        self.review.submit(self.base, self.tree, SUMMARY)
        self.push.assert_not_called()
        self.assertEqual(self.api.call_args.kwargs["method"], "POST")

    def test_old_unsubmitted_branch_cannot_be_overwritten(self):
        self.branch_tip.return_value = self.head
        commit = {"tree": {"sha": self.tree}, "parents": [{"sha": self.base}], "message": self.trailer}
        self.api.side_effect = (commit, {"status": "diverged", "merge_base_commit": {"sha": "6" * 40}})
        new_base = "4" * 40
        with self.assertRaisesRegex(review.UpdateError, "contains other changes"):
            self.review.submit(new_base, "5" * 40, SUMMARY)
        self.push.assert_not_called()
        self.assertEqual(self.api.call_args_list, [call(f"git/commits/{self.head}"),
                                                  call(f"compare/{self.base}...{new_base}", "per_page=1")])

    def test_advanced_main_stops_before_branch_creation(self):
        self.verify_base.side_effect = review.UpdateError("main advanced")
        with self.assertRaisesRegex(review.UpdateError, "main advanced"):
            self.review.submit(self.base, self.tree, SUMMARY)
        self.open_pr.assert_not_called()
        self.push.assert_not_called()

    def test_closed_review_is_not_recreated_after_an_unrelated_main_advance(self):
        self.branch_tip.return_value = None
        self.closed_pr.return_value = self.pr
        new_base, new_tree = "4" * 40, "5" * 40
        self.review.submit(new_base, new_tree, SUMMARY)
        self.verify_base.assert_called_once_with(new_base)
        self.push.assert_not_called()
        self.api.assert_not_called()


class InsightsSummaryTests(unittest.TestCase):
    def test_report_shows_coverage_capacity_and_recorded_changes(self):
        body = review.details(SUMMARY, "1" * 40)
        self.assertIn("更新 1 地域", body)
        self.assertIn("保留 1 地域", body)
        self.assertIn("地域共通 985 地域、売却 913 地域、購入 911 地域、引っ越し 984 地域、土地活用 0 地域", body)
        self.assertIn("合計 9,000 バイト（地域 8,500 バイト、目録 500 バイト）", body)
        self.assertIn("2 地域の 7 地区に記載変更", body)
        self.assertIn("月次処理のAI利用料は0円", body)

    def test_citation_summary_rejects_extra_text_in_public_counts_and_codes(self):
        file = Path(self.enterContext(TemporaryDirectory())) / "summary.json"
        rows = {key: {"previous": 2, "current": 1, "lost": ["27127"]} for key in review.basis.BASIS}
        data = {**SUMMARY, "citationCoverage": {"status": "compared", "rows": rows}}
        file.write_text(json.dumps(data))
        self.assertIn("成約単価 | 2 | 1 | 1（27127）", review.details(review.read_summary(file), "1" * 40))
        for edit in ({"lost": ["27127\n@invalid"]}, {"lost": ["27127", "27127"]}, {"previous": 1, "lost": ["13121", "27127"]},
                     {"previous": -1}, {"current": True}, {"current": "test"}):
            bad = {**rows["condo"], **edit}
            with self.subTest(edit=edit):
                rows["people"] = bad
                file.write_text(json.dumps(data))
                with self.assertRaisesRegex(review.UpdateError, "Invalid citation coverage"):
                    review.read_summary(file)

    def test_validate_summary_without_recorded_changes(self):
        directory = self.enterContext(TemporaryDirectory())
        file = Path(directory) / "summary.json"
        no_changes = {**SUMMARY, "evidenceCounts": {}, "planRevisionDistricts": 0}
        file.write_text(json.dumps(no_changes))
        self.assertEqual(review.read_summary(file), no_changes)

        file.write_text(json.dumps({**no_changes, "planRevisionDistricts": 7}))
        with self.assertRaisesRegex(review.UpdateError, "Invalid regional insights update summary"):
            review.read_summary(file)


class InsightsWorkflowTests(unittest.TestCase):
    def test_sparse_checkout_covers_every_offline_source(self):
        text = (ROOT / ".github/workflows/update-regional-insights.yml").read_text()
        checkout = text.split("sparse-checkout: |\n", 1)[1].split("      - name:", 1)[0]
        included = {line.strip() for line in checkout.splitlines()}
        required = {"scripts", "data/reference", "data/published/regional-insights"}
        required.update(f"data/published/{dataset}" for dataset in DATASETS)
        self.assertLessEqual(required, included)

    def test_publishing_workflow_transfers_only_a_verified_tree_id(self):
        text = (ROOT / ".github/workflows/update-regional-insights.yml").read_text()
        generate, publish = text.split("\n  publish:\n", 1)
        self.assertIn("default: true", generate)
        self.assertNotIn("secrets.", generate)
        self.assertNotIn("artifact", text)
        self.assertNotIn("contents: write", publish.split("    steps:", 1)[0])
        self.assertIn("environment: data-publisher", publish)
        self.assertLess(publish.index("--expected-tree"), publish.index("private-key:"))
        self.assertIn("GH_TOKEN: ${{ steps.publisher-token.outputs.token }}", publish)


if __name__ == "__main__":
    unittest.main()
