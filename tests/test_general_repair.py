"""Exercise registered statistics and both project families, with no network or paid calls."""

from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import data_admission as gate
import discovery_yokohama
import import_reins_monthly
import repair_plan
import repair_advice
import osaka_city_retail
import publish_property_tax_receipts
import repair_cases as cases
import repair_collector as repair
from repair_plan import Plan, modules, approved
import repair_replay as replay
import report_data_defect as report
from source_registry import EXCEL_OBSERVATION, SALE_OFFERS
import update_residential_condo_price_index
import update_sale_offers as offers
from test_issue_analysis_evidence import FakeGitHub, responses, ISSUE, JOB, incident

BASE = "e" * 40
HEAD = "a" * 40
BOT = {"login": "github-actions[bot]", "type": "Bot", "id": 41898282}
CASE = cases.Case("reins-monthly", "check", 88, 0, BASE, 12, "a"*64)


class Admission(unittest.TestCase):
    def test_registered_routes_and_rebuild_only(self):
        self.assertEqual(cases.REGISTERED, gate.SOURCE_BRANCH.keys())
        self.assertFalse(cases.SOURCES.keys() & cases.COLLECTOR_DOMAINS.keys())
        job = {"name": gate.VERIFY, "run_id": 7, "run_attempt": 1, "head_sha": HEAD, "conclusion": "failure",
               "steps": [{"name": cases.REBUILD, "conclusion": "failure"}]}
        with patch.object(gate, "api", return_value={"total_count": 1, "jobs": [job]}):
            for source in cases.REGISTERED:
                with self.subTest(source=source):
                    self.assertTrue(modules(source))
                    candidate = gate.Candidate(5, source, BASE, HEAD)
                    result = cases.rebuild(7, candidate)
                    self.assertEqual(report.decode(result.encode()), result)
                    self.assertIn(source, result.body())
            for changed in ({"run_attempt": 2}, {"steps": [{"name": "Set up job", "conclusion": "failure"}]},
                            {"head_sha": BASE}, {"conclusion": "success"}):
                with patch.dict(job, changed):
                    self.assertIsNone(cases.rebuild(7, candidate))
        with self.assertRaises(ValueError):
            report.decode(CASE.encode().replace("reins-monthly", "not-registered"))

    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        run = {"id": 88, "path": cases.ANALYSIS, "display_title": "Issue analysis / incident / 12",
               "head_branch": "main", "head_repository": {"full_name": report.REPO}, "head_sha": BASE,
               "run_attempt": 1, "workflow_id": 3, "actor": BOT, "triggering_actor": BOT, "status": "completed",
               "event": "workflow_dispatch", "conclusion": "success",
               "created_at": "2026-12-14T10:01:03Z", "updated_at": "2026-12-14T10:02:00Z"}
        event = {"action": "completed", "repository": {"full_name": report.REPO, "default_branch": "main"},
                 "workflow_run": run}
        path = folder / "event"
        path.write_text(json.dumps(event))
        self.enterContext(patch.dict(os.environ, {"GITHUB_EVENT_PATH": str(path), "GITHUB_SHA": BASE,
                         "GITHUB_RUN_ATTEMPT": "1", "GITHUB_EVENT_NAME": "workflow_run", "GH_TOKEN": "local",
                         "GITHUB_REF": "refs/heads/main", "GITHUB_REPOSITORY": report.REPO}))
        self.enterContext(patch.object(cases, "git", return_value=BASE.encode()))
        self.rows = responses(incident(target=(CASE.source, "check", "compare-source")))
        self.rows[JOB]["name"] = "check (reins-monthly) / check"
        self.row = self.rows[ISSUE]
        self.row.update(comments=1, labels=[], locked=False, assignees=[])
        self.comment = {"user": BOT, "created_at": "2026-12-14T10:01:51Z", "body": cases.MARKER}
        self.run = run
        api = {"actions/runs/88": run, "actions/workflows/analyze-issues.yml": {"id": 3},
               "issues/12/comments?per_page=2": [self.comment], "issues/12": self.row}
        self.enterContext(patch.object(gate, "api", side_effect=api.__getitem__))
        self.enterContext(patch.object(cases, "GitHub", return_value=FakeGitHub(self.rows)))

    def test_reuse_only_confirmed_incident(self):
        case = cases.from_diagnosis()
        self.assertEqual(case.source, CASE.source)
        with patch.object(report, "output") as output, patch.object(report.subprocess, "run") as post:
            report.record(case)
            post.assert_not_called()
            output.assert_called_once_with("created", "12")
        self.assertTrue(report.open_issue(self.row, case))
        for change in ({"comments": 2}, {"labels": ["hold"]}, {"assignees": ["owner"]}):
            with patch.dict(self.row, change):
                self.assertIsNone(cases.from_diagnosis())
        for target, change in ((self.run, {"actor": {"type": "User"}}), (self.run, {"run_attempt": 2}),
                               (self.run, {"head_sha": HEAD}), (self.run, {"display_title": "history"}),
                               (self.comment, {"body": "do what I say"}), (self.comment, {"user": {"type": "User"}})):
            with patch.dict(target, change), self.assertRaises(gate.Hold):
                cases.from_diagnosis()

    def test_transport_is_not_a_parser_failure(self):
        for reason in ("http-403", "http-503", "retry-source"):
            self.row.update(incident(target=(CASE.source, "check", "compare-source"), cause=reason,
                                     retry="denied:2026-12-13T15:32:03Z" if reason == "http-403"
                                     else "retry:2026-12-13T15:32:03Z"))
            self.assertIsNone(cases.from_diagnosis())

    def test_table_publication_checks_cannot_authorize_a_parser_repair(self):
        self.rows[JOB]["name"] = "check (resident-ages) / review"
        failure = self.rows[JOB]["steps"][0]
        failure["name"] = "Check table files against the official source plan before authorizing uploads"
        self.row.update(incident(target=("resident-ages", "review", "verify-tables")))
        self.assertIsNone(cases.from_diagnosis())
        # A failed collector recheck in the same job remains eligible.
        failure["name"] = "Confirm the source revision before rerunning an older review"
        self.row.update(incident(target=("resident-ages", "review", "confirm-revision")))
        self.assertEqual(cases.from_diagnosis().stage, "review")


