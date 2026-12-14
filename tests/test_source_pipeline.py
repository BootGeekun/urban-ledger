from contextlib import redirect_stderr
from dataclasses import replace
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import source_pipeline as pipeline
from source_registry import EXCEL_OBSERVATION, SALE_OBSERVATION, SALE_OFFERS, SCRIPTS, SOURCES, build_registry


PLAN = b'{"changed":true,"revision":"2026-12:test","candidates":[{"year":2026}]}\n'


class SourcePipelineTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.output = self.directory / "annual plan.json"
        self.patch = self.directory / "update.patch"
        self.adapter_process = self.enterContext(patch.object(pipeline.subprocess, "run"))
        self.adapter_process.return_value = subprocess.CompletedProcess([], 0, stdout=PLAN)

    def main(self, *args):
        return pipeline.main(list(map(str, args)))

    def assert_exit(self, status, *args):
        with redirect_stderr(StringIO()) as errors, self.assertRaises(SystemExit) as exit_:
            self.main(*args)
        self.assertEqual(exit_.exception.code, status)
        return errors.getvalue()

    def test_registry_rejects_duplicate_ids_and_invalid_scripts(self):
        retail = SOURCES["retail-rent"]
        with self.assertRaisesRegex(ValueError, "duplicate source ID"):
            build_registry((retail, retail))
        for script in ("../check_retail_rent_update.py", "update.sh"):
            with self.subTest(script=script), self.assertRaisesRegex(ValueError, "Invalid source script"):
                build_registry((replace(retail, check_script=script),))

    def test_only_selected_adapter_is_required_at_execution(self):
        for source in SOURCES.values():
            self.assertTrue((SCRIPTS / source.check_script).is_file(), source.id)
            self.assertTrue((SCRIPTS / source.prepare_script).is_file(), source.id)
        with patch.object(pipeline, "SCRIPTS", self.directory):
            self.assertIn("Source adapter is missing", self.assert_exit(1, "check", "--source", "land-prices"))
        self.adapter_process.assert_not_called()

    def test_excel_observation_and_environment_are_forwarded_selectively(self):
        hint = self.directory / "retry.json"
        env = {"GH_TOKEN": "secret", "ACTIONS_RUNTIME_TOKEN": "secret", "PYTHONPATH": "/injected",
               "PATH": "/usr/bin", "SSL_CERT_FILE": "/certificate", "LC_ALL": "C.UTF-8",
               "COLLECTION_RETRY_HINT": str(hint)}
        with patch.dict(os.environ, env, clear=True):
            status = self.main("check", "--source", "residential-condo-price-index", "--output", self.output,
                               "--observation-dir", self.directory)
        self.assertEqual(status, 0)
        self.assertEqual(self.output.read_bytes(), PLAN)
        self.adapter_process.assert_called_once_with(
            [sys.executable, "-B", str(SCRIPTS / "update_residential_condo_price_index.py"), "--check",
             "--observation", str(self.directory / EXCEL_OBSERVATION)],
            cwd=SCRIPTS.parent, env={"PATH": "/usr/bin", "SSL_CERT_FILE": "/certificate", "LC_ALL": "C.UTF-8",
                                    "COLLECTION_RETRY_HINT": str(hint)},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        )
        self.main("check", "--source", "resident-ages", "--output", self.output, "--observation-dir", self.directory)
        self.assertEqual(self.adapter_process.call_args.args[0], [
            sys.executable, "-B", str(SCRIPTS / "check_resident_ages_update.py"),
        ])

    def test_appraisal_subscription_key_is_only_passed_to_that_preparation(self):
        environment = {"GH_TOKEN": "github", "REINFOLIB_API_KEY": "subscription"}
        self.output.write_bytes(PLAN)
        with patch.dict(os.environ, environment, clear=True):
            for source in ("appraisal-roads", "property-tax-receipts"):
                for mode, arguments in (
                    ("check", ["--output", self.output]),
                    ("offline", ["--patch", self.patch]),
                    ("prepare", ["--patch", self.patch, "--plan", self.output, "--expected-revision", "2026-12:test"]),
                ):
                    with self.subTest(source=source, mode=mode):
                        self.assertEqual(self.main(mode, "--source", source, *arguments), 0)
                        command = self.adapter_process.call_args
                        expected = {"REINFOLIB_API_KEY": "subscription"} if (
                            source == "appraisal-roads" and mode == "prepare") else {}
                        self.assertEqual(command.kwargs["env"], expected)
                        self.assertNotIn("subscription", " ".join(command.args[0]))

    def test_reins_adapters_receive_the_same_dataset_during_check_and_preparation(self):
        for source in ("reins-monthly", "reins-activity"):
            with self.subTest(source=source):
                self.assertEqual(self.main("check", "--source", source, "--output", self.output), 0)
                self.assertEqual(self.adapter_process.call_args.args[0][2:], [
                    str(SCRIPTS / "update_reins.py"), "--check", "--source", source,
                ])
                self.assertEqual(self.main("prepare", "--source", source, "--plan", self.output,
                                           "--patch", self.patch, "--expected-revision=2026-12:test"), 0)
                self.assertEqual(self.adapter_process.call_args.args[0][2:], [
                    str(SCRIPTS / "update_reins.py"), "--expected-revision=2026-12:test",
                    "--patch", str(self.patch), "--source", source, "--plan", str(self.output),
                ])

    def test_housing_check_preserves_manual_review_report(self):
        report = b'{"needsReview":true,"unknown":["unknown workbook"]}\n'
        self.adapter_process.return_value = subprocess.CompletedProcess([], 65, stdout=report)
        self.assertEqual(self.main("check", "--source", "housing-starts", "--output", self.output), 65)
        self.assertEqual(self.output.read_bytes(), report)

    def test_pending_sale_review_is_passed_by_file_without_github_credentials(self):
        for source in SALE_OFFERS:
            with patch.dict(os.environ, {"GH_TOKEN": "sensitive"}, clear=True):
                self.assertEqual(self.main("check", "--source", source, "--output", self.output,
                                           "--observation-dir", self.directory), 0)
            command = self.adapter_process.call_args
            self.assertEqual(command.kwargs["env"], {})
            self.assertEqual(command.args[0][-2:], ["--observation", str(self.directory / SALE_OBSERVATION)])

    def test_sale_offer_checks_can_succeed_without_a_new_revision(self):
        unchanged = b'{"changed":false,"revision":"unchanged"}\n'
        self.adapter_process.return_value = subprocess.CompletedProcess([], 0, stdout=unchanged)
        for source in SALE_OFFERS:
            with self.subTest(source=source):
                self.assertEqual(self.main("check", "--source", source, "--output", self.output), 0)
                self.assertEqual(self.output.read_bytes(), unchanged)
                self.assertEqual(self.adapter_process.call_args.args[0][2:], [
                    str(SCRIPTS / "update_sale_offers.py"), "--check", "--source", source,
                ])
                self.assertEqual(self.main("offline", "--source", source, "--patch", self.patch), 0)
                self.assertEqual(self.adapter_process.call_args.args[0][2:], [
                    str(SCRIPTS / "update_sale_offers.py"), "--offline", "--patch", str(self.patch),
                    "--source", source,
                ])

    def test_successful_check_rejects_invalid_plan_before_writing(self):
        for report in (b"{}", b'{"changed":1,"revision":"valid"}', b'{"changed":true,"revision":"x\ny"}'):
            with self.subTest(report=report):
                self.adapter_process.return_value = subprocess.CompletedProcess([], 0, stdout=report)
                self.assert_exit(1, "check", "--source", "land-prices", "--output", self.output)
                self.assertFalse(self.output.exists())

    def test_prepare_passes_the_plan_only_to_sources_that_consume_it(self):
        self.output.write_bytes(PLAN)
        options = ("--plan", self.output, "--expected-revision=2026-12:test", "--patch", self.patch)
        self.adapter_process.return_value = subprocess.CompletedProcess([], 75)
        self.assertEqual(self.main("prepare", "--source", "land-prices", *options), 75)
        self.assertEqual(self.adapter_process.call_args.args[0], [
            sys.executable, "-B", str(SCRIPTS / "prepare_land_prices_update.py"), "--expected-revision=2026-12:test",
            "--patch", str(self.patch), "--plan", str(self.output),
        ])
        self.adapter_process.return_value = subprocess.CompletedProcess([], 65)
        self.assertEqual(self.main("prepare", "--source", "retail-rent", *options), 65)
        self.assertEqual(self.adapter_process.call_args.args[0], [
            sys.executable, "-B", str(SCRIPTS / "prepare_retail_rent_update.py"), "--expected-revision=2026-12:test",
            "--patch", str(self.patch),
        ])

    def test_prepare_rejects_missing_mismatched_and_unsafe_inputs_before_running_adapter(self):
        self.output.write_bytes(PLAN)
        options = ("--patch", self.patch, "--expected-revision=other")
        self.assertIn("requires --plan", self.assert_exit(1, "prepare", "--source", "land-prices", *options))
        self.assertIn("plan revision differs", self.assert_exit(
            1, "prepare", "--source", "land-prices", "--plan", self.output, *options,
        ))
        self.assert_exit(2, "check", "--source", "$(touch marker)")
        self.adapter_process.assert_not_called()

    def test_offline_runs_only_the_registered_verifier(self):
        self.assert_exit(1, "offline", "--source", "land-prices", "--patch", self.patch)
        self.adapter_process.assert_not_called()
        self.assertEqual(self.main("offline", "--source", "retail-rent", "--patch", self.patch), 0)
        self.assertEqual(self.adapter_process.call_args.args[0], [
            sys.executable, "-B", str(SCRIPTS / "prepare_retail_rent_update.py"), "--offline", "--patch", str(self.patch),
        ])


if __name__ == "__main__":
    unittest.main()
