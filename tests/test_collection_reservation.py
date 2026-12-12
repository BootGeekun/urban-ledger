"""Exercise actual orchestration with an in-memory GitHub Actions run history."""

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import collection_reservation as scheduler


NOW = datetime.now(timezone.utc)
BOT = "github-actions[bot]"


def run(number, title, status="in_progress", *, age=0, actor=BOT):
    return {"id": number, "run_number": number, "run_attempt": 1, "display_title": title,
            "status": status, "actor": {"login": actor},
            "created_at": (NOW - timedelta(minutes=age)).isoformat()}


def page(*rows):
    return {"total_count": len(rows), "workflow_runs": list(rows)}


class ReservationTests(unittest.TestCase):
    def setUp(self):
        self.runs = []
        self.posts = []
        self.outputs = {}
        self.timers = {f"scheduler-{m // 60}h13m": m for m in (73, 133, 193, 373, 613, 793)}
        self.enterContext(patch.dict(os.environ, GITHUB_RUN_ID="10", GITHUB_RUN_ATTEMPT="1",
                                     GITHUB_ACTOR="operator", GITHUB_REF="refs/heads/main", DEFAULT_BRANCH="main",
                                     SOURCE="all", RESERVATION="", RECOVER="true", SCHEDULED="false"))
        self.enterContext(patch.object(scheduler, "note"))
        self.enterContext(patch.object(scheduler, "output", side_effect=self.outputs.__setitem__))
        self.api = self.enterContext(patch.object(scheduler, "api", side_effect=self.github))

    def github(self, path, payload=None):
        if path.startswith("environments/"):
            name = path.split("/")[1]
            return {"name": name, "protection_rules": [{"type": "wait_timer", "wait_timer": self.timers[name]}]}
        if path.startswith(scheduler.RUNS + "/runs?"):
            self.assertIn("event=workflow_dispatch", path)
            self.assertIn("branch=main", path)
            return page(*reversed(self.runs))
        self.assertEqual(path, scheduler.RUNS + "/dispatches")
        self.assertEqual(payload["ref"], "main")
        self.assertIs(payload["inputs"]["scheduled"], True)
        self.assertEqual(payload["inputs"]["source"], "all")
        key = payload["inputs"]["reservation"]
        self.posts.append(key)
        number = 11 + len(self.runs)
        self.runs.append(run(number, "Scheduler " + key, "queued"))
        return {"workflow_run_id": number, "html_url": f"https://example.org/{number}"}

    def enter_run(self, number, key):
        os.environ.update(GITHUB_RUN_ID=str(number), GITHUB_ACTOR=BOT,
                          RESERVATION=key, RECOVER="false", SCHEDULED="true")
        self.outputs.clear()

    def test_recover_collect_wait_then_start_fresh_batch_with_a_unique_id(self):
        scheduler.main("admit")
        self.assertEqual(self.posts, ["10/0m"])
        scheduler.main("admit")  # Another recovery sees this queued run.
        self.enter_run(11, "10/0m")
        scheduler.main("admit")
        self.assertEqual(self.outputs, {"collect": "true"})
        with patch.object(scheduler, "next_timer", return_value=373):
            scheduler.main("advance")
            scheduler.main("advance")  # A repeated handoff must not dispatch twice.
        self.assertEqual(self.posts, ["10/0m", "11/373m"])
        self.enter_run(12, "11/373m")
        scheduler.main("admit")
        self.assertEqual(self.outputs["timer"], "scheduler-6h13m")
        os.environ["NOT_BEFORE"] = str(self.outputs["not_before"])
        with self.assertRaisesRegex(RuntimeError, "too early"):
            scheduler.main("advance")
        with patch.object(scheduler.time, "time", return_value=self.outputs["not_before"]):
            scheduler.main("advance")
        self.assertEqual(self.posts, ["10/0m", "11/373m", "12/0m"])

    def test_pending_waiting_and_collecting_all_block_recovery(self):
        for state in ("requested", "pending", "waiting", "queued", "in_progress"):
            with self.subTest(state=state):
                self.runs = [run(2, "Scheduler 1/793m", state, age=793)]
                scheduler.main("admit")
        self.assertEqual(self.posts, [])

    def test_completed_or_stalled_run_recovers_and_late_wakeup_does_nothing(self):
        self.runs = [run(2, "Scheduler 1/73m", "waiting", age=194)]
        scheduler.main("admit")
        self.assertEqual(self.posts, ["10/0m"])
        self.runs[-1]["status"] = "completed"
        self.enter_run(2, "1/73m")
        scheduler.main("advance")
        self.assertEqual(self.posts, ["10/0m"])
        os.environ.update(GITHUB_RUN_ID="18", RECOVER="true", RESERVATION="")
        scheduler.main("admit")
        self.assertEqual(self.posts, ["10/0m", "18/0m"])

    def test_first_reservation_wins_and_unrelated_runs_do_not_block_it(self):
        self.runs = [run(2, "Scheduler 1/73m"), run(3, "Scheduler 1/73m"),
                     run(4, "Manual check (all)"), run(5, "Scheduler 4/193m", actor="operator")]
        self.enter_run(3, "1/73m")
        scheduler.main("admit")
        self.assertEqual(self.outputs, {})
        self.enter_run(2, "1/73m")
        scheduler.main("admit")
        self.assertEqual(self.outputs["timer"], "scheduler-1h13m")

    def test_missing_or_misconfigured_timer_stops_before_dispatch(self):
        self.timers["scheduler-10h13m"] = 0
        with self.assertRaises(ValueError):
            scheduler.main("admit")
        del self.timers["scheduler-10h13m"]
        with self.assertRaises(KeyError):
            scheduler.main("admit")
        self.assertEqual(self.posts, [])

    def test_incomplete_history_or_unreachable_api_is_not_an_empty_queue(self):
        self.api.side_effect = [{"total_count": 1, "workflow_runs": []}, subprocess.TimeoutExpired("gh", 30)]
        with self.assertRaises(ValueError):
            scheduler.main("admit")
        with self.assertRaises(subprocess.TimeoutExpired):
            scheduler.main("admit")
        self.assertEqual(self.posts, [])

    def test_second_page_can_contain_the_active_timer(self):
        recent = [run(i, "Manual check (all)", actor="operator") for i in range(3, 103)]
        timer = run(2, "Scheduler 1/793m", "waiting")
        self.api.side_effect = [{"total_count": 101, "workflow_runs": recent},
                                {"total_count": 101, "workflow_runs": [timer]}]
        self.assertEqual(scheduler.owner(), timer)

    def test_lost_response_does_not_resend_and_recovery_finds_the_child(self):
        def lost_response(path, payload=None):
            result = self.github(path, payload)
            if payload:
                raise subprocess.TimeoutExpired("gh", 30)
            return result
        self.api.side_effect = lost_response
        with self.assertRaises(subprocess.TimeoutExpired):
            scheduler.main("admit")
        scheduler.main("admit")
        self.assertEqual(self.posts, ["10/0m"])

    def test_user_input_other_branches_and_reruns_cannot_join_the_chain(self):
        for changes in (dict(GITHUB_REF="refs/heads/other"), dict(GITHUB_RUN_ATTEMPT="2"),
                        dict(RESERVATION="1/73m", RECOVER="false", SCHEDULED="true"), dict(SOURCE="land-prices")):
            with patch.dict(os.environ, changes), self.assertRaises(ValueError):
                scheduler.main("admit")
        self.assertEqual(self.posts, [])

    def test_reservation_mutex_never_spans_wait_or_parent_sleep(self):
        workflow = (ROOT / ".github/workflows/check-data-updates.yml").read_text()
        control, tail = workflow.split("  clock:\n")
        before_advance, advance = tail.split("  advance:\n")
        self.assertIn("concurrency: &reservation-lock", control)
        self.assertIn("concurrency: *reservation-lock", advance)
        self.assertNotIn("concurrency:", before_advance)
        self.assertNotIn("actions: write", before_advance)
        self.assertIn("environment: ${{ needs.control.outputs.timer }}", before_advance)
        self.assertIn("needs: [control, clock, tick, check, development-projects]", advance)
        self.assertIn("!cancelled()", advance)
        self.assertNotIn("secrets.", workflow)
