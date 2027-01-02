from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import collection_schedule as schedule
import project_collection_schedule as projects


NOW = datetime(2026, 12, 12, 3, 13, tzinfo=timezone.utc)
REF = "refs/heads/main"


def history(checks):
    return [{"actions_caches": [
        {"ref": REF, "key": f"project-collection-success-v1-{key}-111-1", "created_at": last.isoformat()}
        for key, last in checks.items()
    ]}]


class BatchTests(unittest.TestCase):
    def test_open_refusals_outlive_evicted_caches_and_do_not_crowd_out_other_checks(self):
        snapshot = (NOW, {"nta-road-maps": NOW, "retail-rent": NOW + timedelta(hours=6)},
                    {"tokyo-eia": NOW, "osaka-city-eia": NOW + timedelta(days=4)}, {})
        with TemporaryDirectory() as root:
            out = Path(root) / "out"
            with (
                patch.dict(os.environ, GITHUB_REF=REF, GITHUB_OUTPUT=str(out), GITHUB_STEP_SUMMARY=str(out)),
                patch.object(schedule, "read_deadlines", return_value=snapshot),
                patch.object(schedule, "access_holds", return_value={"nta-road-maps", "tokyo-eia"}) as holds,
                patch.object(schedule.time, "time", return_value=NOW.timestamp()),
            ):
                self.assertEqual(schedule.next_timer(REF), 373)
                schedule.plan()
                self.assertEqual(out.read_text().splitlines()[-2:], ["sources=[]", "collectors=[]"])
                holds.side_effect = subprocess.CalledProcessError(1, ["gh"])
                # Check the simulated outage without creating a real Actions annotation.
                with patch("builtins.print") as warning:
                    self.assertEqual(schedule.next_timer(REF), 73)
                warning.assert_called_once()
                self.assertIn("::warning::Cannot read open access holds", warning.call_args.args[0])
                with self.assertRaises(subprocess.CalledProcessError):
                    schedule.plan()

    def test_timer_selection_at_every_second_of_the_first_fourteen_hours(self):
        timers = (73, 133, 193, 373, 613, 793)
        self.assertEqual(schedule.TIMERS, timers)
        for seconds in range(-1, 14 * 3600 + 1):
            chosen = schedule.timer_for(timedelta(seconds=seconds))
            self.assertEqual(chosen, next((m for m in timers if m * 60 >= seconds - 780), 793))
        self.assertEqual(schedule.timer_for(timedelta(hours=6, minutes=14)), 373)
        self.assertEqual(schedule.timer_for(timedelta(hours=6, minutes=26, seconds=1)), 613)

    def test_freeze_both_families_sleep_only_once_and_exclude_the_next_deadline(self):
        stats = {"old": NOW - timedelta(hours=1), "soon": NOW + timedelta(minutes=2)}
        projects_due = {"exact": NOW + timedelta(minutes=13), "later": NOW + timedelta(seconds=781)}
        with TemporaryDirectory() as root:
            out = Path(root) / "out"
            with (
                patch.dict(os.environ, GITHUB_REF=REF, GITHUB_OUTPUT=str(out), GITHUB_STEP_SUMMARY=str(out)),
                patch.object(schedule, "read_deadlines", return_value=(NOW, stats, projects_due, {})) as read,
                patch.object(schedule.time, "time", return_value=NOW.timestamp() + 3),
                patch.object(schedule.time, "sleep") as sleep,
            ):
                schedule.plan()
            read.assert_called_once_with(REF, blocked=schedule.PENDING_STATS | projects.PENDING_PROJECTS)
            sleep.assert_called_once_with(777)
            self.assertEqual(out.read_text().splitlines()[-2:], ['sources=["old", "soon"]', 'collectors=["exact"]'])
        self.assertEqual(schedule.batch(NOW, {}, {"later": NOW + timedelta(hours=2)}), ([], [], NOW))

    def test_retry_and_success_per_collector_and_family(self):
        checks = dict.fromkeys(projects.BOOTSTRAP_PHASES, NOW - timedelta(hours=2))
        checks["tokyo-eia"] = NOW - projects.CHECK_INTERVAL + timedelta(minutes=4)
        del checks["osaka-naniwasuji"]
        pages = history(checks)
        pages[0]["actions_caches"].append({"ref": REF, "key": "project-collection-retry-v1-osaka-naniwasuji-111-1",
                                            "created_at": NOW.isoformat()})
        successes, attempted = projects.cache_history(pages, REF, NOW)
        due = schedule.project_deadlines(NOW, successes, attempted)
        self.assertEqual(due["osaka-naniwasuji"], NOW)
        self.assertEqual(due["tokyo-eia"], NOW + timedelta(minutes=4))
        self.assertGreater(due["tokyo-planning-council"], NOW + timedelta(days=6))
        snapshot = NOW, {"rent": NOW + timedelta(hours=13)}, due, successes
        with patch.object(schedule, "read_deadlines", return_value=snapshot):
            self.assertEqual(schedule.next_timer(REF), 73)

    def test_bootstrap_waits_for_the_next_window_after_the_first_pair(self):
        first = schedule.project_deadlines(NOW, {}, set())
        self.assertEqual(len(first), 2)
        later = NOW + timedelta(minutes=8)
        successes, attempted = projects.cache_history(history(first), REF, later)
        following = schedule.project_deadlines(later, successes, attempted)
        upcoming = [k for k, v in following.items() if v == NOW + projects.TICK]
        self.assertEqual(len(upcoming), 2)
        self.assertFalse(first.keys() & set(upcoming))
        self.assertEqual(set(upcoming), set(projects.due_sources(sorted(projects.BOOTSTRAP_PHASES),
                                                                  first, NOW + projects.TICK)))

    def test_batch_crossing_bootstrap_boundary_freezes_candidates_for_wake(self):
        before, wake = NOW - timedelta(minutes=1), NOW + timedelta(minutes=1)
        checked = wake - timedelta(hours=157)
        stats = [{"actions_caches": [{
            "ref": REF, "key": f"source-check-v1-retail-rent-111-1-initial-{int(checked.timestamp())}",
            "created_at": checked.isoformat(),
        }]}]
        roster = sorted(projects.BOOTSTRAP_PHASES)
        previous = projects.due_sources(roster, {}, before)
        upcoming = projects.due_sources(roster, {}, wake)
        self.assertFalse(set(previous) & set(upcoming))
        retries = [{"actions_caches": [
            {"ref": REF, "key": f"project-collection-retry-v1-{key}-111-1", "created_at": before.isoformat()}
            for key in previous
        ]}]
        successes, attempted = projects.cache_history(retries, REF, before)
        held = schedule.project_deadlines(before, successes, attempted)
        self.assertEqual({held[key] for key in upcoming}, {NOW})
        cases = (([], upcoming), (retries, sorted(previous + upcoming)), (OSError(), [k for k in projects.BOOTSTRAP_PHASES if k not in projects.PENDING_PROJECTS]))
        with TemporaryDirectory() as root:
            out = Path(root) / "out"
            for notices, expected in cases:
                with (
                    self.subTest(notices=notices),
                    patch.dict(os.environ, GITHUB_REF=REF, GITHUB_OUTPUT=str(out), GITHUB_STEP_SUMMARY=str(out)),
                    patch.object(projects, "read_cache_pages", side_effect=[stats, notices]) as read,
                    patch.object(schedule, "datetime") as clock,
                    patch.object(schedule.time, "time", return_value=before.timestamp()),
                    patch.object(schedule.time, "sleep") as sleep,
                    patch("sys.stdout"),
                ):
                    clock.now.return_value = before
                    out.write_text("")
                    schedule.plan()
                    self.assertEqual(read.call_args_list, [call(REF, prefix=schedule.statistics.PREFIX), call(REF)])
                    sleep.assert_called_once_with(120)
                    self.assertEqual(out.read_text().splitlines()[-1], "collectors=" + json.dumps(expected))

    def test_cache_error_in_one_family_does_not_break_the_other(self):
        for phase in range(projects.BOOTSTRAP_TICKS):
            with (
                self.subTest(phase=phase),
                patch.object(projects, "read_cache_pages", side_effect=[OSError(), []]),
                patch.object(schedule, "datetime") as clock,
                patch("builtins.print"),
            ):
                clock.now.return_value = projects.EPOCH + phase * projects.TICK
                now, stats, notices, successes = schedule.read_deadlines(REF)
                self.assertEqual(set(stats.values()), {now})
                expected = projects.due_sources(sorted(projects.BOOTSTRAP_PHASES), {}, now,
                                                blocked=projects.PENDING_PROJECTS)
                self.assertEqual(set(notices), set(expected))
                self.assertTrue(notices.keys().isdisjoint(projects.PENDING_PROJECTS))
                self.assertIn(len(notices), (1, 2))
                self.assertEqual(successes, {})
        with (
            patch.object(projects, "read_cache_pages", side_effect=[[], {"unexpected": "layout"}]),
            patch.object(schedule, "datetime") as clock,
            patch("builtins.print"),
        ):
            # All sources in this snapshot, including time-limited offers, are active at NOW.
            clock.now.return_value = NOW
            _, stats, notices, successes = schedule.read_deadlines(REF)
        self.assertEqual(set(stats), set(schedule.statistics.SCHEDULED_SOURCE_IDS))
        self.assertEqual(set(notices), set(projects.BOOTSTRAP_PHASES))
        self.assertIsNone(successes)

    def test_evicted_access_hold_cannot_delay_bootstrap_or_displace_it_at_wake(self):
        held, waiting = "osaka-city-retail-inspections", "tokyo-yurakucho-progress"
        instant = datetime(2026, 12, 26, 12, 13, tzinfo=timezone.utc)
        pages = history({k: instant - timedelta(days=1) for k in projects.BOOTSTRAP_PHASES
                         if k not in (held, waiting)})
        with TemporaryDirectory() as root:
            out = Path(root) / "out"
            with (
                patch.dict(os.environ, GITHUB_REF=REF, GITHUB_OUTPUT=str(out), GITHUB_STEP_SUMMARY=str(out)+".md"),
                patch.object(schedule, "datetime") as clock,
                patch.object(schedule.time, "time") as wall,
                patch.object(schedule.time, "sleep") as sleep,
                patch.object(schedule, "access_holds", return_value={held}) as holds,
                patch.object(projects, "read_cache_pages", return_value=pages),
                patch.object(schedule.statistics, "deadlines", return_value={}) as stats,
            ):
                clock.now.return_value = instant
                wall.return_value = instant.timestamp()
                self.assertEqual(schedule.next_timer(REF), 73)
                holds.assert_called_once_with()
                for cross in (False, True):
                    holds.reset_mock()
                    out.write_text("")
                    if cross:
                        # Cross into the held target's phase during the short statistics wait.
                        before = instant - projects.TICK - timedelta(minutes=1)
                        clock.now.return_value = before
                        wall.return_value = before.timestamp()
                        stats.return_value = {"retail-rent": before + timedelta(minutes=2)}
                    schedule.plan()
                    holds.assert_called_once_with()
                    self.assertEqual(out.read_text().splitlines()[-1], "collectors=" + json.dumps([waiting]))
                sleep.assert_called_once_with(120)

    def test_project_holds_apply_before_bootstrap_without_expanding_frozen_candidates(self):
        held, waiting = "osaka-city-retail-inspections", "tokyo-yurakucho-progress"
        instant = datetime(2026, 12, 26, 12, 13, tzinfo=timezone.utc)
        pages = history({k: instant - timedelta(days=1) for k in projects.BOOTSTRAP_PHASES
                         if k not in (held, waiting)})
        args = ["projects", "--mode", "due", "--family", "all", "--ref", REF, "--now", instant.isoformat()]
        with TemporaryDirectory() as root, patch.object(projects, "read_cache_pages", return_value=pages):
            for extra, blocked, expected in (
                ([], {held}, [waiting]),
                (["--candidates", json.dumps([waiting])], {held}, [waiting]),
                (["--source", waiting, "--state-file", root + "/clock"], {held}, [waiting]),
                (["--candidates", json.dumps([held])], {held}, []),
                (["--candidates", json.dumps([waiting])], {waiting}, []),
            ):
                with (
                    self.subTest(extra=extra, blocked=blocked),
                    patch.object(sys, "argv", args + extra),
                    patch.object(projects, "access_holds", return_value=blocked) as read,
                    patch("builtins.print") as output,
                ):
                    projects.main()
                    self.assertEqual(json.loads(output.call_args.args[0]), expected)
                    read.assert_called_once_with()
            with (
                patch.object(sys, "argv", args + ["--candidates", json.dumps([waiting])]),
                patch.object(projects, "access_holds", side_effect=OSError()),
                patch.object(sys, "stderr"),
                patch("builtins.print") as output,
            ):
                with self.assertRaises(SystemExit):
                    projects.main()
                output.assert_not_called()

    def test_project_planner_intersects_frozen_ids_with_current_eligibility(self):
        checks = dict.fromkeys(projects.BOOTSTRAP_PHASES, NOW - timedelta(days=8))
        checks["tokyo-eia"] = NOW
        with TemporaryDirectory() as root:
            path = Path(root) / "history.json"
            path.write_text(json.dumps(history(checks)))
            cmd = [sys.executable, "-B", str(SCRIPTS / "project_collection_schedule.py"), "--mode", "due",
                   "--family", "all", "--cache-pages", str(path), "--ref", REF, "--now", NOW.isoformat(),
                   "--candidates"]
            result = subprocess.check_output([*cmd, '["tokyo-eia", "tokyo-planning-council"]'])
            self.assertEqual(json.loads(result), ["tokyo-planning-council"])
            for bad in ['["unknown"]', '"tokyo-eia"', '{}']:
                self.assertNotEqual(subprocess.run([*cmd, bad], capture_output=True).returncode, 0)
