"""Local admission, official re-fetch and incident closure. Never writes to GitHub."""

from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import discovery_aichi as aichi
import repair_collector as repair
import repair_followup as follow
import repair_source as source
import report_data_defect as report
from test_collector_repair import BASE, EVIDENCE, EXAMPLE, PROBE, TIP, IsolatedTest, proposal, response

TREE, MERGED = "e" * 40, "f" * 40
BOT = {"login": "urban-ledger-repair-publisher[bot]", "id": 371019319, "type": "Bot"}
WRITER = {"id": report.BOT_ID, "login": report.BOT_LOGIN, "type": "Bot"}
PACKET = proposal.encode(EXAMPLE)


class Reviewer(IsolatedTest):
    def setUp(self):
        super().setUp()
        os.environ.update(PROPOSAL=PACKET)
        self.enterContext(patch.object(repair, "live", return_value=EVIDENCE))
        self.enterContext(patch.object(repair.transport, "get_access_token", return_value="test"))
        self.request = self.enterContext(patch.object(repair.transport, "create_response"))
        self.output = self.enterContext(patch.object(repair, "output"))

    def answer(self, values):
        data = response()
        data["output"][-1]["content"][0]["text"] = json.dumps(values)
        self.request.return_value = data
        repair.review(201)

    def test_separate_ruling_bound_to_test_and_parser(self):
        self.answer(dict.fromkeys(repair.REVIEW_CHECKS, True))
        body = self.request.call_args.args[1]
        self.assertEqual(body["tools"], [])
        self.assertFalse(body["store"])
        self.assertNotIn("previous_response_id", body)
        changes = proposal.files(PACKET, 201, PROBE)
        self.assertEqual(json.loads(body["input"])["candidate_and_test"], changes)
        self.output.assert_called_once_with("reviewed", proposal.digest(changes))

    def test_any_objection_or_ambiguous_type_blocks_approval(self):
        for value in (False, 1, "yes", None):
            self.answer({**dict.fromkeys(repair.REVIEW_CHECKS, True), "general_solution": value})
        self.answer({})
        self.answer({**dict.fromkeys(repair.REVIEW_CHECKS, True), "unknown": True})
        self.output.assert_not_called()

    def test_draft_fallback_and_precise_publication_receipt(self):
        changes = proposal.files(PACKET, 201, PROBE)
        digest = proposal.digest(changes)
        os.environ.update(GITHUB_SHA=BASE, VERIFIED_DIGEST=digest)

        def submit(path, payload):
            if path == "pulls":
                self.assertIs(payload["draft"], draft)
                return {**payload, "number": 203, "base": {"ref": "main"}, "head": {"sha": TIP}}
            if path == "git/refs":
                return {"ref": payload["ref"], "object": {"sha": TIP}}
            return {"sha": TREE} if path == "git/trees" else {
                "sha": TIP, "tree": {"sha": TREE}, "parents": [{"sha": BASE}]}

        with patch.object(repair, "git", return_value=BASE.encode()), patch.object(repair, "post", side_effect=submit):
            for flag, value, draft in (("true", "", True), ("true", "bad", True),
                                       ("false", digest, True), ("true", digest, False)):
                os.environ.update(AUTO_REPAIR=flag, REVIEWED_DIGEST=value)
                repair.publish(201, changes)
                if draft:
                    self.output.assert_not_called()
            self.output.assert_called_once_with("candidate", f"203:{TIP}:{TREE}:{digest}")