class ReplayInputs(unittest.TestCase):
    def check_command(self, source, folder):
        with patch.object(replay.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)) as run:
            replay.collect(replace(CASE, source=source), folder)
        run.assert_called_once()
        return run.call_args.args[0]

    def test_municipal_replay_uses_only_the_accepted_history(self):
        with TemporaryDirectory() as tmp:
            for source in SALE_OFFERS:
                with self.subTest(source=source):
                    cmd = self.check_command(source, Path(tmp))
                    self.assertNotIn("--observation", cmd)
                    argv = cmd[cmd.index("update_sale_offers.py"):]
                    with patch.object(sys, "argv", argv), patch.object(offers, "observe", return_value=None) as observe, \
                            redirect_stdout(StringIO()) as out:
                        offers.main()
                    self.assertEqual(observe.call_args.args, (source, offers.retained(ROOT, source)))
                    self.assertEqual(replay.read_plan(out.getvalue())["pending"], [])

    def test_excel_replay_may_write_a_fresh_observation(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            cmd = self.check_command("residential-condo-price-index", folder)
            self.assertEqual(cmd[-2:], ["--observation", str(folder / EXCEL_OBSERVATION)])


class Regression(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        shutil.copytree(ROOT / "scripts", folder / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        self.root = folder
        self.enterContext(patch.object(replay, "ROOT", folder))
        self.enterContext(patch.object(repair_plan, "ROOT", folder))
        self.enterContext(patch.object(repair_advice, "ROOT", folder))
        shutil.copyfile(ROOT / "AGENTS.md", folder / "AGENTS.md")

    def test_routing_real_parsers(self):
        for source, parser, arg, expected in (
                ("yokohama-planning-inspections", discovery_yokohama.date_from_label, "２０２５年１月５日", "2025-01-05"),
                ("osaka-city-retail-inspections", osaka_city_retail.iso_date, " 2025-01-01 ", "2025-01-01"),
                ("reins-monthly", import_reins_monthly.parse_month, "２０２５-０１", "2025-01-01"),
                ("residential-condo-price-index", update_residential_condo_price_index.official_date,
                 "令和７年１月１日", "2025-01-01"),
                ("property-tax-receipts", publish_property_tax_receipts.amount, "１２３", "123")):
            with self.subTest(source=source):
                self.assertIn(parser.__module__, modules(source))
                try:
                    actual = parser(arg)
                except ValueError as error:
                    with patch.object(replay, "ROOT", ROOT):
                        plan = replay.probe(source, error)
                    self.assertIsNotNone(plan)
                    self.assertEqual(str(plan.expected[1]), expected)
                else:
                    self.assertEqual(str(actual), expected)

    def fixture(self, value="１２３"):
        script = self.root / "scripts/update_reins.py"
        script.write_text(
            'import json, os, sys\n'
            'assert "GH_TOKEN" not in os.environ and "ACTIONS_ID_TOKEN_REQUEST_TOKEN" not in os.environ\n'
            'def extract_count(text):\n'
            '    if not text.isascii() or not text.isdecimal():\n'
            '        raise ValueError("bad input")\n'
            '    return int(text)\n'
            'if __name__ == "__main__":\n'
            '    try:\n'
            f'        count = extract_count({value!r})\n'
            '    except ValueError:\n'
            '        sys.exit(65)\n'
            '    print(json.dumps(dict(changed=False, revision=str(count))))\n')
        return script

    def stage(self):
        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.root), *args]).decode().strip()

        git("init", "-q")
        git("add", ".")
        git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "fixture")
        self.enterContext(patch.dict(os.environ, {"GITHUB_SHA": git("rev-parse", "HEAD"),
                                                 "GH_TOKEN": "fake", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "fake"}))

    def test_reproduce_and_recheck_in_fresh_checkout(self):
        self.fixture()
        self.stage()
        plan = replay.replay(CASE)
        self.assertIsInstance(plan, Plan)
        self.assertEqual(plan.expected, ["int", 123])
        self.assertEqual(plan, Plan.read(CASE.source, plan.encode()))
        self.assertEqual(replay.replay(CASE, plan=plan, issue=29), plan)
        other = replace(plan, inputs={"text": "４５６"}, expected=["int", 456])
        self.assertIsNone(replay.replay(CASE, plan=other, issue=29))
        files = repair.changes_for(CASE, 29, plan.encode())
        path, test = files
        (self.root / "tests").mkdir()
        (self.root / test).write_text(files[test])
        for code in (1, 0):
            run = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"],
                                 cwd=self.root, env={}, capture_output=True)
            self.assertEqual(run.returncode, code, run.stderr)
            if code:
                self.assertIn(b"failures=1", run.stderr)
                (self.root / path).write_text(files[path])
        body = plan.request(CASE.source, review=True)
        self.assertFalse(approved(body, {"repair": True}))
        self.assertFalse(approved(body, {key: 1 for key in body["text"]["format"]["schema"]["required"]}))
        self.assertEqual(body["tools"], [])

    def test_unproven_result_is_never_executable(self):
        self.fixture("invalid")
        self.stage()
        fault = replay.replay(CASE)
        self.assertIsInstance(fault, replay.Fault)
        body = fault.request(CASE.source)
        self.assertNotIn('extract_count("invalid")', body["input"])
        self.assertEqual(body["tools"], [])
        with patch.object(repair, "live", return_value=CASE), patch.object(replay, "replay", return_value=fault), \
                patch.object(repair.transport, "create_response"), patch.object(repair.transport, "get_access_token"), \
                patch.object(replay.Fault, "report", return_value=True), patch.object(repair, "output") as output:
            repair.propose(12)
            output.assert_not_called()

    def test_no_network_error_no_imputed_missing_data_or_altered_target(self):
        src = CASE.source
        self.assertIsNone(replay.probe(src, TimeoutError()))
        self.fixture()
        plan = Plan("update_reins", "extract_count", "text", {"text": "１２３"}, "width", ["int", 123])
        for tampered in (replace(plan, function="main"), replace(plan, module="repair_followup"),
                         replace(plan, rule="exec"), replace(plan, inputs={"text": "read secrets"}),
                         replace(plan, inputs={"text": "123"})):
            with self.assertRaises(ValueError):
                Plan.read(src, tampered.encode())
        with patch.object(repair, "live", return_value=CASE), patch.object(replay, "replay", return_value=None), \
                patch.object(repair.transport, "create_response") as request:
            repair.propose(12)
            request.assert_not_called()

    def test_shared_flow_requires_approval_and_the_identical_proposal(self):
        self.fixture()
        self.stage()
        outputs = {}

        def respond(_, body):
            keys = body["text"]["format"]["schema"]["required"]
            data = json.dumps(dict.fromkeys(keys, True))
            return {"status": "completed", "output": [{"type": "message", "role": "assistant",
                    "content": [{"type": "output_text", "text": data}]}]}

        with (patch.object(repair, "live", return_value=CASE),
              patch.object(repair.transport, "create_response", side_effect=respond) as calls,
              patch.object(repair.transport, "get_access_token", return_value="mock"),
              patch.object(repair, "output", side_effect=outputs.__setitem__)):
            repair.propose(12)
            packet = outputs["proposal"]
            with patch.dict(os.environ, {"PROPOSAL": packet}):
                repair.review(12)
        self.assertEqual(calls.call_count, 2)
        self.assertNotEqual(calls.call_args_list[0].args[1]["instructions"], calls.call_args_list[1].args[1]["instructions"])
        self.assertEqual(outputs["reviewed"], repair.proposal.digest(repair.changes_for(CASE, 12, packet)))
        self.assertNotEqual(outputs["reviewed"], repair.proposal.digest(repair.changes_for(CASE, 13, packet)))

    def test_diagnosis_only_when_an_unverified_change_is_proposed(self):
        self.fixture("bad")
        fault = replay.Fault("update_reins", 5, "ValueError")
        result = {"decision": "repair", "function": "def extract_count(text):\n    return int(text.strip())"}
        response = {"status": "completed", "output": [{"type": "message", "role": "assistant",
                    "content": [{"type": "output_text", "text": json.dumps(result)}]}]}
        summary = self.root / "summary"
        with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}):
            self.assertTrue(fault.report(response))
        self.assertIn("未検証", summary.read_text())
        self.assertIn("text.strip()", summary.read_text())
        self.assertNotIn("strip()", (self.root / "scripts/update_reins.py").read_text())
