"""Replay a statistical update without credentials, a publisher or a live download."""

from contextlib import chdir
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import repair_replay as replay
from source_update_pr import git, sha
from verify_public_data import CHECKS, include_reading_guard, select_checks


class Preparation(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"GH_TOKEN": "secret", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "secret"}))

    def collect(self, source, stage, changed):
        plan = json.dumps({"revision": "example", "changed": changed}).encode()
        with patch.object(replay.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, plan)) as run:
            self.assertIsNone(replay.collect(SimpleNamespace(source=source, stage=stage), self.folder))
        for call in run.call_args_list:
            self.assertEqual(set(call.kwargs["env"]), {"PATH", "HOME", "TMPDIR", "LANG"})
            self.assertEqual(call.kwargs["env"]["TMPDIR"], str(self.folder))
            self.assertEqual(call.kwargs["cwd"], self.folder / "repo")
            if "restore.py" in call.args[0][2]:
                self.assertTrue(call.kwargs["check"])
        return [call.args[0][2:] for call in run.call_args_list]

    def test_only_changed_plans_restore_inputs_between_check_and_prepare(self):
        source = "resident-registry"
        for stage in ("prepare", "rebuild"):
            with self.subTest(stage=stage):
                self.assertEqual(len(self.collect(source, stage, False)), 1)
                check, restore, prepare = self.collect(source, stage, True)
                self.assertIn("check_resident_registry_update.py", check)
                self.assertEqual(restore, ["scripts/table_restore.py", "--prepare", source, "--plan",
                                                str(self.folder / "plan.json"), "--install"])
                self.assertIn("prepare_resident_registry_update.py", prepare)
        self.assertEqual(len(self.collect(source, "check", True)), 1)

    def test_station_plan_controls_whether_a_zip_is_needed(self):
        source = "station-passengers"
        self.assertEqual(len(self.collect(source, "prepare", False)), 1)
        _, restore, _ = self.collect(source, "prepare", True)
        self.assertEqual(restore, ["scripts/table_restore.py", "--prepare", source, "--plan",
                                   str(self.folder / "plan.json"), "--install"])

    def test_l02_preparation_needs_both_the_registry_and_the_land_archive(self):
        source = "prefecture-land-price-survey"
        _, *inputs, _ = self.collect(source, "prepare", True)
        self.assertCountEqual(inputs, [
            ["scripts/table_restore.py", "--prepare", source, "--plan", str(self.folder / "plan.json"), "--install"],
            ["scripts/land_restore.py", "--prepare", source, "--plan", str(self.folder / "plan.json"), "--install"],
        ])

    def test_rebuild_uses_the_verified_paths_and_avoids_unrelated_archives(self):
        with patch.object(replay, "restore") as restore:
            replay.restore_for_rebuild(self.folder, "retail-rent", ["data/raw/rent/retail-prices/current.json"])
            restore.assert_not_called()
            replay.restore_for_rebuild(self.folder, "prefecture-land-price-survey",
                                       ["data/raw/prefecture-land-price-survey/manifest.json"])
            restore.assert_called_once_with(self.folder, "table_restore", "--checks", "prefecture-land-price-survey",
                                            "prefecture-land-price-survey-history")
        with patch.object(replay, "restore") as restore:
            replay.restore_for_rebuild(self.folder, "land-prices", [
                "data/raw/land-prices/manifest.json", "data/published/appraisal-roads/current.json",
            ])
            self.assertEqual(restore.call_args_list, [
                call(self.folder, "table_restore", "--checks", *CHECKS),
                call(self.folder, "land_restore", "--all"),
            ])


class FreshRebuild(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        repo = self.folder / "repo"
        repo.mkdir()
        self.enterContext(chdir(repo))
        self.enterContext(patch.object(replay, "ROOT", repo))
        self.enterContext(patch.dict(os.environ, {"GH_TOKEN": "secret", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "secret"}))
        for directory in ("scripts", "data/raw/resident-registry", "data/raw/prefecture-land-price-survey"):
            Path(directory).mkdir(parents=True)
        self.manifest = Path("data/raw/resident-registry/manifest.json")
        self.manifest.write_text("adopted")
        self.book = self.manifest.parent / "juki2031.xlsx"
        Path("data/raw/prefecture-land-price-survey/manifest.json").write_text('{"year": 2031}')
        Path(".gitignore").write_text("/data/raw/resident-registry/*.xlsx\n")
        # Record what each real subprocess sees on disk on either side of checkout.
        for script in ("table_restore", "land_restore", "verify_public_data"):
            Path(f"scripts/{script}.py").write_text("""
import json, os, sys
from pathlib import Path
assert "GH_TOKEN" not in os.environ and "ACTIONS_ID_TOKEN_REQUEST_TOKEN" not in os.environ
raw = Path("data/raw/resident-registry")
if sys.argv[0].endswith("table_restore.py"):
    (raw / "juki2031.xlsx").write_bytes(b"adopted workbook")
    (raw / "juki2030.xlsx").write_bytes(b"older workbook")
with Path("../steps").open("a") as stream:
    print(json.dumps([sys.argv, (raw / "manifest.json").read_text()]), file=stream)
""")
        git("init", "-q")
        git("add", "-A")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgSign=false",
            "commit", "-qm", "Adopted fixtures")
        self.base = sha(git("rev-parse", "HEAD"))
        self.manifest.write_text("proposed")
        self.book.write_bytes(b"proposed\x00workbook")
        git("add", "-f", "--", str(self.manifest), str(self.book))
        (self.folder / "proposal.patch").write_bytes(git("diff", "--cached", "--binary"))
        git("restore", "--source=HEAD", "--staged", "--worktree", "--", "data")

    def test_base_inputs_precede_the_disposable_patch_and_actual_verification_uses_proposed_bytes(self):
        replay.verify_fresh("resident-registry", self.folder)
        checks = include_reading_guard(select_checks([self.manifest.as_posix()])[0])
        steps = [json.loads(line) for line in (self.folder / "steps").read_text().splitlines()]
        self.assertEqual(steps, [
            [["scripts/table_restore.py", "--checks", *checks, "--install"], "adopted"],
            [["scripts/land_restore.py", "--series", "L02", "--year", "2031", "--install"], "adopted"],
            [["scripts/verify_public_data.py", "--base", self.base], "proposed"],
        ])
        self.assertEqual(self.book.read_bytes(), b"proposed\x00workbook")
        self.assertEqual((self.book.parent / "juki2030.xlsx").read_bytes(), b"older workbook")
        self.assertEqual(git("status", "--porcelain=v1"), b"")

    def test_restore_failure_prevents_checkout_and_verification(self):
        Path("scripts/table_restore.py").write_text("raise SystemExit(2)\n")
        with self.assertRaises(subprocess.CalledProcessError):
            replay.verify_fresh("resident-registry", self.folder)
        self.assertEqual(sha(git("rev-parse", "HEAD")), self.base)
        self.assertFalse((self.folder / "steps").exists())