class Followup(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.changes = proposal.files(PACKET, 201, PROBE)
        self.output = Path(self.enterContext(TemporaryDirectory())) / "out"
        os.environ.update(GITHUB_SHA=BASE, ISSUE_NUMBER="201", AUTO_REPAIR="true",
                          GITHUB_RUN_ID="917", GITHUB_RUN_ATTEMPT="1", GITHUB_EVENT_NAME="workflow_run",
                          GITHUB_WORKFLOW_REF=f"{report.REPO}/.github/workflows/report-data-defect.yml@refs/heads/main",
                          CHECKED_RUN="17", GITHUB_OUTPUT=str(self.output), PROPOSAL=PACKET,
                          CANDIDATE=f"203:{TIP}:{TREE}:{proposal.digest(self.changes)}")
        self.issue = {"user": WRITER, "number": 201, "state": "open", "locked": False, "comments": 0,
                      "title": report.TITLE, "body": EVIDENCE.body(), "labels": [], "assignees": []}
        repo = {"full_name": report.REPO}
        self.pr = {"number": 203, "state": "open", "merged": False, "draft": False, "user": BOT, "commits": 1,
                   "changed_files": 2, "head": {"repo": repo, "sha": TIP, "ref": repair.branch(201)},
                   "base": {"repo": repo, "sha": BASE, "ref": "main"}, "mergeable": True, "mergeable_state": "clean",
                   "assignees": [], "labels": [], "comments": 0, "review_comments": 0,
                   "requested_reviewers": [], "requested_teams": []}
        self.run_info = {"id": 17, "workflow_id": 21, "event": "pull_request", "run_attempt": 1,
                         "path": ".github/workflows/verify-public-data.yml", "status": "completed",
                         "head_sha": TIP, "head_branch": repair.branch(201), "head_repository": repo,
                         "actor": BOT, "triggering_actor": BOT, "conclusion": "success",
                         "pull_requests": [deepcopy(self.pr)]}
        self.main = {"sha": BASE}
        rule = {"type": "required_status_checks", "parameters": {"strict_required_status_checks_policy": True,
                "required_status_checks": [{"context": "Verify public data", "integration_id": 15368}]}}
        self.rows = {"issues/201": self.issue, "pulls/203": self.pr, "actions/runs/17": self.run_info,
                     "actions/workflows/verify-public-data.yml": {"id": 21}, "rules/branches/main": [rule],
                     "git/ref/heads/main": {"object": self.main}, "pulls/203/reviews?per_page=1": []}
        for commit in (TIP, MERGED):
            self.rows[f"git/commits/{commit}"] = {"sha": commit, "parents": [{"sha": BASE}], "tree": {"sha": TREE}}
        self.writes = []
        self.enterContext(patch.object(follow, "api", side_effect=self.api))
        self.enterContext(patch.object(follow, "live_evidence", return_value=EVIDENCE))

    def api(self, path, **kwargs):
        if kwargs:
            self.writes.append((path, kwargs))
            return {"merged": True, "sha": MERGED}
        return self.rows[path]

    def test_ci_wait_is_bounded_and_run_must_be_unique(self):
        candidate = follow.Candidate.read()
        done = {"total_count": 1, "workflow_runs": [self.run_info]}
        with patch.object(follow, "sleep"), patch.object(follow, "api") as api:
            empty = {"total_count": 0, "workflow_runs": []}
            api.side_effect = [empty, done]
            self.assertEqual(follow.wait_for_ci(candidate), 17)
            api.side_effect = None
            for value in (empty, dict(done, total_count=2)):
                api.return_value = value
                with self.assertRaises(follow.Hold):
                    follow.wait_for_ci(candidate)

    def test_only_verified_sha_is_sent_for_merge(self):
        follow.main("merge")
        self.assertEqual(self.writes, [("pulls/203/merge", {"sha": TIP, "merge_method": "squash"})])
        self.assertEqual(self.output.read_text(), f"merged={MERGED}\n")

    def test_invalidated_or_reviewed_candidate_cannot_merge(self):
        for target, change in (
            (os.environ, {"GITHUB_RUN_ATTEMPT": "2"}), (os.environ, {"AUTO_REPAIR": "false"}),
            (os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch"}), (self.issue, {"comments": 1}),
            (self.issue, {"state": "closed"}), (self.issue, {"labels": ["hold"]}),
            (self.main, {"sha": MERGED}), (self.pr, {"draft": True}), (self.pr, {"changed_files": 3}),
            (self.pr, {"comments": 1}), (self.pr, {"labels": ["hold"]}), (self.pr["head"], {"sha": BASE}),
            (self.pr, {"user": dict(BOT, id=1)}), (self.pr, {"requested_reviewers": [{}]}),
            (self.run_info, {"conclusion": "failure"}), (self.run_info, {"run_attempt": 2}),
            (self.run_info, {"head_sha": BASE}), (self.run_info, {"actor": dict(BOT, type="User")}),
            (self.run_info["pull_requests"][0]["base"], {"sha": TIP}),
            (self.rows, {"rules/branches/main": []}), (self.rows, {"pulls/203/reviews?per_page=1": [{}]}),
            (self.rows["git/commits/" + TIP], {"tree": {"sha": MERGED}}),
        ):
            with self.subTest(keys=list(change)), patch.dict(target, change), self.assertRaises(follow.Hold):
                follow.main("merge")
        self.assertFalse(self.writes)

    def test_recheck_requires_merged_tree_and_fresh_success(self):
        os.environ.update(MERGED_SHA=MERGED)
        self.pr.update(merged=True, merge_commit_sha=MERGED)
        self.main["sha"] = MERGED
        with patch.object(follow, "check_files") as verify:
            verify.side_effect = OSError("offline")
            with self.assertRaises(OSError):
                follow.main("recheck")
            self.assertFalse(self.output.exists())
            verify.side_effect = None
            follow.main("recheck")
            self.assertEqual(verify.call_args.args[-1], MERGED)
            self.assertEqual(self.output.read_text(), f"recovered={MERGED}\n")
            self.main["sha"] = TIP
            with self.assertRaises(follow.Hold):
                follow.main("recheck")

    def test_closure_requires_recovery_and_stops_on_new_intervention(self):
        os.environ.update(MERGED_SHA=MERGED, RECOVERED=TIP)
        self.pr.update(merged=True, merge_commit_sha=MERGED)
        self.main["sha"] = MERGED

        def submit(args, **kwargs):
            if "PATCH" in args:
                return b'{"state":"closed"}'
            self.issue["comments"] = comments
            return json.dumps({"user": WRITER, **json.loads(kwargs["input"])})
        with patch.object(follow.subprocess, "check_output", side_effect=submit) as call:
            with self.assertRaises(follow.Hold):
                follow.main("close")
            call.assert_not_called()
            os.environ["RECOVERED"] = MERGED
            comments = 2
            with self.assertRaises(follow.Hold):
                follow.main("close")
            self.assertEqual(call.call_count, 1)
            self.issue["comments"] = 0
            comments = 1
            follow.main("close")
            self.assertIn("PATCH", call.call_args.args[0])

    def test_exact_scope_before_using_the_candidate(self):
        candidate = follow.Candidate.read()
        paths = b"".join(p.encode() + b"\0" for p in self.changes)
        calls = [b"", TREE.encode(), paths]
        for data in self.changes.values():
            calls.extend([b"100644 blob ", data.encode()])
        for i, changed in [(1, BASE.encode()), (2, paths + b"extra\0"), (3, b"120000 blob "), (4, b"edited")]:
            with patch.object(follow, "git", side_effect=calls[:i]+[changed]), self.assertRaises(follow.Hold):
                follow.check_files(candidate, 201, EVIDENCE, TIP)
        with patch.object(follow, "git", side_effect=calls), patch.object(source, "confirm") as check:
            follow.check_files(candidate, 201, EVIDENCE, TIP)
            check.assert_called_once_with(EVIDENCE, self.changes)

    def test_new_permissions_are_isolated(self):
        content = (ROOT/".github/workflows/report-data-defect.yml").read_text()
        read, tail = content.split("\n  check-repair:")
        self.assertNotIn("contents: write", read)
        assess, tail = tail.split("\n  merge-repair:")
        merge, tail = tail.split("\n  confirm-repair:")
        recheck, close = tail.split("\n  resolve-defect:")
        for section in (assess, recheck):
            self.assertNotIn(": write", section)
        for section in (merge, close):
            self.assertNotIn("PROPOSAL:", section)
            self.assertNotIn("secrets.", section)
        self.assertIn("contents: write", merge)
        self.assertIn("issues: write", close)
        self.assertNotIn("issues: write", merge)
        self.assertNotIn("contents: write", close)


class Official(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.url = "https://www.pref.aichi.jp/site/assessment/sample.html"
        event = {"event": "縦覧期間", "dates": ["2026-01-06", "2026-02-06"]}
        facts = {"procedures": [{"title": "手続", "events": [event]}]}
        self.prior = {"source": "aichi-eia", "projects": [{"id": "sample", "listed": True, "trackUrl": self.url,
                      "detail": {"url": self.url, "facts": facts}}]}
        self.current = deepcopy(self.prior)
        self.row = self.current["projects"][0]
        self.stage = self.row["detail"]["facts"]["procedures"][0]
        self.stage["events"][0]["dates"][1] = "2025-02-06"
        self.evidence = replace(EVIDENCE, occurrences=1)

    def test_only_one_matched_project_at_the_accepted_official_url(self):
        self.assertEqual(source.source_case(self.prior, self.current, self.evidence)[0], self.url)
        for obj, delta in ((self.row, {"listed": False}), (self.row, {"trackUrl": "https://example.invalid"}),
                           (self.stage, {"title": "別の手続"}), (self.row, {"id": "other"})):
            with patch.dict(obj, delta), self.assertRaises(follow.Hold):
                source.source_case(self.prior, self.current, self.evidence)

    def test_missing_or_different_source_never_proves_recovery(self):
        from types import SimpleNamespace
        data = SimpleNamespace(number=136, head=self.evidence.head)
        with (patch.object(source, "trusted_run", return_value=(42, data)),
              patch.object(source, "observations", return_value=(self.prior, [self.current])),
              patch.object(source, "official_fetch") as fetch, patch.object(aichi, "extract_detail") as extract,
              patch.object(source, "isolated_detail") as check):
            fetch.return_value.return_value = b"page"
            extract.return_value = {}
            with self.assertRaises(follow.Hold):
                source.confirm(self.evidence, {proposal.PARSER: "candidate"})
            check.assert_not_called()
            extract.return_value = self.row["detail"]["facts"]
            source.confirm(self.evidence, {proposal.PARSER: "candidate"})
            check.assert_called_once_with("candidate", self.url, b"page", self.prior["projects"][0]["detail"]["facts"])
