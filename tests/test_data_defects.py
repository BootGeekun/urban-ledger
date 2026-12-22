from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import data_admission as gate
from issue_analysis_admission import pending_incidents
import report_data_defect as report
from project_periods import REASON, SOURCE, ReversedPeriod, reversed_periods
from project_update_policy import ProjectReviewRequired, check_discovery
from verify_project_history import verify_discovery


BASE, HEAD = "a" * 40, "b" * 40
SAMPLE = ReversedPeriod("2026-01-06", "2025-02-06")
EVIDENCE = report.Evidence(42, 136, HEAD, SAMPLE, 2)
BOT = {"type": "Bot", "login": report.BOT_LOGIN, "id": report.BOT_ID}


def observation(*events, source=SOURCE):
    return {"source": source, "schemaVersion": 1, "observedAt": "2026-12-18T00:00:00Z",
            "baselineObservedAt": "2026-12-12T00:00:00Z", "projects": [
                {"detail": {"facts": {"procedures": [{"events": list(events)}]}}}]}


def issue(**fields):
    return {"number": 202, "title": report.TITLE, "user": BOT, "state": "open", "locked": False,
            "body": EVIDENCE.body(), "comments": 0, "labels": [], "assignees": [], **fields}


class PeriodChecks(unittest.TestCase):
    def test_real_failure_shape_is_a_hard_stop_for_both_gates(self):
        from datetime import datetime
        event = {"event": "縦覧期間", "dates": [SAMPLE.start, SAMPLE.end]}
        data = observation(event, event)
        self.assertEqual(reversed_periods(data), [SAMPLE, SAMPLE])
        with self.assertRaisesRegex(ValueError, REASON):
            verify_discovery(data, None, datetime.fromisoformat(data["baselineObservedAt"]), {})
        with self.assertRaisesRegex(ProjectReviewRequired, REASON):
            check_discovery(SOURCE, {}, data, "www.pref.aichi.jp")

    def test_accepted_reference_requires_the_same_project_stage_kind_and_start(self):
        from project_periods import reference_end
        current = observation({"event": "縦覧期間", "dates": [SAMPLE.start, SAMPLE.end]})
        prior = observation({"event": "縦覧期間", "dates": [SAMPLE.start, "2026-02-06"]})
        for row in (current, prior):
            row["projects"][0]["id"] = "project"
            row["projects"][0]["detail"]["facts"]["procedures"][0]["title"] = "方法書手続"
        self.assertEqual(reference_end(prior, current), "2026-02-06")
        stage = prior["projects"][0]["detail"]["facts"]["procedures"][0]
        for obj, delta in ((prior["projects"][0], {"id": "other"}), (stage, {"title": "配慮書手続"}),
                           (stage["events"][0], {"event": "公表期間"}),
                           (stage["events"][0], {"dates": ["2026-01-05", "2026-02-06"]})):
            with patch.dict(obj, delta):
                self.assertIsNone(reference_end(prior, current))
        stage["events"].append({"event": "縦覧期間", "dates": [SAMPLE.start, "2026-02-07"]})
        self.assertIsNone(reference_end(prior, current))

    def test_normal_changes_are_not_incidents(self):
        data = observation({"event": "縦覧期間", "dates": ["2026-01-06", "2026-01-06"]},
                           {"event": "公表期間", "dates": ["2025-12-01", "2026-01-04"]},
                           {"event": "部会", "dates": ["2024-06-02", "2023-10-01"]})
        self.assertEqual(reversed_periods(data), [])
        self.assertEqual(reversed_periods(observation({"event": "縦覧期間"}, source="another")), [])
        with self.assertRaisesRegex(ProjectReviewRequired, "Project facts"):
            before = {**data, "projects": [], "project": "", "url": "", "publisher": "",
                      "areaCodes": [], "originals": []}
            check_discovery(SOURCE, before, {**before, "projects": data["projects"]}, "www.pref.aichi.jp")

    def test_missing_or_nonexistent_endpoint_stops_but_cannot_authorize_repair(self):
        for dates in ([], ["2026-02-06"], ["2026-02-30", "2025-03-01"], ["2026-01-01", None]):
            with self.subTest(dates=dates), self.assertRaises(ValueError):
                reversed_periods(observation({"event": "公表期間", "dates": dates}))

    def test_packet_is_typed_and_contains_no_untrusted_text(self):
        self.assertEqual(report.Evidence.decode(EVIDENCE.encode()), EVIDENCE)
        for bad in (EVIDENCE.encode() + "\ncreated=1", EVIDENCE.encode().replace(HEAD, "not-sha"),
                    EVIDENCE.encode().replace(SAMPLE.start, "2024-01-01"), "1:2"):
            with self.assertRaises(ValueError):
                report.Evidence.decode(bad)


