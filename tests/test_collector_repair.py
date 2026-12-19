"""Offline contracts for the read-only model, isolated tester and create-only publisher."""

from base64 import b64encode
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
import discovery_aichi
import issue_analysis_transport as transport
import repair_collector as repair
import repair_proposal as proposal
import repair_sandbox
from report_data_defect import BOT_ID, BOT_LOGIN, REPO, TITLE, Evidence, ReversedPeriod


BASE, HEAD, TIP = "a" * 40, "b" * 40, "d" * 40
EVIDENCE = Evidence(42, 136, HEAD, ReversedPeriod("2026-01-06", "2025-02-06"), 2, "2026-02-06")
PROBE = proposal.probe_for(EVIDENCE)
EXAMPLE = '''def _date_items(value):
    result = []
    year = None
    for token in _DATE_TOKEN.finditer(unicodedata.normalize("NFKC", value)):
        era, era_year, western, month, day, short_month, short_day = token.groups()
        if western:
            year = int(western)
        elif era:
            year = _ERA_OFFSET[era] + (1 if era_year == "元" else int(era_year))
        elif year is None:
            continue
        day_value = date(year, int(month or short_month), int(day or short_day))
        result.append((token.start(), token.end(), day_value.isoformat()))
    return result
'''


def response(function=EXAMPLE, decision="repair"):
    text = json.dumps({"decision": decision, "function": function})
    return {"status": "completed",
            "output": [{"type": "reasoning"}, {"type": "message", "role": "assistant",
                        "content": [{"type": "output_text", "text": text}]}]}


class IsolatedTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(redirect_stdout(StringIO()))


class Proposals(IsolatedTest):
    def test_reference_must_match_the_observed_end_month_and_day(self):
        self.assertEqual(discovery_aichi._events(PROBE.text), PROBE.expected)
        for date in (None, "2025-02-06", "2026-02-15", "2027-02-06"):
            self.assertIsNone(proposal.probe_for(Evidence(42, 136, HEAD, EVIDENCE.period, 2, date)))

    def test_only_trusted_context_without_tools_or_issue_text(self):
        body = proposal.request(PROBE)
        self.assertEqual(body["tools"], [])
        self.assertFalse(body["store"])
        self.assertTrue(body["text"]["format"]["strict"])
        self.assertEqual(set(json.loads(body["input"])), {"source", "example", "actual", "expected"})
        self.assertIn((ROOT / "AGENTS.md").read_text(), body["instructions"])
        self.assertNotIn(EVIDENCE.body(), body["input"])
        self.assertNotIn("GH_TOKEN", body["input"])

    def test_only_an_explicit_unambiguous_repair_is_accepted(self):
        self.assertEqual(proposal.suggestion(response()), EXAMPLE)
        self.assertIsNone(proposal.suggestion(response("", "review")))
        for item in (response(EXAMPLE, "review"), response("", "force"),
                     dict(response(), status="incomplete"), dict(response(), output=[]),
                     dict(response(), output=response()["output"] * 2)):
            with self.assertRaises(ValueError):
                proposal.suggestion(item)

    def test_refuse_signature_changes_hardcoding_and_side_effects(self):
        for content in ("import os\n" + EXAMPLE, EXAMPLE + "\nprint(1)", EXAMPLE + EXAMPLE,
                        "@decorator\n" + EXAMPLE, EXAMPLE.replace("(value):", "(value=1):"),
                        EXAMPLE.replace("result = []", "import os"), EXAMPLE.replace("result = []", "open(value)"),
                        EXAMPLE.replace("result = []", "result = value.__class__"),
                        EXAMPLE.replace("year = None", "year = 2026"),
                        EXAMPLE.replace("year = None", "year = None\n    _ERA_OFFSET[0] = 1"),
                        EXAMPLE.replace("result = []", "result = []\n    while True: pass"),
                        EXAMPLE.replace("year = None", "year = globals()"),
                        EXAMPLE.replace("year = None", "year = '2026-01-06'"),
                        EXAMPLE.replace("_date_items", "_events"), EXAMPLE * 10):
            with self.subTest(sample=content[:55]), self.assertRaises((ValueError, SyntaxError)):
                proposal.encode(content)
        with self.assertRaises(ValueError):
            proposal.files(b64encode((EXAMPLE + "\npass").encode()).decode(), 201, PROBE)

    def test_exact_reproduction_is_required_before_authentication_or_inference(self):
        with patch.object(repair, "live", return_value=EVIDENCE), patch.object(transport, "get_access_token") as auth, \
                patch.object(transport, "create_response") as infer, patch.object(repair, "output") as output:
            repair.propose(201)
            auth.assert_not_called()
            infer.assert_not_called()
            output.assert_not_called()
            with patch.object(discovery_aichi, "_events", return_value=PROBE.incorrect):
                infer.return_value = response()
                repair.propose(201)
            auth.assert_called_once_with(for_repair=True)
            infer.assert_called_once()
            output.assert_called_once_with("proposal", proposal.encode(EXAMPLE))

    def test_no_fallback_to_the_issue_diagnosis_account(self):
        env = {"OPENAI_WIF_AUDIENCE": "https://api.openai.com/v1", "OPENAI_IDENTITY_PROVIDER_ID": "idp_test",
               "OPENAI_ISSUE_ANALYSIS_SERVICE_ACCOUNT_ID": "user-onlyforanalysis"}
        with patch.dict(os.environ, env, clear=True), patch.object(transport, "_request_json") as api:
            with self.assertRaisesRegex(transport.TransportError, "OPENAI_REPAIR_SERVICE_ACCOUNT_ID"):
                transport.get_access_token(for_repair=True)
            api.assert_not_called()


