"""Check the actual dispatch decisions, including the transition from older cache keys."""

import ast
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import statistics_schedule as schedule
from collection_failure_signals import REGULAR_SOURCES
from source_registry import ANNUAL_PROPERTY, SALE_OFFERS, SOURCES, SCHEDULED_SOURCE_IDS
from source_update_pr import COMMON_REVIEW_INPUTS, SOURCE_MODULES, SOURCE_PATHS, TITLES
from verify_public_data import ROUTES

WORKFLOWS = ROOT / ".github" / "workflows"
DISPATCH = (WORKFLOWS / "check-data-updates.yml").read_text()
REUSABLE = (WORKFLOWS / "update-source.yml").read_text()
WEEKLY = (WORKFLOWS / "check-census-small-areas.yml").read_text()
REF = "refs/heads/main"
NOW = datetime(2026, 12, 12, 9, 13, tzinfo=timezone.utc)
RENT = "retail-rent"
LAND = "land-prices"


def marker(source, age=1, state=None, *, ref=REF, stage="initial"):
    creation = NOW - timedelta(hours=age)
    state = int(creation.timestamp()) if state is None else state
    suffix = f"-{state}" if state else ""
    return {"key": f"source-check-v1-{source}-12-1-{stage}{suffix}", "ref": ref,
            "created_at": creation.isoformat()}


def shell_step(name):
    return dedent(REUSABLE.split(f"name: {name}\n", 1)[1]
                  .split("run: |\n", 1)[1].split("\n      - ", 1)[0])


