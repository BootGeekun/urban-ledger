from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collection_checkpoint as clocks
import statistics_schedule as schedule
from collection_retry import failure
from release_calendar import ANNUAL, JST, MULTI_YEAR, deadline

REF = "refs/heads/main"
NOW = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)


def marker(when, state=None, ref=REF, ident=1):
    return {
        "key": f"source-check-v1-land-prices-2-1-initial-{state or int(when.timestamp())}",
        "ref": ref,
        "created_at": when.isoformat(),
        "id": ident,
    }


def archive(rows):
    stream = BytesIO()
    with ZipFile(stream, "w") as z:
        z.writestr(clocks.FILE, json.dumps({"version": 1, "ref": REF, "clocks": rows}))
    raw = stream.getvalue()
    return raw, "sha256:" + sha256(raw).hexdigest()


class CheckpointTests(unittest.TestCase):
    def test_data_after_seven_days_does_not_advance_the_monthly_check(self):
        last = NOW - timedelta(days=17)
        old = marker(last)
        data, digest = archive([old, marker(NOW, ref="refs/pull/1/merge")])
        rows = clocks.unpack(data, digest, REF, NOW)
        self.assertEqual(rows, [old])
        with (
            patch.dict(os.environ, COLLECTION_CLOCKS="v1"),
            patch.object(clocks, "previous", return_value=(rows, NOW)),
            TemporaryDirectory() as tmp,
        ):
            pages = clocks.supplement([], REF, schedule.PREFIX)
            self.assertEqual(
                schedule.deadlines(["land-prices"], pages, REF, NOW)["land-prices"],
                last + timedelta(days=30),
            )
            path = Path(tmp) / "state"
            clocks.restore("land-prices", REF, path)
            self.assertFalse(schedule.locked_due("land-prices", path, NOW))
            self.assertTrue(schedule.locked_due("land-prices", path, last + timedelta(days=30)))
            path.write_text("retry")
            clocks.restore("land-prices", REF, path)
            self.assertEqual(path.read_text(), "retry")
        with self.assertRaises(ValueError):
            clocks.unpack(data + b"!", digest, REF, NOW)

    def test_retry_wins_and_corrupt_or_non_source_values_are_not_persisted(self):
        retry = failure("prepare", 403, int(NOW.timestamp()))
        current = marker(NOW, retry.encode(), ident=98)
        self.assertEqual(
            clocks.compact([current, marker(NOW - timedelta(days=4)), marker(NOW, "url")], REF, NOW),
            [current],
        )
        self.assertEqual(
            schedule.deadlines(["land-prices"], [{"actions_caches": [current]}], REF, NOW)["land-prices"],
            retry.deadline,
        )
        row = {**current, "key": "project-collection-success-v1-aichi-eia-3-1"}
        self.assertEqual(clocks.compact([row], REF, NOW), [row])

    def test_only_default_branch_automated_handoff_is_trusted(self):
        run = {"id": 98, "head_branch": "main", "head_repository_id": 22, "head_sha": "abcd"}
        item = {"name": clocks.NAME, "expired": False, "id": 7, "workflow_run": run}
        actual = {
            **run,
            "path": ".github/workflows/check-data-updates.yml",
            "event": "workflow_dispatch",
            "actor": {"login": "github-actions[bot]"},
            "display_title": "Scheduler 19/0m",
            "run_attempt": 1,
        }
        with patch.dict(os.environ, GITHUB_REPOSITORY_ID="22"), patch.object(clocks, "api") as api:
            api.return_value = json.dumps(actual)
            self.assertTrue(clocks.trusted(item, REF))
            self.assertFalse(clocks.trusted(item, "refs/heads/other"))
            for change in (
                {"event": "pull_request"},
                {"run_attempt": 2},
                {"display_title": "Manual check (all)"},
                {"path": "evil.yml"},
                {"actor": {"login": "other"}},
                {"head_sha": "else"},
            ):
                api.return_value = json.dumps({**actual, **change})
                self.assertFalse(clocks.trusted(item, REF))

    def test_watch_windows_use_japan_time_and_end_automatically(self):
        day = datetime(2027, 7, 1, 9, tzinfo=JST)
        last = int((day - timedelta(days=10)).timestamp())
        self.assertEqual(deadline("nta-road-maps", ANNUAL, last, day - timedelta(days=2)), day)
        self.assertEqual(
            deadline("nta-road-maps", ANNUAL, int(day.timestamp()), day), day + timedelta(hours=13)
        )
        end = day + timedelta(days=2)
        self.assertEqual(
            deadline("nta-road-maps", ANNUAL, int(day.timestamp()), end), day + timedelta(days=30)
        )
        self.assertEqual(
            deadline("other", MULTI_YEAR, int(day.timestamp()), end), day + timedelta(days=60)
        )
