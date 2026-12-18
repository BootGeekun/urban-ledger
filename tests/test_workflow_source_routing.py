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
from collection_retry import Retry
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
STATS_FETCH_STEPS = {
    "check": "Compare the official source with the accepted and proposed revisions",
    "prepare": "Prepare the source update",
    "review": "Confirm the source revision before rerunning an older review",
}
TIMEOUT_STUB = """
timeout() {
  [[ "$1" == --kill-after=15s && "$2" == "$COLLECTION_TIMEOUT" ]] || return 90
  shift 2
  "$@"
}
"""


def marker(source, age=1, state=None, *, ref=REF, stage="initial"):
    creation = NOW - timedelta(hours=age)
    state = int(creation.timestamp()) if state is None else state
    suffix = f"-{state}" if state else ""
    return {"key": f"source-check-v1-{source}-12-1-{stage}{suffix}", "ref": ref,
            "created_at": creation.isoformat()}


def shell_step(name, workflow=REUSABLE):
    return dedent(workflow.split(f"name: {name}\n", 1)[1]
                  .split("run: |\n", 1)[1].split("\n      - ", 1)[0])


class WorkflowSourceRouting(unittest.TestCase):
    def test_pr_lookup_failure_does_not_fail_the_completed_source_check(self):
        stub = r"""
python3() {
  if [[ "$2" == scripts/source_pipeline.py ]]; then
    echo '{"changed":true,"revision":"new"}' > "$RUNNER_TEMP/plan.json"
  elif [[ "$2" == scripts/source_update_pr.py && "$3" == check ]]; then
    return 42
  else
    return 90
  fi
}
"""
        with TemporaryDirectory() as tmp:
            env = {"SOURCE": "nta-road-maps", "RUNNER_TEMP": tmp, "COLLECTION_TIMEOUT": "7m",
                   "GITHUB_ENV": str(Path(tmp) / "env"), "GITHUB_OUTPUT": str(Path(tmp) / "out")}
            def execute(name):
                command = TIMEOUT_STUB + stub + shell_step(name)
                return subprocess.run(["bash", "-eu", "-c", command], cwd=ROOT, env=env).returncode
            self.assertEqual(execute(STATS_FETCH_STEPS["check"]), 0)
            self.assertIn("COLLECTION_FETCH_SUCCEEDED=true", Path(env["GITHUB_ENV"]).read_text())
            self.assertEqual(execute("Check for an existing source update PR"), 42)

    def test_review_takes_the_last_effective_stage_state_when_stages_rerun(self):
        prepare, review = REUSABLE.split("\n  prepare:\n", 1)[1].split("\n  review:\n", 1)
        self.assertIn("previous: ${{ steps.retry.outputs.previous }}", prepare)
        self.assertIn("PREVIOUS: ${{ needs.prepare.outputs.previous || needs.check.outputs.previous }}", review)
        self.assertIn("PREVIOUS_ATTEMPT: ${{ needs.prepare.outputs.attempt || needs.check.outputs.attempt }}", review)
        self.assertIn("github.run_attempt != env.PREVIOUS_ATTEMPT", prepare)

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

    def test_monthly_and_station_timers_remain_independent_in_either_order(self):
        monthly, annual = "reins-kinki", "reins-kinki-stations"
        for age_m, age_y, due in [(1, 2, set()), (2, 1, set()), (12, 156, set()),
                                  (13, 156, {monthly}), (12, 157, {annual}), (13, 157, {monthly, annual})]:
            for sources in ([monthly, annual], [annual, monthly]):
                entries = [marker("reins-kinki-monthly", age_m), marker(annual, age_y)]
                for rows in [entries, entries[::-1]]:
                    actual = schedule.due_sources(sources, [{"actions_caches": rows}], REF, NOW)
                    self.assertEqual(set(actual), due)
        # Restoring or planning just the monthly source must ignore a later annual retry.
        page = {"actions_caches": [marker("reins-kinki-monthly", 6), marker(annual, 1, "retry")]}
        self.assertEqual(schedule.due_sources([monthly], [page], REF, NOW), [])
        self.assertEqual(schedule.due_sources([monthly, annual], [page], REF, NOW), [annual])

    def test_automatic_batches_and_manual_checks_keep_due_only_source_locks(self):
        self.assertEqual(re.findall(r'cron: "([^"]+)"', DISPATCH), ["11 2 * * *", "22 13 * * *"])
        self.assertNotIn("workflow_run:", DISPATCH)
        self.assertIn("needs.tick.outputs.sources != '[]'", DISPATCH)
        self.assertIn("fromJSON(needs.tick.outputs.sources)", DISPATCH)
        self.assertIn("fail-fast: false", DISPATCH)
        self.assertIn("due_only: ${{ inputs.scheduled }}", DISPATCH)
        self.assertIn("CHECK_ACCESS_HOLDS: ${{ github.event_name == 'schedule' || inputs.due_only }}", REUSABLE)
        self.assertIn("GH_TOKEN: ${{ (github.event_name == 'schedule' || inputs.due_only) && github.token || '' }}", REUSABLE)
        self.assertIn("group: data-update-${{ inputs.source }}", REUSABLE)
        self.assertIn("TIMING_SOURCE: ${{ inputs.source == 'reins-kinki' && 'reins-kinki-monthly' || inputs.source }}", REUSABLE)
        self.assertEqual(REUSABLE.count("restore-keys: source-check-v1-${{ env.TIMING_SOURCE }}-"), 2)
        self.assertEqual(REUSABLE.count("key: source-check-v1-${{ env.TIMING_SOURCE }}-"), 5)
        prefixes = [schedule.timing_source(source) + "-" for source in SOURCES]
        for prefix in prefixes:
            self.assertEqual([item for item in prefixes if item.startswith(prefix)], [prefix])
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
        timing = shell_step("Record the source check retry state")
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

    def test_osaka_offer_expires_at_midnight_in_japan_even_with_a_retry_marker(self):
        source = "osaka-sale-offers"
        other = "shinshiro-sale-offers"
        cutoff = datetime(2026, 12, 28, 15, tzinfo=timezone.utc)
        before = cutoff - timedelta(seconds=1)
        with TemporaryDirectory() as directory:
            state = Path(directory) / "source-check-time"
            self.assertTrue(schedule.locked_due(source, state, before))
            self.assertFalse(schedule.locked_due(source, state, cutoff))
            state.write_text("retry")
            self.assertFalse(schedule.locked_due(source, state, cutoff))
            self.assertTrue(schedule.locked_due(other, state, cutoff))
        self.assertEqual(schedule.due_sources([source, other], [], REF, before), [source, other])
        self.assertEqual(schedule.due_sources([source, other], [], REF, cutoff), [other])
        checked = marker(source, state=int((cutoff - timedelta(hours=157)).timestamp()))
        self.assertNotIn(source, schedule.deadlines([source], [{"actions_caches": [checked]}], REF, before))
        self.assertEqual(schedule.selected_sources(source, False), [source])

    def test_expired_sale_steps_keep_the_success_timestamp_empty(self):
        stub = r"""
python3() {
  if [[ "$2" == scripts/source_update_pr.py ]]; then
    if [[ "$3" == check ]]; then echo '{"pending":false,"held":false}'; fi
  elif [[ "$3" == prepare ]]; then
    echo '{"applicationEndedOn":"2026-12-28"}'
  elif [[ "$GITHUB_JOB" == check ]]; then
    echo "$TEST_PLAN" > "$RUNNER_TEMP/plan.json"
  else
    echo "$TEST_PLAN"
  fi
}
"""
        for stage, step in STATS_FETCH_STEPS.items():
            for changed in (False, True):
                with self.subTest(stage=stage, changed=changed), TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    plan = {"revision": "abc", "changed": changed, "applicationEndedOn": "2026-12-28"}
                    env = {"RUNNER_TEMP": tmp, "GITHUB_ENV": str(root / "env"),
                           "GITHUB_OUTPUT": str(root / "out"), "GITHUB_STEP_SUMMARY": str(root / "summary"),
                           "GITHUB_JOB": stage, "GITHUB_RUN_ATTEMPT": "2", "REVISION": "abc",
                           "SOURCE": "osaka-sale-offers", "COLLECTION_TIMEOUT": "7m",
                           "TEST_PLAN": json.dumps(plan)}
                    script = TIMEOUT_STUB + stub + shell_step(step)
                    if stage == "check":
                        script += "\n" + shell_step("Check for an existing source update PR")
                    subprocess.run(["bash", "-eu", "-c", script], cwd=ROOT, env=env, check=True)
                    output = (root / "out").read_text()
                    self.assertIn("application_ended=true", output)
                    self.assertNotIn("checked_at=", output)
                    self.assertNotIn("COLLECTION_FETCH_SUCCEEDED", (root / "env").read_text())
                    self.assertNotIn("COLLECTION_EXIT_CODE", (root / "env").read_text())
                    self.assertIn("official source not checked", (root / "summary").read_text())
                    if stage == "check":
                        self.assertIn(f"collect={str(changed).lower()}", output)
                        self.assertNotIn("no new source revision", (root / "summary").read_text())
                    if stage == "review":
                        self.assertEqual("skip_submission=true" in output, not changed)

    def test_withdrawn_lifull_does_not_confirm_recovery_or_resubmit_an_old_patch(self):
        stub = r"""
python3() {
  [[ "$2" == scripts/source_pipeline.py && "$3" == check ]] || return 90
  if [[ "$GITHUB_JOB" == check ]]; then
    echo "$TEST_PLAN" > "$RUNNER_TEMP/plan.json"
  else
    echo "$TEST_PLAN"
  fi
}
"""
        for stage in ("check", "review"):
            with self.subTest(stage=stage), TemporaryDirectory() as tmp:
                root = Path(tmp)
                env = {"RUNNER_TEMP": tmp, "GITHUB_ENV": str(root / "env"),
                       "GITHUB_OUTPUT": str(root / "out"), "GITHUB_STEP_SUMMARY": str(root / "summary"),
                       "GITHUB_JOB": stage, "GITHUB_RUN_ATTEMPT": "2", "REVISION": "abc",
                       "SOURCE": "lifull-condo-response", "COLLECTION_TIMEOUT": "7m",
                       "TEST_PLAN": json.dumps({"revision": "abc", "changed": False, "withdrawn": True})}
                script = TIMEOUT_STUB + stub + shell_step(STATS_FETCH_STEPS[stage])
                if stage == "check":
                    script += "\n" + shell_step("Check for an existing source update PR")
                subprocess.run(["bash", "-eu", "-c", script], cwd=ROOT, env=env, check=True)
                output = (root / "out").read_text()
                self.assertNotIn("COLLECTION_FETCH_SUCCEEDED", (root / "env").read_text())
                self.assertIn("official source not checked", (root / "summary").read_text())
                self.assertNotIn("no new source revision", (root / "summary").read_text())
                if stage == "check":
                    self.assertIn("collect=false", output)
                    self.assertIn("checked_at=", output)
                else:
                    self.assertIn("skip_submission=true", output)
                    self.assertNotIn("checked_at=", output)

    def test_shared_policy_in_all_three_statistics_fetch_stages(self):
        self.assertNotIn("NTA_DENIED", REUSABLE)
        self.assertEqual(REUSABLE.count("- *record-retry"), 1)
        self.assertEqual(REUSABLE.count("- *save-retry"), 1)
        self.assertIn('record_collection_retry.py "$GITHUB_JOB"', REUSABLE)
        for stage, name in STATS_FETCH_STEPS.items():
            for source, code in (("nta-road-maps", 77), (RENT, 75), (LAND, 65)):
                with self.subTest(stage=stage, source=source, code=code), TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    env_file, output = root / "env", root / "out"
                    env = {"RUNNER_TEMP": tmp, "GITHUB_ENV": str(env_file), "GITHUB_OUTPUT": str(output),
                           "GITHUB_STEP_SUMMARY": str(root / "summary"), "REVISION": "abc", "SOURCE": source,
                           "COLLECTION_TIMEOUT": "7m"}
                    if code == 65:  # a legacy adapter wrapping 403 in ManualReview
                        (root / "collection-retry.json").write_text(json.dumps(
                            {"kind": "denied", "not_before": 0, "http_status": 403}))
                    stub = f"python3() {{ test -n \"$COLLECTION_RETRY_HINT\" || exit 90; return {code}; }}\n"
                    script = TIMEOUT_STUB + stub + shell_step(name)
                    proc = subprocess.run(["bash", "-eu", "-c", script], cwd=ROOT, env=env)
                    self.assertEqual(proc.returncode, code)
                    signal = dict(row.split("=", 1) for row in env_file.read_text().splitlines())
                    self.assertEqual(signal["COLLECTION_EXIT_CODE"], str(code))
                    self.assertRegex(signal["COLLECTION_STARTED_AT"], r"^[1-9][0-9]+$")
                    self.assertFalse((root / "source-needs-review").exists())
                    subprocess.run([sys.executable, "-B", "scripts/record_collection_retry.py", stage],
                                   cwd=ROOT, env={**env, **signal}, check=True)
                    raw = (root / "source-check-time").read_text().strip()
                    retry = Retry.decode(raw, datetime.now(timezone.utc).timestamp())
                    self.assertEqual((retry.stage, retry.failures, retry.status), (stage, 1, 0 if code == 75 else 403))
                    self.assertEqual(output.read_text().strip(), "state=" + raw)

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
        script = TIMEOUT_STUB + stub + shell_step(STATS_FETCH_STEPS["review"])
        for source in SALE_OFFERS:
            with self.subTest(source=source), TemporaryDirectory() as tmp:
                env = {"REVISION": "including-pending", "SOURCE": source, "GH_TOKEN": "test",
                       "RUNNER_TEMP": tmp, "GITHUB_OUTPUT": str(Path(tmp) / "out"),
                       "GITHUB_ENV": str(Path(tmp) / "env"), "COLLECTION_TIMEOUT": "7m"}
                subprocess.run(["bash", "-eu", "-c", script], env=env, check=True)

    def test_successful_review_recheck_starts_the_interval_at_recovery(self):
        stub = """python3() { echo '{"revision":"abc","changed":true}'; }\n"""
        script = TIMEOUT_STUB + stub + shell_step(STATS_FETCH_STEPS["review"])
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / "out"
            env = {"GITHUB_OUTPUT": str(output), "REVISION": "abc", "RUNNER_TEMP": tmp,
                   "GITHUB_ENV": str(Path(tmp) / "env"), "COLLECTION_TIMEOUT": "7m"}
            for source in (LAND, "nta-road-maps"):
                output.write_text("")
                subprocess.run(["bash", "-eu", "-c", script], env={**env, "SOURCE": source}, check=True)
                result = output.read_text()
                self.assertRegex(result, r"^checked_at=[1-9][0-9]{9}\n$")
                seconds = result.strip().split("=")[1]
                output.write_text("")
                subprocess.run(["bash", "-eu", "-c", shell_step("Mark the completed update")],
                               env={**env, "CHECKED_AT": seconds}, check=True)
                self.assertEqual(output.read_text(), result)
                self.assertEqual((Path(tmp) / "source-check-time").read_text().strip(), seconds)

    def test_hung_collection_reaches_the_workflow_exit_code_recorder(self):
        project = (WORKFLOWS / "collect-project-source.yml").read_text()
        shell_steps = {stage: shell_step(name) for stage, name in STATS_FETCH_STEPS.items()}
        shell_steps["collect"] = shell_step("Collect changed notices and submit them for review", project)
        for stage, script in shell_steps.items():
            with self.subTest(stage=stage), TemporaryDirectory() as tmp:
                root = Path(tmp)
                shim = root / "python3"
                shim.write_text("#!/bin/sh\nexec sleep 30\n")
                shim.chmod(0o700)
                env_file = root / "env"
                env = {"RUNNER_TEMP": tmp, "PATH": f"{root}:/usr/bin:/bin",
                       "GITHUB_ENV": str(env_file), "GITHUB_OUTPUT": str(root / "out"),
                       "SOURCE": LAND, "REVISION": "abc", "COLLECTION_TIMEOUT": "0.05s"}
                result = subprocess.run(["bash", "-eu", "-c", script], cwd=ROOT, env=env, timeout=5)
                self.assertEqual(result.returncode, 124)
                self.assertIn("COLLECTION_EXIT_CODE=124", env_file.read_text().splitlines())

    def test_project_records_fetch_before_upload_and_only_verified_publication_completes_it(self):
        workflow = (WORKFLOWS / "collect-project-source.yml").read_text()
        collect, publish = workflow.split("\n  publish:\n", 1)
        self.assertIn("CHECK_ACCESS_HOLDS: ${{ inputs.mode == 'due' }}", collect)
        self.assertIn("issues: read", collect)
        self.assertIn("steps.marker.outputs.preserve != 'true'", collect)
        caller = (WORKFLOWS / "collect-development-discovery.yml").read_text()
        self.assertIn("issues: read", caller.split("\n  collect:\n")[1])
        self.assertNotIn("issues: read", publish)
        self.assertLess(collect.index("record_collection_retry.py collect"),
                        collect.index("Save the prepared project history"))
        self.assertIn("PENDING_PUBLICATION: ${{ steps.observation.outputs.publish == 'true' }}", collect)
        self.assertIn("steps.observation.outcome == 'success' && needs.collect.result == 'success'", publish)
        self.assertNotIn("retry_suffix", publish)

    def test_legacy_refusal_becomes_one_failed_attempt_only_for_nta(self):
        nta = "nta-road-maps"
        with TemporaryDirectory() as tmp:
            state = Path(tmp) / "source-check-time"
            for age in (1, 6, 7, 156, 157):
                denied = f"denied-{int((NOW - timedelta(hours=age)).timestamp())}"
                state.write_text(denied + "\n")
                entries = [marker(nta, age + 1, "retry"), marker(nta, age, denied), marker(RENT, age, denied)]
                due = schedule.due_sources([nta, RENT], [{"actions_caches": entries}], REF, NOW)
                self.assertEqual(due, [nta, RENT] if age >= 7 else [RENT])
                self.assertEqual(schedule.locked_due(nta, state, NOW), age >= 7)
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