class WorkflowSourceRouting(unittest.TestCase):
    def test_dispatch_registry_and_review_allowlists_agree(self):
        options = json.loads(re.search(r"(?m)^\s*options: (\[[^\n]+\])$", DISPATCH)[1])
        self.assertEqual(options, ["all", *SCHEDULED_SOURCE_IDS, "development-projects"])
        self.assertEqual(set(SOURCES), set(SOURCE_PATHS))
        self.assertEqual(set(SOURCES), set(TITLES))
        self.assertEqual(set(SCHEDULED_SOURCE_IDS), REGULAR_SOURCES - {"invalid-source-selection"})
        self.assertIn("default: all", DISPATCH)
        weekly = re.search(r"(?m)^      source: ([a-z-]+)$", WEEKLY)[1]
        self.assertEqual(set(SOURCES) - set(SCHEDULED_SOURCE_IDS), {weekly})
        self.assertNotIn('case "$SOURCE"', REUSABLE)
        self.assertIn("source_pipeline.py check", REUSABLE)
        self.assertIn("source_pipeline.py prepare", REUSABLE)

    def test_generated_data_and_local_imports_are_covered_by_review(self):
        # Static local imports are a lower bound. Subprocess adapters and input files
        # still need explicit review when extending a collector.
        scripts = ROOT / "scripts"
        imports = {}
        for source, entry in SOURCES.items():
            self.assertTrue(all(any(path.startswith(prefix) for prefix in ROUTES)
                                for path in SOURCE_PATHS[source]), source)
            pending = [entry.check_script, entry.prepare_script]
            if source in ANNUAL_PROPERTY:
                pending.append(ANNUAL_PROPERTY[source] + ".py")
            if source in SALE_OFFERS:
                pending.extend((SALE_OFFERS[source] + ".py", "publish_sale_offers.py"))
                self.assertIn(f"/data/raw/{source}/manifest.json", REUSABLE)
            seen = set()
            allowed = set(COMMON_REVIEW_INPUTS) | {f"scripts/{name}.py" for name in SOURCE_MODULES[source]}
            while pending:
                name = pending.pop()
                if name in seen:
                    continue
                seen.add(name)
                self.assertIn(f"scripts/{name}", allowed, source)
                if name not in imports:
                    nodes = list(ast.walk(ast.parse((scripts / name).read_bytes())))
                    modules = {n.module for n in nodes if isinstance(n, ast.ImportFrom) and n.module}
                    modules.update(x.name for n in nodes if isinstance(n, ast.Import) for x in n.names)
                    imports[name] = [f"{m}.py" for m in modules if (scripts / f"{m}.py").is_file()]
                pending.extend(imports[name])

    def test_manual_selection_and_recovery(self):
        self.assertEqual(schedule.selected_sources("all", True), list(SCHEDULED_SOURCE_IDS))
        self.assertEqual(schedule.selected_sources("all", False), list(SCHEDULED_SOURCE_IDS))
        self.assertEqual(schedule.selected_sources("development-projects", False), [])
        for source in SCHEDULED_SOURCE_IDS:
            self.assertEqual(schedule.selected_sources(source, False), [source])
        for source, due in [("census-small-areas", False), ("", False), ("other", False),
                            (LAND, True), ("development-projects", True)]:
            with self.subTest(source=source), self.assertRaises(ValueError):
                schedule.selected_sources(source, due)

    def test_automatic_batches_and_manual_checks_keep_due_only_source_locks(self):
        self.assertEqual(re.findall(r'cron: "([^"]+)"', DISPATCH), ["11 2 * * *", "22 13 * * *"])
        self.assertNotIn("workflow_run:", DISPATCH)
        self.assertIn("needs.tick.outputs.sources != '[]'", DISPATCH)
        self.assertIn("fromJSON(needs.tick.outputs.sources)", DISPATCH)
        self.assertIn("fail-fast: false", DISPATCH)
        self.assertIn("due_only: ${{ inputs.scheduled }}", DISPATCH)
        self.assertIn("group: data-update-${{ inputs.source }}", REUSABLE)
        self.assertIn("restore-keys: source-check-v1-${{ inputs.source }}-", REUSABLE)
        self.assertIn("-initial-${{ steps.timing.outputs.state }}", REUSABLE)
        self.assertIn("steps.recheck.outputs.checked_at || needs.check.outputs.checked_at", REUSABLE)
        self.assertIn("-complete-${{ steps.complete.outputs.checked_at }}", REUSABLE)
        projects = DISPATCH.split("  development-projects:\n", 1)[1]
        self.assertIn("candidates: ${{ needs.tick.outputs.collectors }}", projects)
        self.assertIn("inputs.reservation == '' && !inputs.recover", projects)
        self.assertIn("inputs.source == 'development-projects' && !inputs.scheduled", projects)
        self.assertIn("uses: ./.github/workflows/collect-development-discovery.yml", projects)
        self.assertIn("due_only: true", projects)
        self.assertNotIn("  schedule:", (WORKFLOWS / "collect-development-discovery.yml").read_text())

    def test_child_saves_retry_until_preparation_completes_and_rechecks_under_lock(self):
        interval = shell_step("Recheck the interval after acquiring the source lock").replace(
            "--locked-check", f"--now {NOW.isoformat()} --locked-check")
        timing = shell_step("Set the next check interval")
        with TemporaryDirectory() as tmp:
            state = Path(tmp) / "source-check-time"
            output = Path(tmp) / "out"
            env = {"RUNNER_TEMP": tmp, "GITHUB_OUTPUT": str(output), "SOURCE": RENT, "DUE_ONLY": "true",
                   "GITHUB_STEP_SUMMARY": str(Path(tmp) / "summary")}
            def run(script, **values):
                output.write_text("")
                subprocess.run(["bash", "-eu", "-c", script], cwd=ROOT, env={**env, **values}, check=True)
                return output.read_text().strip()
            self.assertEqual(run(interval), "due=true")
            for complete, age, due in [("false", 0, True), ("true", -1, True), ("true", 0, False),
                                       ("true", 13 * 3600 - 1, False), ("true", 13 * 3600, True)]:
                checked = str(int(NOW.timestamp()) - age)
                self.assertEqual(run(timing, COMPLETE=complete, CHECKED_AT=checked),
                                 "state=" + (checked if complete == "true" else "retry"))
                self.assertEqual(state.read_text().strip(), checked if complete == "true" else "retry")
                self.assertEqual(run(interval), f"due={str(due).lower()}")
                self.assertEqual(run(interval, DUE_ONLY="false"), "due=true")

            for source in (*ANNUAL_PROPERTY, *SALE_OFFERS):
                for age in (13 * 3600, 157 * 3600 - 1, 157 * 3600):
                    with self.subTest(source=source, age=age):
                        checked = int(NOW.timestamp()) - age
                        state.write_text(f"{checked}\n")
                        due = age >= 157 * 3600
                        self.assertEqual(run(interval, SOURCE=source), f"due={str(due).lower()}")
                        self.assertEqual(run(interval, SOURCE=source, DUE_ONLY="false"), "due=true")
                        pages = [{"actions_caches": [marker(source, 1, checked)]}]
                        self.assertEqual(schedule.due_sources([source], pages, REF, NOW), [source] if due else [])
                state.write_text("retry")
                self.assertEqual(run(interval, SOURCE=source), "due=true")


