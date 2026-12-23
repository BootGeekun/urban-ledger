"""An earlier file may have been saved but not adopted. Report the match, never a withdrawal."""
import argparse
from contextlib import redirect_stderr
from dataclasses import replace
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import test_report_collection_incidents as fixtures
from analyze_issues import request_body
from collection_failure_signals import TABLE_CHECK, FailedJob, stored_original_match
from issue_analysis_evidence import evidence
from issue_analysis_report import observation
from source_update_errors import ManualReview, StoredOriginalMatch, fail
import table_proposal


START = "2026-12-10T07:29:50Z"
STOP = "2026-12-10T07:30:00Z"
STAMP = "2026-12-10T07:29:55.0000001Z "
END = "##[error]Process completed with exit code 65."


def table(value):
    return dict(period="2023", part="", path="data/raw/resident-ages/review.xlsx",
                sourceBytes=len(value), sourceSha256=sha256(value).hexdigest())


def failed_log(error):
    stderr = StringIO()
    with redirect_stderr(stderr):
        try:
            fail(argparse.ArgumentParser(prog="table_updates.py"), error)
        except SystemExit as exc:
            assert exc.code == 65
    return "\n".join(STAMP + s for s in [*stderr.getvalue().splitlines(), END])


class SourceFailure(fixtures.FakeGitHub):
    """The writer and diagnostic reader see the same fake Actions job."""

    def __init__(self, log):
        run = fixtures.RUN | {"repository": {"full_name": fixtures.REPO}}
        job = fixtures.job(8, "resident-ages") | {
            "name": "check (resident-ages) / review", "run_id": run["id"], "run_attempt": run["run_attempt"],
            "status": "completed", "steps": [{"name": TABLE_CHECK, "conclusion": "failure",
                                               "started_at": START, "completed_at": STOP}]}
        super().__init__(run=run, jobs=[job])
        self.log_for.return_value = log
        self.comments = []

    def __call__(self, method, path, *, payload=None):
        if method == "GET" and path == f"{fixtures.ACTIONS}/jobs/8":
            return self.jobs[0]
        if method == "POST" and path == f"{fixtures.ISSUES}/87/comments":
            self.comments.append(payload["body"])
            return {}
        return super().__call__(method, path, payload=payload)


class StoredOriginalIncident(unittest.TestCase):
    def setUp(self):
        old, current = table(b"first"), table(b"next")
        with self.assertRaises(ManualReview) as caught:
            table_proposal.proposed("resident-ages", {"records": [old, current]},
                                    {current["path"]: current}, {old["path"]: old})
        self.assertIsInstance(caught.exception, StoredOriginalMatch)
        self.log = failed_log(caught.exception)

    def test_classifier_matches_only_the_right_source_stage_and_cli(self):
        def matches(event, log):
            return stored_original_match(event, lambda: log)

        job = FailedJob(8, "resident-ages", "review", "verify-tables", "failure", START, STOP)
        self.assertTrue(matches(job, self.log))
        for changed in (dict(step="submit-review"), dict(stage="check"), dict(job_id=None),
                        dict(completed_at=None), dict(source="nta-road-maps"), dict(conclusion="timed_out")):
            self.assertFalse(matches(replace(job, **changed), self.log))
        for source, stage, step, program in (
            ("land-prices", "prepare", "prepare-update", "prepare_land_prices_update.py"),
            ("prefecture-land-price-survey", "prepare", "prepare-update", "update_prefecture_land_price_survey.py"),
            ("land-prices", "review", "confirm-revision", "land_updates.py"),
            ("station-passengers", "review", "submit-review", "Source update review failed"),
        ):
            event = replace(job, source=source, stage=stage, step=step)
            self.assertTrue(matches(event, self.log.replace("table_updates.py", program)))
        self.assertFalse(matches(job, self.log.replace(END, "")))
        self.assertFalse(matches(job, self.log.replace(STAMP + END, END)))
        self.assertFalse(stored_original_match(replace(job, step="admit"), lambda: self.fail("unexpected log read")))

    def test_reused_content_from_another_year_is_not_a_return_to_that_year(self):
        import test_station_archive as stations

        case = stations.StationArchiveTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.propose(current=b"corrected")
        pending, = case.changes()[0]
        case.doc["records"].append(pending | {"assetId": 11})
        with self.assertRaises(StoredOriginalMatch):
            case.changes()
        case.propose(following=b"corrected")
        with self.assertRaises(ManualReview) as rejected:
            case.changes()
        self.assertNotIsInstance(rejected.exception, StoredOriginalMatch)

    def test_match_reaches_issue_and_diagnosis_without_releasing_the_log(self):
        api = SourceFailure(self.log)
        for _ in range(2):
            fixtures.report(api)
        self.assertEqual((len(api.issues), api.comments), (1, []))
        body = api.issues[0]["body"]
        self.assertIn("**検出理由** validation-failed", body)
        self.assertIn("保管済み", body)
        self.assertIn("取り下げ", body)
        self.assertIn("現在の採用版", body)
        api.issues[0]["body"] = body.replace("保管済み", "旧版")
        self.assertNotIn("review.xlsx", body)
        facts = evidence(api, fixtures.REPO, 87).facts
        self.assertEqual(facts["observations"], {"archive_match": "same-slot-digest"})
        self.assertIn("verified-step-codes", facts["evidence"])
        self.assertIn("保管済み", observation(facts))
        payload = request_body(facts)
        self.assertIn("取り下げ", payload["instructions"])
        self.assertNotIn("review.xlsx", json.dumps(payload))
        self.assertNotIn("previous original reappeared", json.dumps(payload))
        self.assertNotIn("https://", json.dumps(payload))
        # An operator editing the incident cannot substitute for the job evidence.
        api.log_for.return_value = ""
        self.assertNotIn("archive_match", evidence(api, fixtures.REPO, 87).facts["observations"])

    def test_existing_validation_failure_gets_a_note_without_a_new_issue(self):
        api = SourceFailure(failed_log(ManualReview("invalid date")))
        fixtures.report(api)
        self.assertNotIn("保管済み", api.issues[0]["body"])
        api.issues[0]["body"] += "\n更新候補が保管済み原本と一致したという未確認の説明"
        generic = evidence(api, fixtures.REPO, 87).facts
        self.assertNotIn("archive_match", generic["observations"])
        self.assertNotIn("取り下げ", request_body(generic)["instructions"])
        api.jobs[0]["id"] = 9
        api.log_for.return_value = self.log
        fixtures.report(api)
        self.assertEqual((len(api.issues), len(api.comments)), (1, 1))
        self.assertIn("保管済み", api.comments[0])

    def test_only_a_terminal_match_in_the_failed_step_counts(self):
        code = self.log.splitlines()[-2].removeprefix(STAMP)
        for log in (failed_log(ManualReview("invalid date")),
                    failed_log(ManualReview("untrusted\n" + code)),
                    self.log.replace(STAMP, ""), self.log.replace(STAMP, "2026-12-10T07:29:49Z "),
                    self.log.replace(END, "##[error]Process completed with exit code 1."),
                    self.log.replace(STAMP + END, STAMP + "unrelated\n" + STAMP + END),
                    self.log.replace(STAMP + END, "missing clock\n" + STAMP + END),
                    self.log.replace(STAMP + END, STAMP + "##[error]other failure\n" + STAMP + END),
                    self.log.replace(code, code + " suffix")):
            with self.subTest(log=log):
                api = SourceFailure(log)
                fixtures.report(api)
                self.assertNotIn("保管済み", api.issues[0]["body"])
