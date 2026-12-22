"""No network, provider or live ledger. Exercise the subscriber as one transaction."""
from contextlib import nullcontext, redirect_stderr
from hashlib import sha256
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import tarfile
from types import SimpleNamespace
from unittest.mock import patch

from test_project_link_tracking import EditionFixture
from test_project_link_state import TOKYO, FIRST, SECOND, observation, response
from insights import budget
from insights.project_analysis import fingerprint, signatures
from insights.projects import write_private
from project_links import adoption, checkpoint, follow_budget, refresh


def save(path, obj):
    write_private(path, json.dumps(obj))


class RefreshTests(EditionFixture):
    def setUp(self):
        super().setUp()
        self.pair()
        self.article()
        self.stage = self.root.parent / "editor"
        self.stage.mkdir()
        self.args = SimpleNamespace(work=self.root.parent / "work", app=self.root.parent / "reader",
                                    edition=self.stage, cases=self.root.parent / "cases.json", panel=None,
                                    execute=False, max_requests=4, mode="adopted", trial=False)
        self.trace["story"]["citationDigest"] = fingerprint(self.spec["projects"][0]["evidence"])
        save(self.stage / "trace.json", self.trace)
        save(self.stage / "review.json", self.edition)
        save(self.stage / "fingerprints.json", {"reports": signatures(self.edition), "asOf": self.edition["asOf"]})
        save(self.args.cases, self.spec)
        self.new = self.args.work / "latest"
        self.tag = self.enterContext(patch.object(adoption, "snapshot", return_value=(FIRST, "tree")))
        self.archive = self.enterContext(patch.object(adoption, "materialize", side_effect=lambda *a: nullcontext(self.root)))
        self.enterContext(patch.object(adoption, "implementation", return_value="reader"))
        self.enterContext(patch.object(adoption, "git", return_value=b""))
        self.enterContext(patch.object(refresh, "state_path", return_value=self.db_path))
        self.enterContext(patch.dict(os.environ, {"OPENAI_API_KEY": "mock", "GITHUB_ACTIONS": "false",
                                                 "RUNNER_ENVIRONMENT": "test"}))
        self.render = self.enterContext(patch.object(checkpoint.subprocess, "run", side_effect=self.draw))

    @staticmethod
    def draw(command, **kwargs):
        assert "OPENAI_API_KEY" not in kwargs["env"]
        tracking = Path(command[-1]).read_text()
        assert "requestId" not in tracking
        write_private(Path(command[-2]), "<!doctype html>" + tracking)

    def run_once(self):
        return refresh.refresh(self.args)

    def test_unchanged_main_skips_archive_and_reader_and_paid_resumes_only_to_limit(self):
        self.args.execute = True
        self.args.max_requests = 1
        first = self.run_once()
        self.assertEqual((first["sent"], first["pending"], first["recheck"]), (1, 1, 1))
        second = self.run_once()
        self.assertEqual((second["sent"], second["pending"], second["recheck"]), (1, 0, 0))
        self.tag.return_value = (SECOND, "tree")
        self.assertEqual(self.run_once()["result"], "unchanged")
        self.assertEqual((self.archive.call_count, self.render.call_count, self.send.call_count), (2, 2, 2))

    def test_separate_manual_reviewer_archive_seeds_only_the_same_valid_questions(self):
        panel = self.args.panel = self.root.parent / "vote"
        self.assertEqual(self.run_once()["pending"], 1)
        for role in ("analyst", "skeptic"):
            questions = json.loads((panel / f"{role}.questions.json").read_bytes())["questions"]
            answers = {key: json.loads(response({**obj, "model": "mock"}, None, None)["output"][0]["content"][0]["text"])
                       for key, obj in questions.items()}
            save(panel / f"{role}.answers.json", {"role": role, "answers": answers})
        self.assertEqual(self.run_once()["verified"], 2)
        self.args.execute = True
        self.assertEqual(self.run_once()["sent"], 0)
        self.append(TOKYO, observation(status="手続き中"))
        self.tag.return_value = SECOND, "new publication"
        edited = self.run_once()
        self.assertEqual((edited["identity"], edited["content"], edited["sent"], edited["recheck"]), (0, 1, 0, 1))
        self.append(TOKYO, observation(aliases=["以前の呼び方"]))
        self.tag.return_value = SECOND, "other identity"
        new = self.run_once()
        self.assertEqual((new["identity"], new["sent"], new["candidateInputs"]), (1, 2, 1))
        self.assertEqual(self.run_once()["result"], "unchanged")
        self.assertEqual(self.send.call_count, 2)
        self.args.panel = None
        with self.assertRaises(ValueError):
            self.run_once()

    def test_failure_or_main_advancing_mid_build_never_advances_success(self):
        self.args.execute = True
        self.run_once()
        before = self.new.resolve()
        self.append(TOKYO, observation(aliases=["旧称"]))
        self.tag.side_effect = [(SECOND, "tree2"), (SECOND, "tree3")]
        with self.assertRaises(ValueError):
            self.run_once()
        self.assertEqual(self.new.resolve(), before)
        self.tag.side_effect = None
        self.tag.return_value = (SECOND, "tree3")
        self.render.side_effect = OSError()
        with self.assertRaises(OSError):
            self.run_once()
        self.assertEqual(self.new.resolve(), before)
        self.render.side_effect = self.draw
        result = self.run_once()
        self.assertNotEqual(self.new.resolve(), before)
        self.assertEqual((result["sent"], result["identity"], self.send.call_count), (0, 1, 4))

    def test_no_new_reservations_after_uncertain_cost_even_if_a_different_candidate_arrives(self):
        self.send.side_effect = TimeoutError("no receipt")
        self.args.execute = True
        first = self.run_once()
        self.assertEqual(first["failed"], 1)
        self.assertTrue(first["billingHeld"])
        second = self.run_once()
        self.assertEqual(second["result"], "unchanged")
        self.assertTrue(second["billingHeld"])
        self.append(TOKYO, observation(aliases=["旧称"]))
        self.tag.return_value = (SECOND, "tree2")
        self.assertEqual(self.run_once()["sent"], 0)
        self.assertEqual(self.run_once()["result"], "unchanged")
        self.assertEqual(self.send.call_count, 1)
        with budget.connect(self.db_path) as db:
            self.assertTrue(follow_budget.suspended(db))

    def test_budget_resumes_only_after_month_change(self):
        self.args.execute = True
        with patch.object(budget, "MONTHLY_LIMIT", 0), patch.object(refresh, "_month", return_value="2026-10"):
            self.assertGreater(self.run_once()["blocked"], 0)
            self.assertEqual(self.run_once()["result"], "unchanged")
        with patch.object(refresh, "_month", return_value="2026-11"):
            self.assertEqual(self.run_once()["sent"], 2)

    def test_lost_or_rolled_back_budget_even_with_same_id_is_never_recreated(self):
        self.args.execute = True
        self.args.max_requests = 1
        self.run_once()
        saved = self.db_path.read_bytes()
        self.run_once()
        self.db_path.write_bytes(saved)
        with self.assertRaises(ValueError):
            self.run_once()
        self.db_path.unlink()
        with self.assertRaises(ValueError):
            self.run_once()
        self.assertFalse(self.db_path.exists())
        self.assertEqual(self.send.call_count, 2)

    def test_new_selector_on_identical_document_is_rejected_before_votes(self):
        self.args.execute = True
        self.spec["projects"][0]["evidence"]["anchor"]["record"]["value"] = "2"
        save(self.args.cases, self.spec)
        with self.assertRaisesRegex(ValueError, "selector"):
            self.run_once()
        self.send.assert_not_called()

    def test_old_review_needs_an_existing_file_manifest(self):
        del self.trace["story"]["citationDigest"]
        save(self.stage / "trace.json", self.trace)
        with self.assertRaises(OSError):
            self.run_once()
        files = [self.args.cases, *self.stage.glob("*.json")]
        write_private(self.stage.parent / "SHA256SUMS", "\n".join(
            f"{sha256(file.read_bytes()).hexdigest()}  {file.relative_to(self.stage.parent)}" for file in files))
        self.run_once()
        self.args.cases.write_bytes(self.args.cases.read_bytes() + b"\n")
        with self.assertRaises(ValueError):
            self.run_once()

    def test_trial_cannot_advance_the_seed_history_or_change_its_directory(self):
        self.args.panel = self.root.parent / "panel"
        self.run_once()
        original = {x: x.read_bytes() for x in self.args.panel.iterdir()}
        self.args.trial, self.args.mode = True, "trial"
        with self.assertRaises(ValueError):
            self.run_once()
        self.args.work = self.root.parent / "sim"
        self.append(TOKYO, observation(status="trial"))
        self.run_once()
        self.assertEqual(original, {x: x.read_bytes() for x in self.args.panel.iterdir()})
        self.args.execute = True
        with self.assertRaises(ValueError):
            self.run_once()
        self.send.assert_not_called()

    def test_torn_first_swap_and_previous_output_corruption(self):
        real = Path.replace
        def interrupt(path, destination):
            if path.name.startswith(".pending-"):
                raise OSError("interrupted")
            return real(path, destination)
        with patch.object(Path, "replace", interrupt), self.assertRaises(OSError):
            self.run_once()
        self.assertFalse(self.new.exists())
        self.assertEqual(self.run_once()["result"], "built")
        (self.new / "tracking.json").write_text("{}")
        with self.assertRaises(ValueError):
            self.run_once()

    def test_rejected_panel_vote_archive_and_reader_failure_do_not_leak_or_publish(self):
        self.args.panel = self.root.parent / "panel"
        self.render.side_effect = lambda c, **kw: write_private(Path(c[-2]), "incomplete")
        with self.assertRaises(ValueError):
            self.run_once()
        self.assertFalse(self.new.exists())
        self.assertFalse((self.args.panel / "inputs.json").exists())
        self.render.side_effect = self.draw
        self.run_once()
        self.args.execute = True
        with self.assertRaises(ValueError):
            self.run_once()
        self.send.assert_not_called()

    def test_hosted_runner_cannot_access_credentials_or_sources(self):
        with patch.dict(os.environ, GITHUB_ACTIONS="true"), self.assertRaises(ValueError):
            self.run_once()
        self.tag.assert_not_called()
        self.send.assert_not_called()

    def test_first_question_write_interruption_keeps_a_restartable_round(self):
        self.args.panel = self.root.parent / "panel"
        def interrupted(file, content):
            if file.name == "skeptic.questions.json":
                raise OSError("test")
            write_private(file, content)
        with patch("project_links.panel.write_private", side_effect=interrupted), self.assertRaises(OSError):
            self.run_once()
        self.assertFalse(self.new.exists())
        self.assertEqual(self.run_once()["pending"], 1)
        self.assertTrue((self.args.panel / "skeptic.questions.json").is_file())

    def test_cli_errors_report_the_stage_without_private_details(self):
        self.tag.side_effect = OSError("sensitive directory name")
        errors = StringIO()
        command = [arg for option in ("work", "app", "edition", "cases")
                   for arg in ("--" + option, str(getattr(self.args, option)))]
        with redirect_stderr(errors), patch.object(os, "umask"):
            self.assertEqual(refresh.main(command), 1)
        self.assertEqual(json.loads(errors.getvalue())["stage"], "main")
        self.assertNotIn("sensitive", errors.getvalue())

    def test_bad_git_stream_survives_one_poll(self):
        pause = []
        def stop(seconds):
            pause.append(seconds)
            raise KeyboardInterrupt()
        with patch.object(refresh, "refresh", side_effect=tarfile.ReadError("truncated")), \
                patch.object(refresh.time, "sleep", side_effect=stop), redirect_stderr(StringIO()), \
                patch.object(os, "umask"), self.assertRaises(KeyboardInterrupt):
            refresh.main(["--watch", "--work", "w", "--app", "a", "--edition", "e", "--cases", "f"])
        self.assertEqual(pause, [10800])

    def test_archive_rejects_traversal_links_programs_and_unrelated_files(self):
        for name, kind in [("../x", tarfile.REGTYPE), (adoption.DATA[1] + "/link.json", tarfile.SYMTYPE),
                           ("scripts/run.py", tarfile.REGTYPE), ("other/x.json", tarfile.REGTYPE)]:
            payload = BytesIO()
            with tarfile.open(fileobj=payload, mode="w") as archive:
                item = tarfile.TarInfo(name)
                item.type = kind
                item.size = 1
                archive.addfile(item, BytesIO(b"a"))
            payload.seek(0)
            with self.subTest(name=name), self.assertRaises(ValueError):
                adoption.unpack(payload, self.stage)