class StatisticsScheduleTest(unittest.TestCase):
    def due(self, *markers):
        pages = [{"actions_caches": [entry]} for entry in markers]
        return schedule.due_sources([RENT, LAND], pages, REF, NOW)

    def test_http_403_in_each_nta_fetch_stage_records_a_refusal_without_a_hold(self):
        self.assertEqual(REUSABLE.count("- *record-denial"), 2)
        self.assertEqual(REUSABLE.count("- *save-denial"), 2)
        self.assertIn("steps.interval.outputs.due == 'true' && env.NTA_DENIED != 'true'", REUSABLE)
        with TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "env"
            output = Path(tmp) / "out"
            env = {"RUNNER_TEMP": tmp, "GITHUB_ENV": str(env_file), "GITHUB_OUTPUT": str(output),
                   "GITHUB_STEP_SUMMARY": str(Path(tmp) / "summary"), "REVISION": "abc"}
            for name in ("Compare the official source with the accepted and proposed revisions",
                         "Prepare the source update", "Confirm the source revision before rerunning an older review"):
                for source, code in (("nta-road-maps", 77), ("nta-road-maps", 75), (LAND, 77)):
                    with self.subTest(name=name, source=source, code=code):
                        env_file.write_text("")
                        output.write_text("")
                        script = f"python3() {{ return {code}; }}\n" + shell_step(name)
                        proc = subprocess.run(["bash", "-eu", "-c", script], env={**env, "SOURCE": source})
                        self.assertEqual(proc.returncode, code)
                        self.assertEqual(env_file.read_text(), "NTA_DENIED=true\n" if (
                            source == "nta-road-maps" and code == 77) else "")
                        self.assertEqual(output.read_text(), "")
                        self.assertFalse((Path(tmp) / "source-needs-review").exists())
            subprocess.run(["bash", "-eu", "-c", shell_step("Defer the next check after NTA refused access")],
                           env=env, check=True)
            state = (Path(tmp) / "source-check-time").read_text()
            self.assertRegex(state, r"^denied-[1-9][0-9]{9}\n$")
            self.assertEqual(output.read_text(), f"state={state}")

    def test_sale_review_rerun_reads_the_same_pending_history_without_passing_credentials(self):
        stub = r"""
python3() {
  if [[ "$2" == scripts/source_update_pr.py && "$3" == proposed-offers ]]; then
    [[ "$GH_TOKEN" == "test" && "$5" == "$SOURCE" && "$6" == --observation-dir && "$7" == "$RUNNER_TEMP" ]]
    touch "$7/test-offer"
  elif [[ "$2" == scripts/source_pipeline.py && "$3" == check ]]; then
    [[ -z "${GH_TOKEN:-}" && "$5" == "$SOURCE" && "$6" == --observation-dir && -f "$7/test-offer" ]] || return 75
    echo '{"revision":"including-pending","changed":true}'
  else
    return 1
  fi
}
"""
        script = stub + shell_step("Confirm the source revision before rerunning an older review")
        for source in SALE_OFFERS:
            with self.subTest(source=source), TemporaryDirectory() as tmp:
                env = {"REVISION": "including-pending", "SOURCE": source, "GH_TOKEN": "test", "RUNNER_TEMP": tmp}
                subprocess.run(["bash", "-eu", "-c", script], env=env, check=True)

    def test_successful_nta_review_recheck_starts_the_interval_at_recovery(self):
        script = """python3() { echo '{"revision":"abc","changed":true}'; }\n""" + shell_step(
            "Confirm the source revision before rerunning an older review")
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            env = {"GITHUB_OUTPUT": str(output), "REVISION": "abc", "RUNNER_TEMP": tmp}
            for source in (LAND, "nta-road-maps"):
                output.write_text("")
                subprocess.run(["bash", "-eu", "-c", script], env={**env, "SOURCE": source}, check=True)
                result = output.read_text()
                if source == LAND:
                    self.assertEqual(result, "")
                    continue
                self.assertRegex(result, r"^checked_at=[1-9][0-9]{9}\n$")
                seconds = result.strip().split("=")[1]
                output.write_text("")
                subprocess.run(["bash", "-eu", "-c", shell_step("Mark the completed update")],
                               env={**env, "CHECKED_AT": seconds}, check=True)
                self.assertEqual(output.read_text(), result)
                self.assertEqual((Path(tmp) / "source-check-time").read_text().strip(), seconds)

    def test_refused_nta_check_is_deferred_until_the_normal_interval_only_for_that_source(self):
        nta = "nta-road-maps"
        with TemporaryDirectory() as tmp:
            state = Path(tmp) / "source-check-time"
            for age in (1, 156, 157):
                denied = f"denied-{int((NOW - timedelta(hours=age)).timestamp())}"
                state.write_text(denied + "\n")
                entries = [marker(nta, age + 1, "retry"), marker(nta, age, denied), marker(RENT, age, denied)]
                due = schedule.due_sources([nta, RENT], [{"actions_caches": entries}], REF, NOW)
                self.assertEqual(due, [nta, RENT] if age == 157 else [RENT])
                self.assertEqual(schedule.locked_due(nta, state, NOW), age == 157)
                self.assertTrue(schedule.locked_due(RENT, state, NOW))
            for bad in ("denied-", "denied-0", "denied-bad", f"denied-{int(NOW.timestamp()) + 1}"):
                state.write_text(bad)
                self.assertTrue(schedule.locked_due(nta, state, NOW))
            entries = [marker(nta, 3, f"denied-{int(NOW.timestamp()) - 10800}"), marker(nta, 1, "retry")]
            self.assertEqual(schedule.due_sources([nta], [{"actions_caches": entries}], REF, NOW), [nta])

    def test_first_run_and_13_hour_boundary(self):
        self.assertEqual(self.due(), [RENT, LAND])
        self.assertEqual(self.due(marker(RENT, 12), marker(LAND, 13)), [LAND])
        self.assertEqual(self.due(marker(RENT), marker(LAND)), [])
        # A late PR upload uses the original check time, not the cache creation timestamp.
        self.assertEqual(self.due(marker(RENT, 1, int(NOW.timestamp()) - 13 * 3600, stage="complete")), [RENT, LAND])

    def test_latest_state_across_pages_and_explicit_retry(self):
        old = marker(RENT, 3)
        retry = marker(RENT, 2, "retry")
        complete = marker(RENT, 1, stage="complete")
        self.assertEqual(self.due(retry, old), [RENT, LAND])
        self.assertEqual(self.due(old, complete, retry), [LAND])
        self.assertEqual(self.due(retry, marker(RENT, 2)), [RENT, LAND])

    def test_only_trust_recognized_unambiguous_current_branch_states(self):
        for entry in [marker(RENT, 1, ""), marker(RENT, 1, "bad"), marker(RENT, -1),
                      marker(RENT, 1, int(NOW.timestamp()) + 10)]:
            self.assertEqual(self.due(marker(RENT, 2), entry), [RENT, LAND])
        self.assertEqual(self.due(marker(RENT, ref="refs/pull/1/merge")), [RENT, LAND])
        self.assertEqual(self.due(marker(RENT), marker(RENT, 0, "retry", ref="refs/heads/other")), [LAND])

    def test_api_failure_still_delegates_and_manual_selection_never_requires_api(self):
        with (
            patch.object(schedule, "read_cache_pages", side_effect=subprocess.TimeoutExpired("gh", 30)) as api,
            patch("builtins.print") as output,
            patch.object(sys, "argv", ["schedule", "--due-only", "--ref", REF]),
        ):
            schedule.main()
            api.assert_called_once_with(REF, prefix=schedule.PREFIX, timeout=30)
            self.assertEqual(json.loads(output.call_args.args[0]), list(SCHEDULED_SOURCE_IDS))
            self.assertIn("::warning::", output.call_args_list[0].args[0])
            sys.argv = ["schedule", "--source", LAND]
            schedule.main()
            self.assertEqual(json.loads(output.call_args.args[0]), [LAND])
            self.assertEqual(api.call_count, 1)


if __name__ == "__main__":
    unittest.main()