class Isolation(IsolatedTest):
    def test_no_secrets_network_repository_or_candidate_output_in_subprocess(self):
        with patch.dict(os.environ, {"GH_TOKEN": "private", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "private"}), \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
            repair_sandbox.sandbox(Path("/only/fixtures"))
        args, kwargs = run.call_args
        for required in ("--unshare-all", "--clearenv", "--disable-userns", "--ro-bind"):
            self.assertIn(required, args[0])
        self.assertNotIn("--share-net", args[0])
        self.assertNotIn(str(ROOT), args[0])
        self.assertEqual(kwargs["env"], {})
        self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)

    def test_no_fallback_and_no_digest_if_either_phase_fails(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "output"
            env = {"EVIDENCE": EVIDENCE.encode(), "PROPOSAL": proposal.encode(EXAMPLE),
                   "GITHUB_OUTPUT": str(path), "ISSUE_NUMBER": "201"}
            with patch.dict(os.environ, env), patch.object(sys, "argv", ["repair_collector", "verify"]):
                for result in ([OSError("missing bwrap")], [ValueError("not red")], [None, ValueError("not green")]):
                    with (patch.object(repair_sandbox, "sandbox", side_effect=result),
                          self.assertRaises((OSError, ValueError))):
                        repair.main()
                    self.assertFalse(path.exists())
                with patch.object(repair_sandbox, "sandbox") as isolated:
                    repair.main()
                self.assertEqual(len(isolated.call_args_list), 2)
                self.assertEqual(isolated.call_args_list[0].args[1:], ("test_aichi_period_issue_201",))
                self.assertEqual(len(isolated.call_args_list[1].args), 1)
                self.assertRegex(path.read_text(), r"^digest=[0-9a-f]{64}\n$")



class Publisher(IsolatedTest):
    def setUp(self):
        super().setUp()
        self.changes = proposal.files(proposal.encode(EXAMPLE), 201, PROBE)
        env = {"GITHUB_EVENT_NAME": "workflow_run", "GITHUB_SHA": BASE,
               "GITHUB_WORKFLOW_REF": f"{REPO}/.github/workflows/report-data-defect.yml@refs/heads/main",
               "VERIFIED_DIGEST": proposal.digest(self.changes)}
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.issue = {"number": 201, "state": "open", "locked": False, "title": TITLE, "body": EVIDENCE.body(),
                      "user": {"id": BOT_ID, "login": BOT_LOGIN, "type": "Bot"},
                      "comments": 0, "labels": [], "assignees": []}
        self.responses = {"issues/201": self.issue, "git/ref/heads/main": {"object": {"sha": BASE}},
                          "git/matching-refs/heads/repair/collector-issue-201": [],
                          "pulls?state=all&head=BootGeekun%3Arepair%2Fcollector-issue-201&per_page=1": []}
        self.enterContext(patch.object(repair.admission, "api", side_effect=self.responses.__getitem__))
        self.enterContext(patch.object(repair, "live_evidence", return_value=EVIDENCE))
        self.enterContext(patch.object(repair, "git", return_value=b"f" * 40))
        self.posts = []
        self.enterContext(patch.object(repair, "post", side_effect=self.post))

    def post(self, path, payload):
        self.posts.append((path, payload))
        return {"git/trees": {"sha": "e" * 40},
                "git/commits": {"sha": TIP, "parents": [{"sha": BASE}], "tree": {"sha": "e" * 40}},
                "git/refs": {"ref": "refs/heads/repair/collector-issue-201", "object": {"sha": TIP}},
                "pulls": {"number": 203, "head": {"sha": TIP}, "base": {"ref": "main"}, "draft": True}}[path]

    def test_only_two_controlled_paths_new_ref_and_one_unmerged_draft(self):
        repair.publish(201, self.changes)
        self.assertEqual([name for name, _ in self.posts], ["git/trees", "git/commits", "git/refs", "pulls"])
        entries = self.posts[0][1]["tree"]
        self.assertEqual([entry["path"] for entry in entries],
                         ["scripts/discovery_aichi.py", "tests/test_aichi_period_issue_201.py"])
        self.assertEqual(entries[1]["content"], PROBE.test())
        self.assertEqual(self.posts[2][1], {"ref": "refs/heads/repair/collector-issue-201", "sha": TIP})
        self.assertIs(self.posts[-1][1]["draft"], True)
        self.assertNotIn("Closes", self.posts[-1][1]["body"])

    def test_no_writes_on_tampering_user_hold_stale_main_or_existing_pr(self):
        for key, value in [("state", "closed"), ("locked", True), ("comments", 1), ("labels", ["hold"]),
                           ("body", EVIDENCE.body() + " other"), ("user", {"id": BOT_ID, "type": "User"}),
                           ("pull_request", {})]:
            with patch.dict(self.issue, {key: value}), self.assertRaises(ValueError):
                repair.publish(201, self.changes)
        for key in list(self.responses)[1:]:
            changed = {"object": {"sha": TIP}} if key == "git/ref/heads/main" else [{}]
            with patch.dict(self.responses, {key: changed}), self.assertRaises(ValueError):
                repair.publish(201, self.changes)
        with self.assertRaises(ValueError):
            repair.publish(201, {**self.changes, "extra": "not verified"})
        self.assertFalse(self.posts)

    def test_stale_prepared_commit_cannot_create_a_ref(self):
        with patch.object(repair, "live", side_effect=[EVIDENCE, ValueError("changed")]), self.assertRaises(ValueError):
            repair.publish(201, self.changes)
        self.assertEqual([name for name, _ in self.posts], ["git/trees", "git/commits"])

    def test_workflows_separate_authorities(self):
        workflows = ROOT / ".github/workflows"
        report = (workflows / "report-data-defect.yml").read_text()
        read, rest = report.split("\n  record:\n")
        writer, call = rest.split("\n  repair:\n")
        self.assertNotIn(": write", read)
        self.assertIn("issues: write", writer)
        self.assertNotIn("id-token: write", writer)
        self.assertIn("needs.record.outputs.created != ''", call)
        self.assertNotIn("actions: write", report)
        wf = (workflows / "repair-collector.yml").read_text()
        propose, rest = wf.split("\n  verify:\n")
        test, publish = rest.split("\n  publish:\n")
        self.assertIn("id-token: write", propose)
        self.assertNotIn(": write", test)
        self.assertNotIn("secrets.", propose + test)
        self.assertNotIn("id-token: write", publish)
        self.assertIn("environment: collector-repair", publish)
        self.assertIn("needs.verify.outputs.digest", publish)
        self.assertNotIn("DATA_PUBLISHER_PRIVATE_KEY", wf)
        self.assertNotIn("workflow_dispatch", wf)
        self.assertNotIn("pull_request_target", wf + report)
        self.assertEqual(wf.count("persist-credentials: false"), 3)
