"""Run locally with python3 -B -m unittest discover -s .github/wait-probe."""
from datetime import datetime, timezone
import os
import unittest
from unittest.mock import patch

import probe


def run(slot, status="completed", conclusion="success", number=None):
    number = number or slot
    return dict(id=number, run_number=number, display_title=f"Wait probe {slot}", slot=slot,
                run_attempt=1, status=status, conclusion=conclusion, html_url=f"https://example.org/{number}")


class ProbeTests(unittest.TestCase):
    def setUp(self):
        for name in ("note", "output", "api"):
            mock = patch.object(probe, name).start()
            self.addCleanup(patch.stopall)
            setattr(self, name, mock)

    def test_full_sequence(self):
        rows = []
        requests = []

        def fake(path, method="GET", payload=None):
            if path.startswith("environments/"):
                name = path.split("/")[1]
                m = int(name.split("-")[-1][:-1])
                return dict(name=name, protection_rules=[dict(type="wait_timer", wait_timer=m)])
            if method == "POST":
                self.assertEqual(path, f"actions/workflows/{probe.TIMER}/dispatches")
                slot = int(payload["inputs"]["slot"])
                requests.append(slot)
                rows.append(run(slot, "queued", None))
                return dict(workflow_run_id=slot, html_url=rows[-1]["html_url"])
            if "pending_deployments" in path:
                m = probe.PLAN[-1 + len(rows)]
                return [dict(environment=dict(name=f"test-wait-{m}m"), wait_timer=m,
                             wait_timer_started_at="2026-12-12T10:00:00Z")]
            if path.endswith("/jobs"):
                n = int(path.split("/")[-2])
                return dict(jobs=[dict(name=f"Sample 1000 {1000 + 60 * probe.PLAN[n-1] + 3}")])
            return dict(total_count=len(rows), workflow_runs=rows)

        self.api.side_effect = fake
        with patch.object(probe, "END", datetime.max.replace(tzinfo=timezone.utc)), patch.dict(
            os.environ, GITHUB_RUN_ATTEMPT="1", GITHUB_REF="refs/heads/main",
            GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REPOSITORY=probe.REPO,
            GITHUB_RUN_ID="99", MODE="start"
        ):
            probe.main("supervise")
            probe.main("supervise")
            os.environ["MODE"] = "recover"
            for n, m in enumerate(probe.PLAN, 1):
                self.assertEqual(len(requests), n)
                os.environ.update(SLOT=str(n), GITHUB_RUN_ID=str(n), SINCE="1000", ACTUAL=str(1003 + 60*m))
                probe.main("guard")
                probe.main("observe")
                probe.main("supervise")
                self.assertEqual(len(requests), n)
                probe.main("advance")
                if n == 1:
                    self.assertEqual(requests, [1])
                rows[n-1] = run(n)
                probe.main("supervise")
            self.assertEqual(requests, list(range(1, 27)))
            self.assertTrue(probe.report(rows))

    def test_no_recovery_of_live_run_or_unstarted_experiment(self):
        with patch.object(probe, "reserve") as reserve:
            for status in ("waiting", "pending", "requested", "queued", "in_progress", "unknown"):
                probe.supervise([run(1, status, None)], "recover")
            probe.supervise([], "recover")
            reserve.assert_not_called()

    def test_only_one_retry(self):
        rows = [run(1, conclusion="cancelled")]
        self.assertEqual(probe.next_slot(rows), 1)
        self.assertIsNone(probe.next_slot(rows + [run(1, conclusion="failure", number=2)]))

    def test_duplicate_has_no_environment(self):
        with self.assertRaises(ValueError):
            probe.guard([run(1, "waiting", None), run(1, "queued", None, 2)], 1, 2)
        self.output.assert_not_called()

    def test_no_resend_after_lost_reply(self):
        with patch.object(probe, "verify"), patch.object(probe, "END", datetime.max.replace(tzinfo=timezone.utc)):
            self.api.side_effect = TimeoutError()
            with self.assertRaises(TimeoutError):
                probe.reserve(2)
            self.api.assert_called_once()
            self.assertIsNone(probe.next_slot([run(1), run(2, "queued", None)], current=1))

    def test_bad_environment_or_incomplete_history(self):
        self.api.return_value = dict(name="test-wait-5m", protection_rules=[])
        with self.assertRaises(ValueError):
            probe.verify(5)
        self.api.return_value = dict(total_count=2, workflow_runs=[run(1)])
        with self.assertRaises(ValueError):
            probe.history()

    def test_expiry(self):
        with patch.object(probe, "END", datetime.min.replace(tzinfo=timezone.utc)):
            with self.assertRaises(ValueError):
                probe.reserve(1)
            self.api.assert_not_called()
