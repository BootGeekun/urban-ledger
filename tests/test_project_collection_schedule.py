from collections import Counter
from datetime import timedelta
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import project_collection_schedule as schedule


SHORT = "nagoya-planning-notices"
SLOW = "tokyo-yurakucho-progress"
REF = "refs/heads/main"


def slot(source, cycle):
    tick = schedule.SOURCE_PHASES[source] + schedule.period_ticks(source) * cycle
    return schedule.EPOCH + schedule.TICK * tick


def marker(source, time, ref=REF, run=123):
    return {"key": f"{schedule.SUCCESS_KEY_PREFIX}{source}-{run}-1",
            "ref": ref, "created_at": time.isoformat()}


class ScheduleTest(unittest.TestCase):
    def test_source_family_coverage_and_balanced_bootstrap(self):
        import collect_development_discovery as discovery
        import collect_project_history as history

        self.assertEqual(set(schedule.DISCOVERY_SOURCES), set(discovery.SOURCES))
        self.assertEqual(schedule.HISTORY_SOURCES, set(history.SOURCES))
        self.assertEqual(len(schedule.SHORT_SOURCES), 3)
        self.assertEqual(Counter(phase % 7 for phase in schedule.SOURCE_PHASES.values()),
                         {phase: 2 for phase in range(7)})
        publishers = set()
        hosts = set()
        specs = discovery.SOURCES | history.SOURCES
        for source, phase in schedule.SOURCE_PHASES.items():
            with self.subTest(source=source):
                self.assertIn(phase, range(schedule.period_ticks(source)))
                publisher_slot = (specs[source]["publisher"], phase % 7)
                host_slot = (urlsplit(specs[source]["url"]).netloc, phase % 7)
                self.assertNotIn(publisher_slot, publishers)
                self.assertNotIn(host_slot, hosts)
                publishers.add(publisher_slot)
                hosts.add(host_slot)

    def test_zero_jobs_after_success(self):
        now = schedule.timestamp("2026-12-11T00:13:00Z")
        sources = schedule.selected_sources("all", None)
        self.assertEqual(schedule.due_sources(sources, dict.fromkeys(sources, now), now), [])

    def test_late_start_still_selects_the_same_nominal_or_bootstrap_tick(self):
        nominal = slot(SLOW, 1000)
        for pause in (timedelta(), timedelta(hours=2, minutes=59)):
            with self.subTest(pause=pause):
                now = nominal + pause
                self.assertEqual(schedule.due_sources([SLOW], {}, now), [SLOW])
                self.assertEqual(schedule.cycle_number(SLOW, now), 1000)

    def test_manual_success_up_to_three_hours_before_slot_is_credited(self):
        nominal = slot(SHORT, 1000)
        manual = nominal - schedule.TICK
        self.assertEqual(schedule.due_sources([SHORT], {SHORT: manual}, nominal), [])
        self.assertEqual(schedule.due_sources([SHORT], {SHORT: manual - timedelta(seconds=1)}, nominal),
                         [SHORT])

    def test_stale_success_retries_next_tick_and_stops_after_success(self):
        nominal = slot(SLOW, 1000)
        prior_success = slot(SLOW, 999)
        self.assertEqual(schedule.due_sources([SLOW], {SLOW: prior_success}, nominal - schedule.TICK), [])
        self.assertEqual(schedule.due_sources([SLOW], {SLOW: prior_success}, nominal + schedule.TICK), [SLOW])
        self.assertEqual(schedule.due_sources([SLOW], {SLOW: nominal + schedule.TICK},
                                              nominal + 2 * schedule.TICK), [])

    def test_missing_markers_retry_in_the_next_bootstrap_window(self):
        nominal = slot(SLOW, 1000)
        self.assertEqual(schedule.due_sources([SLOW], {}, nominal), [SLOW])
        self.assertEqual(schedule.due_sources([SLOW], {}, nominal + schedule.TICK), [])
        self.assertEqual(schedule.due_sources([SLOW], {}, nominal + 7 * schedule.TICK), [SLOW])

    def test_cycle_numbers_are_continuous_across_dates(self):
        start = schedule.timestamp("2026-12-31T18:13:00Z")
        for source in (SHORT, SLOW):
            with self.subTest(source=source):
                next_cycle = start + schedule.period_ticks(source) * schedule.TICK
                self.assertEqual(schedule.cycle_number(source, next_cycle) -
                                 schedule.cycle_number(source, start), 1)

    def test_cache_list_filters_ref_version_source_and_future_markers(self):
        now = slot(SLOW, 1000)
        old = marker(SLOW, slot(SLOW, 999))
        recent = marker(SLOW, now - timedelta(hours=2), run=124)
        pages = [
            {"actions_caches": [
                recent, marker(SLOW, now, "refs/heads/fix"), marker(SLOW, now + schedule.TICK),
                {**recent, "key": recent["key"].replace("-v1-", "-v0-"), "created_at": now.isoformat()},
            ]},
            {"actions_caches": [old, marker("unknown-source", now)]},
        ]
        successes = schedule.latest_successes(pages, REF, now)
        self.assertEqual(successes, {SLOW: schedule.timestamp(recent["created_at"])})

    def test_force_cli_bypasses_time_cache_and_gh(self):
        result = subprocess.check_output([
            sys.executable, "-B", str(SCRIPTS / "project_collection_schedule.py"),
            "--mode", "force", "--family", "history", "--source", SLOW,
            "--now", "not a time", "--cache-pages", "missing.json",
        ])
        self.assertEqual(json.loads(result), [SLOW])

    def test_unknown_source_in_family_exits_nonzero(self):
        result = subprocess.run([
            sys.executable, "-B", str(SCRIPTS / "project_collection_schedule.py"),
            "--mode", "force", "--family", "discovery", "--source", SLOW,
        ], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertIn(b"Unknown discovery source", result.stderr)

    def test_due_cli_reads_slurped_file_and_emits_empty_array(self):
        now = slot(SLOW, 1000)
        with TemporaryDirectory() as directory:
            file = Path(directory) / "pages.json"
            file.write_text(json.dumps([{"actions_caches": [marker(SLOW, now)]}]))
            result = subprocess.check_output([
                sys.executable, "-B", str(SCRIPTS / "project_collection_schedule.py"),
                "--mode", "due", "--family", "history", "--source", SLOW,
                "--ref", REF, "--now", now.isoformat(), "--cache-pages", str(file),
            ])
        self.assertEqual(json.loads(result), [])

    def test_cache_api_uses_default_ref_prefix_and_pagination(self):
        argv = ["schedule", "--mode", "due", "--family", "history", "--source", SLOW,
                "--now", slot(SLOW, 1000).isoformat()]
        with (
            patch.dict(schedule.os.environ, {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_REF": REF}),
            patch.object(sys, "argv", argv),
            patch.object(schedule.subprocess, "check_output",
                         return_value=b'{"actions_caches": []}\n{"actions_caches": []}\n') as gh,
            patch("builtins.print") as output,
        ):
            schedule.main()
        gh.assert_called_once_with([
            "gh", "api", "--method", "GET", "--paginate", "/repos/owner/repo/actions/caches",
            "--jq", "{actions_caches: .actions_caches} | @json",
            "-f", f"ref={REF}", "-f", f"key={schedule.SUCCESS_KEY_PREFIX}{SLOW}-", "-F", "per_page=100",
        ])
        output.assert_called_once_with(json.dumps([SLOW]))

    def test_cache_api_failure_aborts_plan_without_json(self):
        argv = ["schedule", "--mode", "due", "--family", "all", "--ref", REF]
        with (
            patch.dict(schedule.os.environ, {"GITHUB_REPOSITORY": "owner/repo"}),
            patch.object(sys, "argv", argv),
            patch.object(schedule.subprocess, "check_output",
                         side_effect=subprocess.CalledProcessError(1, "gh")),
            patch("builtins.print") as output,
            patch.object(sys, "stderr"),
        ):
            with self.assertRaises(SystemExit):
                schedule.main()
        output.assert_not_called()


if __name__ == "__main__":
    unittest.main()
