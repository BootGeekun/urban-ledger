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
        self.pending_deployments = {}
        self.timers = {f"scheduler-{m // 60}h13m": m for m in (73, 133, 193, 373, 613, 793)}
        self.enterContext(patch.dict(os.environ, GITHUB_RUN_ID="10", GITHUB_RUN_ATTEMPT="1",
                                     GITHUB_ACTOR="operator", GITHUB_REF="refs/heads/main", DEFAULT_BRANCH="main",
                                     SOURCE="all", RESERVATION="", RECOVER="true", SCHEDULED="false"))
        # The complete data test suite can take longer than the three minutes
        # separating the delayed start fixture from its expiry. Compare runs
        # against the same instant used by the in-memory GitHub history.
        self.enterContext(patch.object(scheduler, "datetime", wraps=datetime)).now.return_value = NOW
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
        if path.endswith("/pending_deployments"):
            return self.pending_deployments.get(int(path.split("/")[2]), [])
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

    def test_delayed_wait_uses_actual_start_before_allowing_recovery(self):
        self.runs = [run(2, "Scheduler 1/73m", "waiting", age=194)]
        self.pending_deployments[2] = [{
            "environment": {"name": "scheduler-1h13m"},
            "wait_timer": 73,
            "wait_timer_started_at": (NOW - timedelta(minutes=190)).isoformat(),
        }]
        scheduler.main("admit")
        self.assertEqual(self.posts, [])

        self.pending_deployments[2][0]["wait_timer_started_at"] = self.runs[0]["created_at"]
        scheduler.main("admit")
        self.assertEqual(self.posts, ["10/0m"])
        self.runs[-1]["status"] = "completed"
        self.enter_run(2, "1/73m")
        scheduler.main("advance")
        self.assertEqual(self.posts, ["10/0m"])
        os.environ.update(GITHUB_RUN_ID="18", RECOVER="true", RESERVATION="")
        scheduler.main("admit")
        self.assertEqual(self.posts, ["10/0m", "18/0m"])

    def test_successful_late_clock_can_advance_only_until_superseded(self):
        self.runs = [run(2, "Scheduler 1/73m", "in_progress", age=204)]
        self.enter_run(2, "1/73m")
        os.environ["NOT_BEFORE"] = str(int(NOW.timestamp()) - 10)
        scheduler.main("advance")
        scheduler.main("advance")
        self.assertEqual(self.posts, ["2/0m"])

    def test_overdue_wait_without_start_proof_blocks_recovery(self):
        timer = run(2, "Scheduler 1/73m", "waiting", age=194)
        self.runs = [timer]
        with self.assertRaisesRegex(ValueError, "verify the pending"):
            scheduler.main("admit")
        self.api.side_effect = [page(timer), subprocess.TimeoutExpired("gh", 30)]
        with self.assertRaises(subprocess.TimeoutExpired):
            scheduler.main("admit")
        self.assertEqual(self.posts, [])

    def test_late_collection_blocks_recovery_and_can_advance(self):
        self.runs = [run(2, "Scheduler 1/0m", "in_progress", age=1440)]
        scheduler.main("admit")
        self.assertEqual(self.posts, [])
        self.enter_run(2, "1/0m")
        scheduler.main("confirm")
        with patch.object(scheduler, "next_timer", return_value=73):
            scheduler.main("advance")
        self.assertEqual(self.posts, ["2/73m"])

    def test_confirm_rejects_a_superseded_or_closed_collection(self):
        collector = run(2, "Scheduler 1/0m")
        self.enter_run(2, "1/0m")
        self.runs = [collector, run(3, "Scheduler 2/73m")]
        with self.assertRaisesRegex(RuntimeError, "no longer owns"):
            scheduler.main("confirm")
        self.runs = [dict(collector, status="completed")]
        with self.assertRaisesRegex(RuntimeError, "no longer owns"):
            scheduler.main("confirm")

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

    def test_admission_waits_for_its_own_run_to_appear(self):
        self.enter_run(11, "10/0m")
        old = run(2, "Scheduler 1/73m", "completed")
        self.api.side_effect = [page(old), page(old, run(11, "Scheduler 10/0m"))]
        with patch.object(scheduler.time, "sleep") as sleep:
            scheduler.main("admit")
        sleep.assert_called_once_with(2)
        self.assertEqual(self.outputs, {"collect": "true"})

    def test_missing_self_after_bounded_reads_fails_admission(self):
        self.enter_run(11, "10/0m")
        with patch.object(scheduler.time, "sleep") as sleep:
            with self.assertRaisesRegex(RuntimeError, "missing from history"):
                scheduler.main("admit")
        self.assertEqual(self.api.call_count, 10)
        self.assertEqual(sleep.call_count, 9)
        self.assertEqual(self.outputs, {})

    def test_dispatch_waits_for_run_name_after_id_without_resending(self):
        # A POST can return an ID before the workflow's run-name is evaluated.
        for delay in (0, 193):
            with self.subTest(delay=delay), patch.object(scheduler.time, "sleep") as sleep:
                self.runs.clear()
                self.posts.clear()
                pending = run(11, "Check public data sources", "queued")
                ready = run(11, f"Scheduler 10/{delay}m", "queued")
                with patch.object(scheduler, "run_history", side_effect=[[], [pending], [ready]]):
                    scheduler.dispatch(delay)
                self.assertEqual(self.posts, [f"10/{delay}m"])
                self.assertEqual(sleep.call_count, 2)

    def test_receipt_can_precede_a_delayed_title_but_never_grants_ownership(self):
        for delay in (0, 193):
            with self.subTest(delay=delay), patch.object(scheduler.time, "sleep"):
                self.runs.clear()
                self.posts.clear()
                os.environ["GITHUB_RUN_ID"] = "10"
                key = f"10/{delay}m"
                pending = run(11, scheduler.WORKFLOW_NAME, "queued")
                with patch.object(scheduler, "run_history", return_value=[pending]):
                    scheduler.dispatch(delay)
                    self.assertIn("受付", scheduler.note.call_args.args[0])
                    self.enter_run(11, key)
                    for command in (("admit", "advance") if delay else ("admit", "confirm", "advance")):
                        with self.assertRaisesRegex(RuntimeError, "title"):
                            scheduler.main(command)
                    self.assertEqual(self.outputs, {})
                # Only after run-name appears can the child admit itself.
                scheduler.main("admit")
                self.assertIn("timer" if delay else "collect", self.outputs)
                self.assertEqual(self.posts, [key])

    def test_receipt_must_uniquely_match_the_new_queued_first_attempt(self):
        pending = run(11, scheduler.WORKFLOW_NAME, "queued")
        for rows in (
                [run(12, "", "queued")],
                [pending, run(12, "", "queued")],
                [pending, run(12, "Scheduler 99/73m", "queued")],
                [pending, run(9, "Scheduler 10/73m", "completed")],
                [dict(pending, run_attempt=2)],
                [dict(pending, status="waiting")],
                [dict(pending, status="in_progress")],
                [dict(pending, status="completed")],
                [dict(pending, actor={"login": "operator"})],
                [dict(pending, display_title="Scheduler 12/0m")],
                []):
            with self.subTest(rows=rows), patch.object(scheduler.time, "sleep"), \
                    patch.object(scheduler, "run_history", return_value=rows):
                self.runs.clear()
                self.posts.clear()
                with self.assertRaises(RuntimeError):
                    scheduler.dispatch(0)
                self.assertEqual(self.posts, ["10/0m"])

    def test_invalid_receipt_does_not_grant_even_provisional_success(self):
        for value in (None, True, 0, "11"):
            with self.subTest(value=value):
                self.api.reset_mock()
                self.api.side_effect = [{"workflow_run_id": value, "html_url": "https://example.org/11"}]
                with self.assertRaisesRegex(ValueError, "receipt"):
                    scheduler.dispatch(0)
                self.assertEqual(self.api.call_count, 1)
                self.assertEqual(self.outputs, {})

    def test_recovery_waits_for_an_unnamed_bot_run_before_declaring_chain_missing(self):
        pending = run(11, "Check public data sources", "queued")
        with patch.object(scheduler, "run_history", side_effect=[[pending], [run(11, "Scheduler 10/0m")]]), \
                patch.object(scheduler.time, "sleep") as sleep:
            scheduler.main("admit")
        sleep.assert_called_once_with(2)
        self.assertEqual(self.posts, [])

    def test_unresolved_bot_title_blocks_recovery_after_bounded_reads(self):
        self.runs = [run(11, "Check public data sources", "queued")]
        with patch.object(scheduler.time, "sleep") as sleep, self.assertRaisesRegex(RuntimeError, "title"):
            scheduler.main("admit")
        self.assertEqual(sleep.call_count, 9)
        self.assertEqual(self.posts, [])

    def test_finished_and_manual_workflow_titles_do_not_block_recovery(self):
        self.runs = [run(1, "Check public data sources", "completed"),
                     run(2, "Check public data sources", "queued", actor="operator")]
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
        self.assertEqual(workflow.splitlines()[0], f"name: {scheduler.WORKFLOW_NAME}")
        control, tail = workflow.split("  clock:\n")
        before_advance, advance = tail.split("  advance:\n")
        self.assertIn("concurrency: &reservation-lock", control)
        self.assertIn("concurrency: *reservation-lock", advance)
        self.assertNotIn("concurrency:", before_advance)
        self.assertNotIn("actions: write", before_advance)
        self.assertIn("environment: ${{ needs.control.outputs.timer }}", before_advance)
        self.assertIn("needs: [control, clock, tick, check, development-projects]", advance)
        self.assertIn("!cancelled()", advance)
        # #77 explicitly forwards the Environment key through the two
        # collection calls. No scheduling or incident job may read it.
        for name in ("control", "clock", "tick", "advance", "audit"):
            job = workflow.split(f"\n  {name}:\n", 1)[1].split("\n\n", 1)[0]
            self.assertNotIn("secrets.", job)
            self.assertNotIn("data-publisher", job)
            self.assertIn("github.run_attempt == '1'", job)
        self.assertEqual(workflow.count("secrets.DATA_PUBLISHER_PRIVATE_KEY"), 2)
        self.assertIn("scripts/collection_reservation.py confirm", before_advance)
        self.assertLess(before_advance.index("scripts/collection_schedule.py"),
                        before_advance.index("scripts/collection_reservation.py confirm"))
        self.assertEqual(workflow.count("issues: write"), 1)
        self.assertIn("group: collection-incident-writer", advance.split("  audit:\n")[1])
