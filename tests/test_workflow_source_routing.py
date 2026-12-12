import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from textwrap import dedent
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
DISPATCH = (WORKFLOWS / "check-data-updates.yml").read_text()
REUSABLE = (WORKFLOWS / "update-source.yml").read_text()
WEEKLY = (WORKFLOWS / "check-census-small-areas.yml").read_text()


class WorkflowSourceRouting(unittest.TestCase):
    def setUp(self):
        self.options = json.loads(re.search(r"(?m)^\s*options: (\[[^\n]+\])$", DISPATCH)[1])
        expression = re.search(r"(?s)source: >-\s+\$\{\{ (fromJSON\(.*?) \}\}", DISPATCH)[1]
        self.expression = " ".join(expression.split())
        self.scheduled, self.individual, self.invalid = (
            json.loads(literal) for literal in re.findall(r"'(\[\"[^']+\])'", self.expression)
        )

    def test_dispatch_lists_match_the_reusable_source_handlers(self):
        self.assertEqual(self.options, ["all", *self.scheduled, "development-projects"])
        self.assertEqual(self.scheduled, self.individual)
        self.assertEqual(len(self.scheduled), len(set(self.scheduled)))
        self.assertIn("default: all", DISPATCH)
        weekly = re.search(r"(?m)^      source: ([a-z-]+)$", WEEKLY)[1]
        self.assertNotIn(weekly, self.scheduled)
        expected = set(self.scheduled) | {weekly}
        handlers = re.findall(r'case "\$SOURCE" in\n(.*?)\n\s*esac', REUSABLE, re.DOTALL)
        self.assertEqual(len(handlers), 3)
        for handler in handlers:
            routes = dict(re.findall(r"(?m)^ +([a-z-]+)\)[^;]*?\b(scripts/[a-z0-9_]+\.py)", handler))
            self.assertEqual(set(routes), expected)
            for script in routes.values():
                self.assertTrue((ROOT / script).is_file(), script)

    def test_project_collection_shares_the_timer_and_skips_the_statistics_matrix_when_selected(self):
        projects = (WORKFLOWS / "collect-development-discovery.yml").read_text()
        self.assertNotIn("  schedule:", projects)
        self.assertIn('cron: "13 */3 * * *"', DISPATCH)
        self.assertIn("inputs.source != 'development-projects'", DISPATCH)
        self.assertIn("uses: ./.github/workflows/collect-development-discovery.yml", DISPATCH)
        self.assertIn("due_only: true", DISPATCH)

    def test_individual_backups_cover_the_same_eight_windows(self):
        hours = re.findall(r'cron: "43 (\d+) \* \* \*"', DISPATCH)
        self.assertEqual(sorted(map(int, hours)), list(range(2, 24, 3)))
        self.assertEqual(DISPATCH.count("cron:"), 9)
        self.assertEqual(DISPATCH.count("needs.tick.outputs.proceed == 'true'"), 2)
        self.assertIn("steps.seen.outputs.cache-hit != 'true'", DISPATCH)
        self.assertIn("key: public-data-tick-v1-${{ steps.window.outputs.start }}", DISPATCH)
        self.assertIn("due_only: ${{ github.event_name == 'schedule' || inputs.scheduled == true }}", DISPATCH)
        self.assertEqual(REUSABLE.count("github.event_name == 'schedule' || inputs.due_only"), 3)

    def test_scheduled_window_shell_uses_actual_time_and_only_reserves_full_checks(self):
        shell = dedent(DISPATCH.split("id: window", 1)[1].split("run: |\n", 1)[1].split("      - name:", 1)[0])
        # Freeze the clock without changing the workflow's interval calculation.
        shell = shell.replace("now=$(date +%s)", "now=$TEST_NOW")
        with TemporaryDirectory() as folder:
            output = Path(folder) / "outputs"
            def simulate(now, timer="true", source="all", event="schedule"):
                output.write_text("")
                result = subprocess.run(["bash", "-eu", "-c", shell], env={
                    "TEST_NOW": str(now), "SCHEDULED": timer, "GITHUB_EVENT_NAME": event,
                    "SOURCE": source, "GITHUB_RUN_ID": "123", "RUNNER_TEMP": folder,
                    "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(Path(folder) / "summary"),
                }, capture_output=True)
                return result.returncode, output.read_text().strip()

            for hour in range(0, 24, 3):
                start = (24 + hour) * 3600 + 13 * 60
                expected = (0, f"start={start}")
                self.assertEqual(simulate(start), expected)
                self.assertEqual(simulate(start + 150 * 60), expected)
                self.assertEqual(simulate(start + 10800 - 1, event="workflow_dispatch"), expected)
                self.assertEqual(simulate(start + 10800), (0, f"start={start + 10800}"))
            self.assertEqual(simulate(start, "false", "retail-rent", "workflow_dispatch"), (0, ""))
            self.assertEqual(simulate(start, "true", "retail-rent", "workflow_dispatch"), (1, ""))

    def test_unmatched_selection_fails_before_checking_sources(self):
        self.assertEqual(self.invalid, ["invalid-source-selection"])
        self.assertNotIn(self.invalid[0], self.options)
        fallback = re.search(r"\|\|\s*'(\[[^']+\])'\s*\)$", self.expression)
        self.assertIsNotNone(fallback, "The matrix needs an explicit invalid selection fallback")
        self.assertEqual(json.loads(fallback[1]), self.invalid)
        failure = REUSABLE.split("    steps:\n", 1)[1].split("\n\n", 1)[0]
        self.assertIn("if: inputs.source == 'invalid-source-selection'", failure)
        self.assertIn("::error title=Invalid source selection::", failure)
        self.assertIn("exit 1", failure)


if __name__ == "__main__":
    unittest.main()
