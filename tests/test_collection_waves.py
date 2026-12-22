"""Large initial loads must not flood a publisher or generate an invalid Actions matrix."""

from collections import Counter
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import collection_schedule as schedule
from source_inventory import inventory

NOW = datetime(2026, 12, 22, 9, tzinfo=timezone.utc)


class CollectionWaves(unittest.TestCase):
    def selected(self, stats, notices, holds=()):
        with TemporaryDirectory() as temp:
            output = Path(temp) / "selected"
            with (patch.dict(os.environ, GITHUB_REF="refs/heads/main", GITHUB_OUTPUT=str(output),
                             GITHUB_STEP_SUMMARY=str(output) + ".summary"),
                  patch.object(schedule, "read_deadlines", return_value=(NOW, stats, notices, {})),
                  patch.object(schedule, "access_holds", return_value=set(holds)),
                  patch.object(schedule.time, "sleep") as sleep,
                  patch.object(schedule.time, "time", return_value=NOW.timestamp())):
                schedule.plan()
                selected = [json.loads(line.split("=", 1)[1]) for line in output.read_text().splitlines()]
                return selected, sleep.call_args

    def test_first_wave_limits_pressure_then_drains_every_domain(self):
        domains = {row["source"]: row["domain"] for row in inventory() if row["source"] in schedule.SCHEDULED_SOURCE_IDS}
        for row in inventory():
            if row["source"] in schedule.statistics.SOURCES:
                self.assertEqual(schedule.STAT_DOMAINS[row["source"]], row["domain"], row["source"])
        pending = dict.fromkeys(domains.keys() - schedule.PENDING_STATS, NOW)
        for _ in range(10):
            if not pending:
                break
            (selected, _), _sleep = self.selected(pending, {})
            self.assertTrue(selected)
            self.assertLessEqual(max(Counter(domains[s] for s in selected).values()), 2)
            for s in selected:
                del pending[s]
        self.assertFalse(pending)

    def test_overdue_before_future_and_suspended_keys_do_not_consume_slots_or_delay_wake(self):
        stats = {"housing-starts": NOW - timedelta(hours=1), "resident-registry": NOW,
                 "resident-ages": NOW + timedelta(minutes=11), "retail-rent": NOW + timedelta(minutes=12),
                 "family-schools": NOW + timedelta(minutes=13)}
        (selected, ignored), slept = self.selected(stats, {}, ["family-schools"])
        self.assertEqual(set(selected), {"housing-starts", "resident-registry"})
        self.assertIsNone(slept)
        self.assertEqual(ignored, [])

    def test_known_nearby_deadline_takes_precedence_over_first_time_collection(self):
        checked = NOW - timedelta(hours=157) + timedelta(minutes=3)
        ref = "refs/heads/main"
        rows = [{"ref": ref, "key": f"source-check-v1-retail-rent-1-1-initial-{int(checked.timestamp())}",
                 "created_at": checked.isoformat()}]
        stats = schedule.statistics.deadlines(["resident-registry", "housing-starts", "retail-rent"],
                                               [{"actions_caches": rows}], ref, NOW, prioritize=True)
        (selected, _), slept = self.selected(stats, {})
        self.assertEqual(selected, ["retail-rent", "resident-registry"])
        self.assertEqual(slept.args, (180,))

    def test_persistent_format_failures_cannot_starve_new_and_overdue_series(self):
        ref = "refs/heads/main"
        old = NOW - timedelta(days=40)
        attempts = ["retail-rent", "housing-starts"]
        rows = [{"ref": ref, "key": f"source-check-v1-{key}-1-1-initial-retry",
                 "created_at": (NOW - timedelta(hours=h)).isoformat()} for key, h in zip(attempts, [1, 2])]
        rows.append({"ref": ref, "key": f"source-check-v1-resident-registry-1-1-complete-{int(old.timestamp())}",
                     "created_at": old.isoformat()})
        roster = attempts + ["resident-registry", "resident-ages"]
        stats = schedule.statistics.deadlines(roster, [{"actions_caches": rows}], ref, NOW, prioritize=True)
        (first, _), _ = self.selected(stats, {})
        self.assertEqual(first, ["resident-registry", "resident-ages"])
        for key in first:
            stats[key] = NOW + timedelta(days=30)
        (second, _), _ = self.selected(stats, {})
        self.assertEqual(second, ["housing-starts", "retail-rent"])

    def test_thousand_due_keys_are_rechecked_on_the_next_timer(self):
        stats = dict.fromkeys((f"series-{i}" for i in range(1000)), NOW)
        notices = dict.fromkeys((f"collector-{i}" for i in range(1000)), NOW)
        (a, b), _ = self.selected(stats, notices)
        for group in (a, b):
            self.assertGreater(len(group), 0)
            self.assertLessEqual(len(group), 64)
        for item in a:
            stats[item] = NOW + timedelta(days=30)
        for item in b:
            notices[item] = NOW + timedelta(days=6)
        with (patch.object(schedule, "read_deadlines", return_value=(NOW, stats, notices, {})),
              patch.object(schedule, "access_holds", return_value=set())):
            self.assertEqual(schedule.next_timer("refs/heads/main"), 73)
        (c, d), _ = self.selected(stats, notices)
        self.assertFalse(set(a) & set(c))
        self.assertFalse(set(b) & set(d))

    def test_workflows_limit_parallelism_and_keep_independent_children(self):
        for filename in ("check-data-updates.yml", "collect-development-discovery.yml"):
            text = (ROOT / ".github/workflows" / filename).read_text()
            self.assertIn("fail-fast: false", text)
            self.assertRegex(text, r"max-parallel: [1-4]\n")