class DefectAdmission(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(StringIO()))
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.output = directory / "output"
        self.path = directory / "event"
        self.env = {"GITHUB_EVENT_PATH": str(self.path), "GITHUB_EVENT_NAME": "workflow_run",
                    "GITHUB_REPOSITORY": report.REPO, "GITHUB_SHA": BASE, "GITHUB_REF": "refs/heads/main",
                    "GITHUB_RUN_ATTEMPT": "1", "GITHUB_OUTPUT": str(self.output), "EVIDENCE": EVIDENCE.encode(),
                    "DATA_PUBLISHER_BOT_ID": "456", "DATA_PUBLISHER_APP_ID": "321"}
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        repo = {"full_name": report.REPO, "default_branch": "main"}
        actor = {"type": "Bot", "id": 456}
        self.run = {"id": 42, "status": "completed", "conclusion": "failure",
                    "path": ".github/workflows/verify-public-data.yml",
                    "workflow_id": 5, "run_attempt": 1, "event": "pull_request", "head_repository": repo,
                    "actor": actor, "triggering_actor": actor, "head_branch": report.BRANCH, "head_sha": HEAD,
                    "pull_requests": [{"number": 136, "head": {"sha": HEAD}, "base": {"sha": BASE}}]}
        self.event = {"action": "completed", "workflow_run": self.run, "repository": repo}
        self.path.write_text(json.dumps(self.event))
        self.pr = {"user": actor, "state": "open", "draft": False, "merged": False, "mergeable": True,
                   "head": {"ref": report.BRANCH, "repo": repo, "sha": HEAD}, "base": {"ref": "main", "repo": repo},
                   "commits": 1, "labels": [], "assignees": [], "requested_reviewers": [], "requested_teams": [],
                   "comments": 0, "review_comments": 0}
        self.responses = {"actions/runs/42": self.run, "actions/workflows/verify-public-data.yml": {"id": 5},
                          "pulls/136": self.pr, "pulls/136/reviews?per_page=1": [],
                          f"git/commits/{HEAD}": {"parents": [{"sha": BASE}],
                                                 "message": "Project-Collection: aichi-eia complete"}}
        self.enterContext(patch.object(report, "git", return_value=BASE.encode()))
        self.enterContext(patch.object(gate, "api", side_effect=self.responses.__getitem__))

    def test_failed_bot_check_can_report_but_can_never_merge(self):
        self.assertEqual(report.live_evidence(), EVIDENCE)
        with self.assertRaises(gate.Hold):
            gate.verified_publication(self.run, report.REPO, BASE)

    def test_identity_changes_and_replays_are_rejected(self):
        for obj, changes in [(self.run, {"run_attempt": 2}), (self.run, {"actor": {"id": 456, "type": "User"}}),
                             (self.run, {"path": ".github/workflows/other.yml"}),
                             (self.run, {"head_repository": {"full_name": "outsider/fork"}}),
                             (self.pr, {"comments": 1}), (self.pr, {"state": "closed"}),
                             (self.pr["head"], {"sha": "c" * 40}), (os.environ, {"GITHUB_RUN_ATTEMPT": "2"}),
                             (os.environ, {"EVIDENCE": EVIDENCE.encode().replace(":136:", ":137:")})]:
            with self.subTest(changes=changes), patch.dict(obj, changes), self.assertRaises(gate.Hold):
                report.live_evidence()

    def test_owner_can_reassess_pre_rollout_green_run_only_explicitly(self):
        self.run["conclusion"] = "success"
        with self.assertRaises(gate.Hold):
            report.live_evidence()
        self.event["inputs"] = {"verify_run_id": "42"}
        self.path.write_text(json.dumps(self.event))
        os.environ.update(GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_ACTOR="somebody")
        with self.assertRaises(gate.Hold):
            report.live_evidence()
        os.environ["GITHUB_ACTOR"] = "BootGeekun"
        self.assertEqual(report.live_evidence(), EVIDENCE)

    def test_manual_inspection_cannot_write_by_default(self):
        self.event["inputs"] = {"verify_run_id": "42", "record": "false"}
        self.path.write_text(json.dumps(self.event))
        os.environ.update(GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_ACTOR="BootGeekun")
        with patch.object(sys, "argv", ["report_data_defect.py", "record"]), patch.object(report, "record") as post:
            with self.assertRaises(gate.Hold):
                report.main()
            post.assert_not_called()

    def test_only_the_approved_append_is_scanned_and_only_one_incident_is_emitted(self):
        candidate = gate.Candidate(136, SOURCE, BASE, HEAD)
        bad = {"event": "縦覧期間", "dates": [SAMPLE.start, SAMPLE.end]}
        current = {**dict.fromkeys(report.DISCOVERY_FIELDS), **observation(bad, bad)}
        prior = {**current, **observation({"event": "縦覧期間", "dates": [SAMPLE.start, "2026-02-06"]})}
        for row in (current, prior):
            row["projects"][0]["id"] = "project"
            row["projects"][0]["detail"]["facts"]["procedures"][0]["title"] = "方法書手続"
        with patch.object(gate, "fetch_publication"), patch.object(report, "accepted_files", return_value={"a": "1"}), \
                patch.object(report, "append_only_changes", return_value={"b": "2"}) as additions, \
                patch.object(report, "snapshot", side_effect=lambda path, blob: {"a": prior, "b": current}[path]):
            evidence = report.inspect(42, candidate)
            self.assertEqual(evidence, report.Evidence(42, 136, HEAD, SAMPLE, 2, "2026-02-06"))
            self.assertEqual(report.Evidence.decode(evidence.encode()), evidence)
            additions.assert_called_with(BASE, HEAD, {f"{report.PUBLISHED}/{SOURCE}": report.SNAPSHOT}, SOURCE)
            with patch.dict(current, projects=[]):
                self.assertIsNone(report.inspect(42, candidate))
            with patch.dict(current, source="other"), self.assertRaises(ValueError):
                report.inspect(42, candidate)
            additions.return_value = {"b": "2", "c": "3"}
            with patch.object(report, "snapshot", side_effect=[prior, current, current]):
                mixed = report.inspect(42, candidate)
            self.assertIsNone(mixed.accepted_end)
            additions.side_effect = ValueError("Review branch changed code or modified the accepted index")
            with self.assertRaises(ValueError):
                report.inspect(42, candidate)

    def test_one_creation_even_with_duplicate_dates_replays_and_edited_issue(self):
        response = subprocess.CompletedProcess([], 0, stdout=json.dumps(issue()).encode())
        with patch.object(gate, "api", side_effect=[[], [issue()], [issue(body="edited")]]), \
                patch.object(subprocess, "run", return_value=response) as post:
            for _ in range(3):
                report.record(EVIDENCE)
            self.assertEqual(post.call_count, 1)
            self.assertEqual(self.output.read_text(), "created=202\n")
            self.assertEqual(json.loads(post.call_args.kwargs["input"])["body"], EVIDENCE.body())

    def test_data_issue_cannot_be_picked_up_for_a_second_diagnosis(self):
        self.assertEqual(pending_incidents(lambda method, endpoint: [issue()], report.REPO), [])

    def test_paginated_history_excludes_spoofs_and_suppresses_closed_same_commit(self):
        others = [issue(user={}), issue(pull_request={})] * 50
        with patch.object(gate, "api", side_effect=[others, [issue(state="closed")]]):
            self.assertEqual(report.prior_issue(EVIDENCE), 202)
        with patch.object(gate, "api", return_value=[issue(state="closed", body=report.MARKER)]):
            self.assertIsNone(report.prior_issue(EVIDENCE))

    def test_error_does_not_forward_issue_or_repeat_write(self):
        with patch.object(gate, "api", return_value=[]), \
                patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("gh", 1)) as post:
            with self.assertRaises(subprocess.TimeoutExpired):
                report.record(EVIDENCE)
            self.assertEqual(post.call_count, 1)
            self.assertFalse(self.output.exists())
        with patch.object(gate, "api", side_effect=OSError), patch.object(subprocess, "run") as post:
            with self.assertRaises(OSError):
                report.record(EVIDENCE)
            post.assert_not_called()
