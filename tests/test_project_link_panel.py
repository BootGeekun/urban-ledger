"""A private panel round can be completed and replayed without an API credential."""
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from insights.projects import write_private
from project_links import __main__ as cli
from project_links.panel import Panel
from project_link_fixture import frozen_inventory


class PanelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data = frozen_inventory()
        keys = ["mlit-urban-certifications:35", "osaka-city-eia:city-40"]
        cls.data = {**data, "records": {k: data["records"][k] for k in keys}}

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.out = self.root / "review.json"
        self.work = self.root / "round"
        self.enterContext(patch.object(cli, "state_path", side_effect=AssertionError))
        self.enterContext(patch.object(cli, "inventory", return_value=self.data))
        self.enterContext(patch("draft_regional_insight.request_once", side_effect=AssertionError))

    def run_panel(self, *options, status=0):
        summary = StringIO()
        with redirect_stdout(summary), redirect_stderr(StringIO()):
            try:
                code = cli.main(["--panel", str(self.work), *map(str, options)])
            except SystemExit as error:
                code = error.code
        self.assertEqual(code, status)
        return json.loads(summary.getvalue()) if summary.getvalue() else {}

    def requests(self, role):
        p = self.work / f"{role}.questions.json"
        self.assertEqual(p.stat().st_mode & 0o777, 0o600)
        return json.loads(p.read_bytes())["questions"]

    def respond(self, role, *, agree):
        [(key, question)] = self.requests(role).items()
        cards = json.loads(question["input"])
        vote = {"relation": "same" if agree else "hold", "basis": "name_site" if agree else "uncertain"}
        for side, card in cards.items():
            vote[side.lower() + "Title"] = card["title"]
            vote[side.lower() + "Place"] = card["places"][0]
        write_private(self.work / f"{role}.answers.json", json.dumps({"role": role, "answers": {key: vote}}))
        return key, cards

    def test_blind_rounds_arbiter_and_offline_replay(self):
        start = self.run_panel("--out", self.out)
        self.assertEqual(start["openQuestions"], {"analyst": 1, "skeptic": 1, "arbiter": 0})
        self.assertFalse(start["complete"])
        a, first = self.respond("analyst", agree=True)
        b, second = self.respond("skeptic", agree=False)
        self.assertNotEqual(a, b)
        self.assertEqual(first["A"], second["B"])
        self.assertEqual(first["B"], second["A"])
        self.assertEqual(self.run_panel()["openQuestions"], {"analyst": 0, "skeptic": 0, "arbiter": 1})
        c, third = self.respond("arbiter", agree=True)
        self.assertEqual(first, third)
        self.assertNotIn(c, (a, b))
        end = self.run_panel("--out", self.out)
        self.assertEqual((end["complete"], end["requestsSent"], end["linkedRootCount"]), (True, 0, 1))
        self.assertEqual(end["inputStatus"], "local_panel")
        self.assertEqual(set(end["openQuestions"].values()), {0})
        files = {p: p.stat().st_mtime_ns for p in self.work.iterdir()}
        self.assertEqual(self.run_panel("--verify", self.out), end)
        self.assertEqual(files, {p: p.stat().st_mtime_ns for p in self.work.iterdir()})
        report = json.loads(self.out.read_bytes())
        [decision] = report["decisions"]
        self.assertEqual(decision["reason"], "adjudicated")
        self.assertTrue(all("model" not in v and v["engine"] == "local-panel" for v in decision["votes"]))
        with patch("project_links.matching.POLICY", "changed"):
            self.run_panel("--verify", self.out, status=2)
            self.assertEqual(self.run_panel()["openQuestions"], start["openQuestions"])

    def test_conflicting_wrong_role_and_unsafe_paths_fail_closed(self):
        self.run_panel("--execute", "--out", self.out, status=2)
        self.run_panel("--actions-summary", status=2)
        self.run_panel()
        self.respond("analyst", agree=True)
        path = self.work / "analyst.answers.json"
        path.rename(self.work / "skeptic.answers.json")
        self.run_panel(status=2)
        self.assertFalse(self.out.exists())
        self.work.chmod(0o755)
        with self.assertRaises(ValueError):
            Panel(self.work)

    def test_cannot_lose_history_answers_or_replace_result_from_another_panel(self):
        self.run_panel()
        self.respond("analyst", agree=True)
        self.respond("skeptic", agree=True)
        self.assertTrue(self.run_panel("--out", self.out)["complete"])
        saved = self.out.read_bytes()
        with patch.object(self, "work", self.root / "typo"):
            self.run_panel("--out", self.out, status=2)
        ballots = self.work / "skeptic.answers.json"
        previous = ballots.read_bytes()
        ballots.unlink()
        self.run_panel("--out", self.out, status=2)
        write_private(ballots, previous.decode())
        (self.work / "inputs.json").unlink()
        self.run_panel("--verify", self.out, status=2)
        self.run_panel("--out", self.out, status=2)
        self.assertEqual(self.out.read_bytes(), saved)

    def test_no_report_can_overwrite_a_round_file(self):
        for name in ("inputs.json", "analyst.questions.json", "skeptic.answers.json"):
            self.run_panel("--out", self.work / name, status=2)
            self.assertFalse((self.work / name).exists())

    def test_unverifiable_answer_is_an_error_not_an_automatic_tie_break(self):
        self.run_panel()
        self.respond("analyst", agree=True)
        self.respond("skeptic", agree=True)
        path = self.work / "analyst.answers.json"
        data = json.loads(path.read_bytes())
        next(iter(data["answers"].values()))["aPlace"] = "架空の地名"
        write_private(path, json.dumps(data))
        result = self.run_panel(status=1)
        self.assertEqual(result["failedPairs"], 1)
        self.assertEqual(result["openQuestions"]["arbiter"], 0)
        self.assertEqual(result["openQuestions"]["analyst"], 1)
        self.assertEqual(result["openQuestions"]["skeptic"], 0)
        self.respond("analyst", agree=True)
        self.assertEqual(self.run_panel()["linkedRootCount"], 1)
        self.assertEqual(result["linkedRootCount"], 0)


if __name__ == "__main__":
    unittest.main()
