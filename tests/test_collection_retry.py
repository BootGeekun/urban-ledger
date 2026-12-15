"""Cross-check live timing formats from the collector through planning and notification."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import collection_schedule as scheduler
from collection_retry import failure, Retry, HOLD
import project_collection_schedule as projects
import record_collection_retry as record
import statistics_schedule as stats


START = 1797175921
NOW = datetime.fromtimestamp(START, timezone.utc)
REF = "refs/heads/main"
LAND = "land-prices"
NTA = "nta-road-maps"
PROJECT = "osaka-city-eia"
SIBLING = "osaka-city-planning-inspections"


def cache(key, when=NOW, ref=REF):
    return {"ref": ref, "key": key, "created_at": when.isoformat()}


def statistic(source, state, when=NOW):
    return cache(f"source-check-v1-{source}-109-1-initial-{state}", when)


def project(source, suffix="", when=NOW):
    return cache(f"project-collection-{'retry' if suffix else 'success'}-v1-{source}-111-1{suffix}", when)


def pages(*entries):
    return [{"actions_caches": list(entries)}]


class RetryTests(unittest.TestCase):
    def test_recovered_prepare_does_not_block_a_review_failure_on_the_same_attempt(self):
        hold = failure("prepare", 403, START)
        for _ in range(3):
            hold = failure("prepare", 403, hold.due, previous=hold)
        self.assertEqual(hold.deadline, HOLD)
        with TemporaryDirectory() as folder:
            output = Path(folder) / "output"
            state = Path(folder) / "source-check-time"
            env = {"SOURCE": NTA, "RUNNER_TEMP": folder, "GITHUB_OUTPUT": str(output),
                   "GITHUB_STEP_SUMMARY": str(Path(folder) / "summary")}
            with patch.dict(os.environ, dict(env, PREVIOUS=hold.encode(), COLLECTION_FETCH_SUCCEEDED="true"),
                            clear=True), patch.object(record, "time", return_value=hold.last + 1):
                record.main("prepare")
            handed = dict(row.split("=", 1) for row in output.read_text().splitlines())
            # A new runner only receives job outputs, not the preparing job's files.
            state.unlink()
            with patch.dict(os.environ, dict(env, PREVIOUS=handed.get("previous") or hold.encode(),
                                             COLLECTION_EXIT_CODE="77"), clear=True), \
                 patch.object(record, "time", return_value=hold.last + 2):
                record.main("review")
            self.assertTrue(state.exists(), "review must count its own first 403")
            self.assertEqual(Retry.decode(state.read_text().strip(), hold.last + 2),
                             failure("review", 403, hold.last + 2))

    def test_access_hold_survives_unsuccessful_manual_check_and_unrelated_success(self):
        for stage in ("check", "prepare", "review", "collect"):
            hold = failure(stage, 403, START)
            for _ in range(3):
                hold = failure(stage, 403, hold.due, previous=hold)
            with self.subTest(stage=stage), TemporaryDirectory() as folder:
                root = Path(folder)
                output = root / "output"
                path = root / ("project-collection-check" if stage == "collect" else "source-check-time")
                env = {"RUNNER_TEMP": folder, "GITHUB_OUTPUT": str(output),
                       "SOURCE": PROJECT if stage == "collect" else LAND}
                path.write_text(hold.encode())
                with patch.dict(os.environ, dict(env, COLLECTION_EXIT_CODE="65"), clear=True), \
                     patch.object(record, "time", return_value=hold.last + 60):
                    record.main(stage)
                self.assertEqual(path.read_text(), hold.encode())
                if stage == "collect":
                    self.assertIn("preserve=true", output.read_text())
                if stage in ("prepare", "review"):
                    with patch.dict(os.environ, dict(env, FORWARD_STATE="true", COLLECTION_FETCH_SUCCEEDED="true"), clear=True), \
                         patch.object(record, "time", return_value=hold.last + 90):
                        record.main("check")
                    self.assertIn(f"held_stage={stage}", output.read_text().splitlines())
                    with patch.dict(os.environ, dict(env, COMPLETE="true", CHECKED_AT=str(hold.last + 90),
                                                     COLLECTION_FETCH_SUCCEEDED="true"), clear=True), \
                         patch.object(record, "time", return_value=hold.last + 90):
                        record.main("check")
                    self.assertEqual(path.read_text(), hold.encode())
                with patch.dict(os.environ, dict(env, COLLECTION_FETCH_SUCCEEDED="true", COMPLETE="true",
                                                 CHECKED_AT=str(hold.last + 120)), clear=True), \
                     patch.object(record, "time", return_value=hold.last + 120):
                    record.main(stage)
                self.assertNotEqual(path.read_text().strip(), hold.encode())

    def test_project_rechecks_issue_under_lock_after_batch_was_frozen(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            inputs = root / "pages"
            inputs.write_text(json.dumps(pages(project(PROJECT, when=NOW - timedelta(days=10)))))
            cmd = ["project_collection_schedule.py", "--family", "all", "--source", PROJECT,
                   "--cache-pages", str(inputs), "--ref", REF, "--now", NOW.isoformat(),
                   "--state-file", str(root / "state"), "--mode"]
            for mode, expected in (("due", []), ("force", [PROJECT])):
                with patch.object(projects, "access_holds", return_value={PROJECT}), \
                     patch.object(sys, "argv", [*cmd, mode]), patch("builtins.print") as output:
                    projects.main()
                    self.assertEqual(json.loads(output.call_args.args[0]), expected)

    def test_fourth_effective_failure_across_public_sources(self):
        for status, waits in [(0, (73, 373, 793, 1453)), (503, (73, 373, 793, 1453)),
                              (403, (373, 793, 1453, None))]:
            now = START
            prev = None
            for n, delay in enumerate(waits, 1):
                with self.subTest(n=n, status=status):
                    state = failure("check", status, now, previous=prev, last_success=START - 9999)
                    self.assertEqual(state.failures, n)
                    self.assertEqual(state.first, START)
                    self.assertEqual(state.last_success, START - 9999)
                    self.assertEqual(state.reportable, n == 4)
                    self.assertEqual(state, Retry.decode(state.encode(), now))
                    self.assertEqual(state.due, now + delay * 60 if delay else 0)
                    self.assertEqual(bool(state.deadline == HOLD), delay is None)
                    early = failure("check", status, now + 21 * 60, previous=state)
                    self.assertEqual((early.due, early.failures), (state.due, n))
                    self.assertFalse(early.reportable)
                    prev = Retry.decode(early.encode(), now + 21 * 60)
                    now = state.due or now + 8 * 86400
            later = failure("check", status, now, previous=prev)
            self.assertEqual(later.reportable, status != 403)
            self.assertEqual(later.failures, 4)

    def test_retry_after_and_different_stages(self):
        first = failure("check", 429, START, not_before=START + 2*86400)
        self.assertEqual(first.due, START + 2*86400)
        early = failure("check", 429, START + 600, previous=first, not_before=START + 3*86400)
        self.assertEqual((early.failures, early.due), (1, START + 3*86400))
        second = failure("check", 503, early.due, previous=early)
        self.assertEqual(second.failures, 2)
        self.assertEqual(failure("prepare", 403, second.due, previous=second).failures, 1)

    def test_reject_malformed_future_and_untrusted_values(self):
        good = failure("check", 403, START).encode()
        for bad in ("", "retry", "123", good + "-anything", good.replace("check", "bogus"),
                    good.replace("-403-1-", "-403-0-"), good.replace("-403-1-", "-403-4-"),
                    good.replace("-403-1-", "-403-8-"), "r2-check-403-1-1-1-0-0"):
            self.assertIsNone(Retry.decode(bad, START), bad)
        self.assertIsNone(Retry.decode(good, START - 1))
        self.assertIsNone(Retry.decode(good.replace("-403-", "-401-"), START))
        with self.assertRaises(ValueError):
            failure("prepare", 401, START)
        self.assertIsNone(Retry.decode(f"denied-{START}", START, source=LAND))

    def test_locked_check_and_parent_share_retry_timestamp_and_legacy_migration(self):
        legacy = f"denied-{START}"
        retry = Retry.decode(legacy, START, source=NTA)
        for source, value in [(NTA, legacy), (LAND, retry.encode())]:
            with self.subTest(source=source), TemporaryDirectory() as folder:
                marker = Path(folder) / "last"
                marker.write_text(value)
                checks = pages(statistic(source, value))
                for at, expected in [(NOW, False), (retry.deadline - timedelta(seconds=1), False),
                                     (retry.deadline, True)]:
                    self.assertEqual(stats.locked_due(source, marker, at), expected)
                    self.assertEqual(bool(stats.due_sources([source], checks, REF, at)), expected)
                good = statistic(source, retry.due, retry.deadline)
                self.assertEqual(stats.due_sources([source], pages(good, statistic(source, value)),
                                                    REF, retry.deadline), [])

    def test_an_intervening_check_failure_preserves_three_failed_preparations(self):
        prep = failure("prepare", 503, START)
        for _ in range(2):
            prep = failure("prepare", 503, prep.due, previous=prep)
        checked = failure("check", 429, prep.due, previous=prep)
        self.assertEqual(checked.failures, 1)
        self.assertEqual(Retry.decode(checked.encode(), checked.last), checked)
        self.assertIsNone(Retry.decode(prep.encode() + "_" + prep.encode(), checked.last))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "source-check-time"
            path.write_text(checked.encode())
            out = Path(folder) / "output"
            env = {"SOURCE": LAND, "RUNNER_TEMP": folder, "GITHUB_OUTPUT": str(out),
                   "FORWARD_STATE": "true", "COLLECTION_FETCH_SUCCEEDED": "true"}
            with patch.dict(os.environ, env, clear=True), patch.object(record, "time", return_value=checked.due):
                record.main("check")
            values = dict(row.split("=", 1) for row in out.read_text().splitlines())
            self.assertEqual(values, {"previous": prep.encode(), "state": prep.encode()})
            final = failure("prepare", 503, checked.due, previous=Retry.decode(values["previous"], checked.due))
            self.assertEqual(final.failures, 4)
            self.assertTrue(final.reportable)
            self.assertIsNone(final.without("prepare"))

    def test_projects_share_cooldown_not_counters_across_collectors(self):
        retry = failure("collect", 403, START)
        older = project(PROJECT, when=NOW - timedelta(days=2))
        failed = project(PROJECT, "-" + retry.encode())
        peer = project(SIBLING, when=NOW - timedelta(days=7))
        states, attempted = projects.cache_history(pages(failed, older, peer), REF, NOW)
        due = projects.deadlines([PROJECT, SIBLING], states, NOW, attempted)
        self.assertEqual(due[PROJECT], retry.deadline)
        self.assertEqual(projects.due_sources([PROJECT, SIBLING], states, NOW, attempted), [SIBLING])
        self.assertIn(PROJECT, projects.due_sources([PROJECT], states, retry.deadline))
        new = project(PROJECT, when=retry.deadline)
        states, _ = projects.cache_history(pages(new, failed, older), REF, retry.deadline)
        self.assertEqual(projects.deadlines([PROJECT], states, retry.deadline)[PROJECT],
                         retry.deadline + timedelta(hours=157))

    def test_census_only_joins_common_timer_with_pending_failure(self):
        census = "census-small-areas"
        retry = failure("check", 429, START)
        with TemporaryDirectory() as directory:
            mark = Path(directory) / "state"
            for value, due in [("retry", False), (str(START), False), (retry.encode(), True)]:
                mark.write_text(value)
                self.assertEqual(stats.locked_due(census, mark, retry.deadline, retry_only=True), due)
                with patch.object(projects, "read_cache_pages",
                                  side_effect=[pages(statistic(census, value)), []]), \
                     patch.object(scheduler, "datetime") as clock:
                    clock.now.return_value = retry.deadline
                    _, deadlines, _, _ = scheduler.read_deadlines(REF)
                self.assertEqual(census in deadlines, due)
            self.assertNotIn(census, stats.selected_sources("all", True))

    def test_force_project_cli_restores_temporal_state_but_does_not_skip(self):
        retry = failure("collect", 403, START)
        with TemporaryDirectory() as folder:
            marker, data = Path(folder) / "state", Path(folder) / "pages"
            data.write_text(json.dumps(pages(project(PROJECT, "-" + retry.encode()))))
            cmd = [sys.executable, "-B", str(SCRIPTS / "project_collection_schedule.py"),
                   "--family", "all", "--source", PROJECT, "--cache-pages", data,
                   "--ref", REF, "--state-file", marker, "--now", NOW.isoformat(), "--mode"]
            self.assertEqual(json.loads(subprocess.check_output([*cmd, "due"])), [])
            self.assertEqual(json.loads(subprocess.check_output([*cmd, "force"])), [PROJECT])
            self.assertEqual(marker.read_text(), retry.encode())

    def test_statistics_handoff_to_prepare_preserves_count_and_success(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            output, summary = root / "output", root / "summary"
            path = root / "source-check-time"
            env = {"RUNNER_TEMP": folder, "GITHUB_OUTPUT": str(output), "SOURCE": LAND,
                   "GITHUB_STEP_SUMMARY": str(summary)}
            first = failure("prepare", 403, START, last_success=START - 3600)
            path.write_text(first.encode())
            with patch.dict(os.environ, dict(env, FORWARD_STATE="true", COLLECTION_FETCH_SUCCEEDED="true"), clear=True):
                record.main("check")
            handoff = dict(s.split("=", 1) for s in output.read_text().splitlines())
            self.assertEqual(handoff, {"previous": first.encode()})
            self.assertEqual(path.read_text(), first.encode())
            path.unlink()
            hint = root / "collection-retry.json"
            hint.write_text(json.dumps({"kind": "denied", "http_status": 403, "not_before": START + 86400}))
            with patch.dict(os.environ, dict(env, COLLECTION_EXIT_CODE="65", PREVIOUS=handoff["previous"]), clear=True), \
                 patch.object(record, "time", return_value=first.due):
                record.main("prepare")
            retry = Retry.decode(path.read_text().strip(), first.due)
            self.assertEqual((retry.failures, retry.due, retry.last_success), (2, START+86400, START-3600))
            with patch.dict(os.environ, dict(env, COMPLETE="true", CHECKED_AT=str(retry.due)), clear=True):
                record.main("check")
            self.assertEqual(path.read_text().strip(), str(retry.due))

    def test_only_a_definitive_stage_outcome_clears_a_preserved_retry(self):
        for stage in ("prepare", "review"):
            with self.subTest(stage=stage), TemporaryDirectory() as folder:
                root = Path(folder)
                output = root / "output"
                path = root / "source-check-time"
                env = {"RUNNER_TEMP": folder, "GITHUB_OUTPUT": str(output), "SOURCE": LAND,
                       "GITHUB_STEP_SUMMARY": str(root / "summary")}
                retry = failure(stage, 429, START)
                path.write_text(retry.encode())
                with patch.dict(os.environ, env, clear=True), patch.object(record, "time", return_value=retry.due):
                    record.main(stage)
                self.assertEqual(path.read_text(), retry.encode())
                for outcome in ({"COLLECTION_FETCH_SUCCEEDED": "true"}, {"COLLECTION_EXIT_CODE": "65"}):
                    path.write_text(retry.encode())
                    with patch.dict(os.environ, dict(env, **outcome), clear=True), \
                         patch.object(record, "time", return_value=retry.due):
                        record.main(stage)
                    self.assertEqual(path.read_text(), "retry\n")

    def test_manual_request_that_starts_during_cooldown_does_not_increment(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "source-check-time"
            retry = failure("prepare", 429, START)
            path.write_text(retry.encode())
            env = {"RUNNER_TEMP": folder, "GITHUB_OUTPUT": str(root / "output"), "SOURCE": LAND,
                   "GITHUB_STEP_SUMMARY": str(root / "summary"), "COLLECTION_EXIT_CODE": "75",
                   "COLLECTION_STARTED_AT": str(retry.due - 1)}
            with patch.dict(os.environ, env, clear=True), patch.object(record, "time", return_value=retry.due + 1):
                record.main("prepare")
            saved = Retry.decode(path.read_text().strip(), retry.due + 1)
            self.assertEqual((saved.failures, saved.last, saved.early), (1, START, True))

    def test_older_review_failure_cannot_replace_the_latest_check_hold(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            output = root / "output"
            path = root / "source-check-time"
            held = failure("check", 403, START)
            for _ in range(3):
                held = failure("check", 403, held.due, previous=held)
            path.write_text(held.encode())
            env = {"RUNNER_TEMP": folder, "GITHUB_OUTPUT": str(output), "SOURCE": LAND,
                   "GITHUB_STEP_SUMMARY": str(root / "summary"), "COLLECTION_EXIT_CODE": "75"}
            with patch.dict(os.environ, env, clear=True), patch.object(record, "time", return_value=held.last + 60):
                record.main("review")
            self.assertEqual(path.read_text(), held.encode())
            self.assertFalse(output.exists())

    def test_project_pending_publication_and_permanent_failures_clear_retry_state(self):
        failed = failure("collect", 403, START - 60)
        old = project(PROJECT, "-" + failed.encode(), NOW - timedelta(seconds=60))
        for result, expected in (({"PENDING_PUBLICATION": "true"}, "-reset"),
                                 ({"COLLECTION_EXIT_CODE": "1"}, "-reset"),
                                 ({}, "")):
            with self.subTest(result=result), TemporaryDirectory() as folder:
                root = Path(folder)
                output = root / "output"
                env = {"RUNNER_TEMP": folder, "GITHUB_OUTPUT": str(output), "SOURCE": PROJECT}
                (root / "project-collection-check").write_text(failed.encode())
                with patch.dict(os.environ, dict(env, **result), clear=True), patch.object(record, "time", return_value=START):
                    record.main("collect")
                self.assertEqual(output.read_text(), f"suffix={expected}\n")
                states, _ = projects.cache_history(pages(old, project(PROJECT, expected)), REF, NOW)
                self.assertEqual(states[PROJECT], None if expected else NOW)

    def test_project_recovery_success_can_supersede_the_pending_reset(self):
        pending = dict(project(PROJECT, "-reset"), id=10)
        published = dict(project(PROJECT), id=11)
        for entries in [(pending, published), (published, pending)]:
            states, _ = projects.cache_history(pages(*entries), REF, NOW)
            self.assertEqual(states[PROJECT], NOW)

    def test_no_retry_injection_from_bad_hints_or_credential_errors(self):
        with TemporaryDirectory() as folder:
            hint = Path(folder) / "collection-retry.json"
            self.assertIsNone(record.fetch_failure(hint, "65"))
            self.assertIsNone(record.fetch_failure(hint, "1"))
            self.assertEqual(record.fetch_failure(hint, "124"), (0, 0))
            for status, after in [(401, 0), (200, 0), (429, "hello\\nstate=0"), (429, -1), (429, True)]:
                hint.write_text(json.dumps({"kind": "transient", "not_before": after, "http_status": status}))
                with self.assertRaises(ValueError):
                    record.fetch_failure(hint, "1")


if __name__ == "__main__":
    unittest.main()
