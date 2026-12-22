import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import data_admission as policy
import admission_readiness as readiness
import refresh_publication as refresh


REPO = "owner/ledger"
BASE = "b" * 40
HEAD = "c" * 40
SOURCE = "tokyo-eia"
BRANCH = "automation/project-history-" + SOURCE


class DataAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.output = Path(self.enterContext(TemporaryDirectory())) / "output"
        self.env = {
            "GITHUB_REPOSITORY": REPO, "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": BASE,
            "GITHUB_EVENT_NAME": "workflow_run", "GITHUB_OUTPUT": str(self.output),
            "DATA_PUBLISHER_APP_ID": "321", "DATA_PUBLISHER_BOT_ID": "123",
        }
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.event = {"repository": {"full_name": REPO, "default_branch": "main"}, "action": "completed",
                      "workflow_run": {"id": 5, "head_sha": HEAD, "run_attempt": 1}}
        self.run = {
            "path": ".github/workflows/verify-public-data.yml", "workflow_id": 7, "status": "completed",
            "conclusion": "success", "head_repository": {"full_name": REPO}, "event": "pull_request",
            "actor": {"type": "Bot", "id": 123}, "triggering_actor": {"id": 123}, "run_attempt": 1,
            "head_branch": BRANCH, "head_sha": HEAD,
            "pull_requests": [{"base": {"sha": BASE}, "head": {"sha": HEAD}, "number": 2}],
        }
        self.pr = {
            "state": "open", "draft": False, "merged": False, "mergeable": True, "mergeable_state": "clean",
            "user": {"id": 123}, "commits": 1, "comments": 0, "review_comments": 0,
            "requested_teams": [], "requested_reviewers": [], "labels": [], "assignees": [],
            "head": {"ref": BRANCH, "repo": {"full_name": REPO}, "sha": HEAD},
            "base": {"ref": "main", "repo": {"full_name": REPO}, "sha": BASE},
        }
        self.commit = {"parents": [{"sha": BASE}], "message": f"Title\n\nProject-Collection: {SOURCE} complete"}
        self.rule = {"strict_required_status_checks_policy": True, "required_status_checks": [
            {"context": "Verify public data", "integration_id": 15368}]}
        self.responses = {
            "actions/runs/5": self.run, "actions/workflows/verify-public-data.yml": {"id": 7},
            "pulls/2": self.pr, "git/commits/" + HEAD: self.commit,
            "git/ref/heads/main": {"object": {"sha": BASE}}, "pulls/2/reviews?per_page=1": [],
            "rules/branches/main": [{"type": "required_status_checks", "parameters": self.rule}],
            "git/matching-refs/heads/" + BRANCH: [],
        }
        self.writes = []
        self.enterContext(patch.object(policy, "api", side_effect=self.api))
        self.git = self.enterContext(patch.object(policy, "git", side_effect=self.git_response))
        self.check = self.enterContext(patch.object(policy, "check_project"))

    def api(self, path, **fields):
        if fields:
            self.writes.append((path, fields))
            return {"merged": True}
        return self.responses[path]

    @staticmethod
    def git_response(command, *args):
        if command == "fetch":
            return b""
        if command == "rev-parse":
            return (BASE if args[0] == "HEAD" else HEAD).encode()
        raise AssertionError(command)

    def qualify(self):
        os.environ["ROUTINE_DATA_MERGE"] = "enabled"
        policy.process(self.event, merge=False)
        token = self.output.read_text().strip().removeprefix("candidate=")
        os.environ.update(ASSESSED_CANDIDATE=token, ROUTINE_DATA_MERGE="enabled")

    def test_read_only_by_default_and_exact_head_only_after_second_check(self):
        self.qualify()
        self.assertEqual(self.writes, [])
        self.check.assert_called_once_with(SOURCE, BASE, HEAD)
        self.git.reset_mock()
        policy.process(self.event, merge=True)
        self.assertEqual(self.writes, [("pulls/2/merge", {"sha": HEAD, "merge_method": "squash"})])
        self.git.assert_not_called()

    def test_mergeability_computation_is_bounded(self):
        with patch.object(policy, "sleep") as wait, patch.dict(self.pr, mergeable=None):
            with self.assertRaisesRegex(policy.Hold, "not ready"):
                policy.process(self.event, merge=False)
            self.assertEqual(wait.call_count, 3)
        self.assertFalse(self.output.exists())

    def test_disabled_or_non_strict_preflight_never_emits_a_binding(self):
        self.assertIn("自動マージが無効", policy.process(self.event, merge=False))
        self.assertFalse(self.output.exists())
        os.environ["ROUTINE_DATA_MERGE"] = "enabled"
        self.rule["strict_required_status_checks_policy"] = False
        self.assertIn("未設定", policy.process(self.event, merge=False))
        self.assertFalse(self.output.exists())
        self.assertEqual(self.writes, [])

    def test_second_queued_publication_cannot_use_an_earlier_main(self):
        self.qualify()
        first = os.environ["ASSESSED_CANDIDATE"]
        other = "d" * 40
        self.responses["pulls/3/reviews?per_page=1"] = []
        self.responses["pulls/3"] = self.pr
        self.responses["git/commits/" + other] = self.commit
        self.responses["actions/runs/6"] = self.run
        with (patch.dict(self.run, head_sha=other, pull_requests=[
                {"number": 3, "head": {"sha": other}, "base": {"sha": BASE}}]),
              patch.dict(self.pr["head"], sha=other),
              patch.dict(self.event["workflow_run"], id=6, head_sha=other)):
            self.output.unlink()
            with patch.object(policy, "assess"):
                self.qualify()
            second = os.environ["ASSESSED_CANDIDATE"]
        os.environ["ASSESSED_CANDIDATE"] = first
        policy.process(self.event, merge=True)
        self.responses["git/ref/heads/main"]["object"]["sha"] = "e" * 40
        os.environ["ASSESSED_CANDIDATE"] = second
        with (patch.dict(self.run, head_sha=other, pull_requests=[
                {"number": 3, "head": {"sha": other}, "base": {"sha": BASE}}]),
              patch.dict(self.pr["head"], sha=other),
              patch.dict(self.event["workflow_run"], id=6, head_sha=other)):
            with self.assertRaisesRegex(policy.Hold, "再検証"):
                policy.process(self.event, merge=True)
            with patch.dict(self.pr, comments=1), self.assertRaisesRegex(policy.Hold, "human review"):
                policy.process(self.event, merge=True)
        self.assertEqual(self.writes, [("pulls/2/merge", {"sha": HEAD, "merge_method": "squash"})])

    def test_manual_readiness_reports_both_axes_but_cannot_authorize_any_merge(self):
        os.environ.update(ROUTINE_DATA_MERGE="enabled", GITHUB_EVENT_NAME="workflow_dispatch")
        pulls = [dict(self.pr, number=2), dict(self.pr, number=3, head={**self.pr["head"], "repo": None})]
        self.responses["actions/workflows/verify-public-data.yml/runs?event=pull_request"
                       f"&head_sha={HEAD}&per_page=2"] = {"total_count": 1, "workflow_runs": [self.run]}
        with (patch.object(readiness, "api", side_effect=self.api),
              patch.object(readiness, "git", side_effect=[BASE.encode(), HEAD.encode(), BASE.encode()] * 3)):
            report = readiness.report(REPO, BASE, pulls)
            self.assertIn("通常更新の候補", report)
            self.assertIn("提出条件に一致", report)
            self.assertNotIn("#3", report)
            self.check.side_effect = policy.ProjectReviewRequired("Project facts changed")
            with patch.dict(self.pr, labels=[{}]):
                report = readiness.report(REPO, BASE, pulls)
                self.assertIn("Project facts changed", report)
                self.assertIn("レビュー", report)
            with patch.dict(self.run, actor={"id": 41898282}):
                self.assertIn("専用App以外", readiness.report(REPO, BASE, pulls))
        self.assertFalse(self.output.exists())
        self.assertEqual(self.writes, [])

    def test_local_preview_cannot_produce_merge_permission(self):
        self.git.side_effect = [HEAD.encode(), BASE.encode()]
        self.assertIn("通常更新の候補", policy.preview(BRANCH))
        self.assertEqual(self.writes, [])
        self.assertFalse(self.output.exists())

    def test_no_implicit_merge_permission(self):
        self.qualify()
        for key, value in (("ROUTINE_DATA_MERGE", ""), ("ASSESSED_CANDIDATE", "2:" + HEAD),
                           ("DATA_PUBLISHER_BOT_ID", ""), ("DATA_PUBLISHER_APP_ID", ""),
                           ("GITHUB_EVENT_NAME", "workflow_dispatch"), ("GITHUB_REF", "refs/heads/other")):
            with self.subTest(key=key), patch.dict(os.environ, {key: value}), self.assertRaises(policy.Hold):
                policy.process(self.event, merge=True)
        self.assertEqual(self.writes, [])

    def test_stale_forked_untrusted_failed_or_held_candidate_is_never_merged(self):
        self.qualify()
        for obj, changes in (
            (self.run, {"event": "push", "conclusion": "action_required", "head_sha": BASE, "workflow_id": 8,
                        "head_repository": {"full_name": "other/ledger"}, "head_branch": "automation/fake",
                        "actor": {"type": "Bot", "id": 41898282}, "triggering_actor": {"id": 99},
                        "path": ".github/workflows/unrelated.yml", "run_attempt": 2, "pull_requests": []}),
            (self.pr, {"comments": 1, "labels": [{}], "requested_teams": [{}], "requested_reviewers": [{}],
                       "user": {"id": 55}, "mergeable": None, "mergeable_state": "blocked", "draft": True,
                       "merged": True, "state": "closed", "commits": 2}),
            (self.pr["head"], {"sha": "a" * 40, "repo": {"full_name": "other/ledger"}, "ref": "user/patch"}),
            (self.pr["base"], {"sha": "a" * 40, "ref": "other"}),
            (self.commit, {"parents": [{"sha": BASE}, {"sha": HEAD}], "message": "Unattested collection"}),
            (self.rule, {"strict_required_status_checks_policy": False, "required_status_checks": [
                {"context": "Verify public data", "integration_id": 1}]}),
            (self.responses, {"pulls/2/reviews?per_page=1": [{}], "git/ref/heads/main": {"object": {"sha": HEAD}}}),
        ):
            for key, value in changes.items():
                with self.subTest(change=key), patch.dict(obj, {key: value}), patch.object(policy, "sleep"), self.assertRaises(policy.Hold):
                    policy.process(self.event, merge=True)
        self.assertEqual(self.writes, [])

    def test_failed_assessment_produces_no_binding(self):
        self.check.side_effect = policy.ProjectReviewRequired("Project facts changed")
        with self.assertRaisesRegex(policy.Hold, "Project facts changed"):
            policy.process(self.event, merge=False)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.writes, [])

    def test_statistics_needs_an_exact_matching_source_trailer(self):
        self.pr["head"]["ref"] = self.run["head_branch"] = "automation/retail-rent-review"
        with self.assertRaisesRegex(policy.Hold, "source revision"):
            policy.process(self.event, merge=False)
        self.commit["message"] = f"Title\n\nSource-Update: retail-rent {'a' * 64} {BASE}"
        with patch.object(policy, "check_statistics") as check:
            policy.process(self.event, merge=False)
        check.assert_called_once_with("retail-rent", BASE, HEAD)
        self.check.assert_not_called()

    def test_resubmitted_statistics_stay_on_hold_even_if_the_revision_is_identical(self):
        self.pr["head"]["ref"] = self.run["head_branch"] = "automation/retail-rent-review"
        self.pr["commits"] = 2
        previous = "d" * 40
        trailer = f"Source-Update: retail-rent {'a' * 64} {BASE}"
        self.responses["git/commits/" + previous] = {
            "parents": [{"sha": BASE}], "message": f"Title\n\n{trailer}"}
        self.commit.update(parents=[{"sha": previous}, {"sha": BASE}],
                           message=f"Title\n\n{trailer} {previous}")
        with self.assertRaisesRegex(policy.Hold, "自動再検証以外.*最新の差分"):
            policy.process(self.event, merge=False)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.writes, [])

    def test_fetched_head_must_match_verified_head(self):
        self.git.side_effect = [b"", ("f" * 40).encode()]
        with self.assertRaisesRegex(policy.Hold, "changed"):
            policy.process(self.event, merge=False)
        self.check.assert_not_called()

    def test_writer_does_not_download_artifacts_or_checkout_candidate(self):
        workflow = (ROOT / ".github/workflows/admit-data-update.yml").read_text()
        self.assertNotIn("pull_request_target", workflow)
        self.assertNotIn("download-artifact", workflow)
        workflow, recovery = workflow.split("\n  refresh:\n")
        self.assertNotIn("secrets.", workflow)
        self.assertIn("ref: ${{ github.sha }}", recovery)
        self.assertIn("needs: [assess, merge]", recovery)
        self.assertIn("needs.merge.outputs.refresh", recovery)
        self.assertIn("needs.assess.outputs.refresh", recovery)
        self.assertIn("queue: max", recovery)
        self.assertNotIn("--merge", recovery)
        self.assertEqual(workflow.count("ref: ${{ github.sha }}"), 2)
        read, write = workflow.split("\n  merge:\n")
        self.assertNotIn(": write", read)
        self.assertIn("needs: assess", write)
        self.assertIn("vars.ROUTINE_DATA_MERGE == 'enabled'", write)
        self.assertIn("needs.assess.outputs.candidate", write)
        self.assertIn("contents: write", write)
        self.assertIn("queue: max", write)
        self.assertIn("github.event_name == 'workflow_run'", write)
        manual, assess = read.split("\n  assess:\n")
        self.assertIn("workflow_dispatch", manual)
        self.assertIn("admission_readiness.py", manual)
        self.assertNotIn("outputs:", manual)
        self.assertIn("github.event_name == 'workflow_run'", assess)

    def advance(self):
        latest = "d" * 40
        self.pr["base"]["sha"] = self.responses["git/ref/heads/main"]["object"]["sha"] = latest
        self.pr["mergeable_state"] = "behind"
        return latest

    def test_github_can_report_behind_while_the_pr_base_is_still_old(self):
        self.qualify()
        live = "d" * 40
        self.responses["git/ref/heads/main"]["object"]["sha"] = live
        self.pr["mergeable_state"] = "behind"
        os.environ["GITHUB_SHA"] = live
        for writer in (False, True):
            with self.assertRaises(policy.Behind) as stale:
                policy.process(self.event, merge=writer)
            self.assertEqual(stale.exception.candidate.base, BASE)
        self.assertEqual(self.writes, [])

    def test_only_remove_the_exact_merged_head_if_no_open_pr_depends_on_it(self):
        self.qualify()
        ref = "refs/heads/" + BRANCH
        tip = {"sha": HEAD}
        self.responses["git/matching-refs/heads/" + BRANCH] = [{"ref": ref, "object": tip}]
        as_base = f"pulls?state=open&base={BRANCH}&per_page=1"
        as_head = f"pulls?state=open&head=owner:{BRANCH}&per_page=1"
        self.responses.update({as_base: [], as_head: []})
        with patch.object(policy, "remote_git") as push:
            with patch.dict(tip, sha="d" * 40):
                policy.process(self.event, merge=True)
            for key in (as_base, as_head):
                with patch.dict(self.responses, {key: [{"number": 7}]}):
                    policy.process(self.event, merge=True)
            push.assert_not_called()
            policy.process(self.event, merge=True)
            push.assert_called_once_with("push", f"--force-with-lease={ref}:{HEAD}", "origin", ":" + ref)
            push.side_effect = policy.UpdateError("stale lease")
            self.assertIn("削除を要確認", policy.process(self.event, merge=True))

    def test_stale_approval_only_requests_reassessment_and_never_writes(self):
        self.qualify()
        self.advance()
        self.output.unlink()
        for writer in (False, True):
            with self.assertRaises(policy.Behind) as stale:
                policy.process(self.event, merge=writer)
            policy.request_refresh(stale.exception.candidate, writer)
            self.assertEqual(self.output.read_text().strip(), "refresh=" + os.environ["ASSESSED_CANDIDATE"])
            self.output.unlink()
        for key in ("ROUTINE_DATA_MERGE", "ASSESSED_CANDIDATE"):
            with patch.dict(os.environ, {key: ""}), self.assertRaises(policy.Hold):
                policy.request_refresh(stale.exception.candidate, True)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.writes, [])

    def test_refresh_preflight_and_publication_recheck_the_exact_proposal(self):
        self.qualify()
        new_base, updated = self.advance(), "e" * 40
        os.environ.update(REFRESH_CANDIDATE=os.environ["ASSESSED_CANDIDATE"])
        self.output.unlink()
        self.enterContext(patch.object(refresh, "api", side_effect=self.api))
        with (patch.object(refresh, "assess") as assess,
              patch.object(refresh, "prepare_commit", return_value=updated) as build):
            refresh.prepare(self.event)
            assess.assert_called_once_with(policy.Candidate(2, SOURCE, BASE, HEAD), refresh_to=new_base)
            build.assert_called_once_with(SOURCE, BASE, HEAD, new_base)
        self.assertEqual(self.output.read_text().strip(), f"revision={new_base}:{updated}")
        os.environ.update(REFRESH_REVISION=f"{new_base}:{updated}", PUBLISHER_TOKEN="publisher")
        with patch.object(refresh, "git", side_effect=[HEAD.encode(), new_base.encode(), b""]) as push:
            for key, value in (("comments", 1), ("labels", [{}]), ("draft", True), ("state", "closed")):
                with patch.dict(self.pr, {key: value}), self.assertRaises(policy.Hold):
                    refresh.publish(self.event)
            with patch.dict(os.environ, {"GITHUB_RUN_ATTEMPT": "2"}), self.assertRaises(policy.Hold):
                refresh.publish(self.event)
            with patch.dict(os.environ, {"PUBLISHER_TOKEN": ""}), self.assertRaises(policy.Hold):
                refresh.publish(self.event)
            with patch.dict(self.rule, strict_required_status_checks_policy=False), self.assertRaises(policy.Hold):
                refresh.publish(self.event)
            push.assert_not_called()
            refresh.publish(self.event)
            self.assertIn(f"--force-with-lease=refs/heads/{BRANCH}:{HEAD}", push.call_args.args)
            self.assertIn(f"{updated}:refs/heads/{BRANCH}", push.call_args.args)
            self.assertNotIn("refs/heads/main", push.call_args.args)
        self.assertEqual(self.writes, [])

    def test_only_new_app_ci_and_identical_delta_can_authorize_a_refresh(self):
        latest, updated = "d" * 40, "e" * 40
        self.pr["commits"] = 2
        self.pr["head"]["sha"] = updated
        self.pr["base"]["sha"] = self.responses["git/ref/heads/main"]["object"]["sha"] = latest
        os.environ["GITHUB_SHA"] = latest
        self.responses["git/commits/" + updated] = {
            "parents": [{"sha": HEAD}, {"sha": latest}],
            "message": f"Title\n\nRoutine-Refresh: {HEAD} {latest}\nProject-Collection: {SOURCE} complete"}
        with self.assertRaises(policy.Hold):
            self.qualify()  # verification still refers to the previous tip
        self.run["head_sha"] = self.event["workflow_run"]["head_sha"] = updated
        self.run["pull_requests"][0].update(head={"sha": updated}, base={"sha": latest})
        self.git.side_effect = [b"", updated.encode(), latest.encode()] * 2
        with patch.object(policy, "verify_step", side_effect=policy.UnsafeRefresh("changed")), self.assertRaises(policy.Hold):
            self.qualify()
        self.assertFalse(self.output.exists())
        with patch.object(policy, "verify_step") as verify:
            self.qualify()
            verify.assert_called_once_with(SOURCE, BASE, HEAD, latest, updated)
        self.check.assert_called_once_with(SOURCE, latest, updated)
        policy.process(self.event, merge=True)
        self.assertEqual(self.writes, [("pulls/2/merge", {"sha": updated, "merge_method": "squash"})])

    def test_refresh_bound_and_missing_marker_are_holds(self):
        self.responses["git/commits/" + HEAD] = {
            "parents": [{"sha": "d" * 40}, {"sha": BASE}], "message": "Ordinary second change"}
        for commits in (2, policy.MAX_REFRESHES + 2):
            with patch.dict(self.pr, commits=commits), self.assertRaises(policy.Hold):
                policy.process(self.event, merge=False)
        limit = policy.Candidate(2, SOURCE, BASE, HEAD, ((BASE, HEAD),) * policy.MAX_REFRESHES)
        with self.assertRaisesRegex(policy.Hold, "上限"):
            policy.request_refresh(limit, False)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.writes, [])


if __name__ == "__main__":
    unittest.main()
