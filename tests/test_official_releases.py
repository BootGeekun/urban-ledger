"""Differentiate official schedules, posted tables and approved statistics."""

import json
from datetime import date, datetime
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from observatory.bulletins import permitted_table, release_window, compare, collect
from observatory.catalog import FEEDS
from observatory.inputs import Reader
from observatory.quality import status
from release_calendar import deadline, JST


class Catalogues(unittest.TestCase):
    def test_format_windows_only_for_scheduled_transition(self):
        for start in [datetime(2027, 1, 27, 9, tzinfo=JST), datetime(2027, 2, 1, 9, tzinfo=JST)]:
            before = start.replace(hour=8)
            self.assertEqual(
                deadline("address-format", 157, before.timestamp() - 27 * 3600, before), start
            )
            self.assertEqual(
                deadline("address-format", 157, before.timestamp(), before), start.replace(hour=21)
            )
            normal = before.replace(year=2028)
            self.assertEqual(
                (deadline("address-format", 157, normal.timestamp(), normal) - normal).total_seconds(),
                157 * 3600,
            )

    def test_pending_and_late(self):
        code = "population-table-calendar"
        payload = json.loads((ROOT / "data" / "published" / code / "current.json").read_bytes())
        self.assertEqual(len(payload["rows"]), 11)
        demo = {
            "rows": [
                {"key": "a", "schedule": "2027-05", "status": "planned"},
                {"key": "b", "schedule": "2027-01-22", "status": "planned"},
            ]
        }
        self.assertEqual(status(code, demo, date(2027, 1, 22))["overdue"], [])
        self.assertEqual(status(code, demo, date(2027, 5, 20))["overdue"], ["b"])
        self.assertEqual(status(code, demo, date(2027, 6, 1))["overdue"], ["a", "b"])
        self.assertEqual(release_window("令和9年5月まで"), "2027-05")
        with self.assertRaises(ValueError):
            release_window("令和9年2月30日")
        checked = datetime(2027, 1, 17, 10, tzinfo=JST)
        self.assertEqual(
            deadline(code, 720, checked.timestamp(), checked), datetime(2027, 1, 22, 9, tzinfo=JST)
        )
        checked = checked.replace(year=2028)
        self.assertEqual(
            deadline(code, 720, checked.timestamp(), checked), datetime(2028, 2, 16, 10, tzinfo=JST)
        )

    def test_tables_must_match_the_survey(self):
        survey = "00200521"
        base = "https://www.e-stat.go.jp/stat-search/files?"
        self.assertTrue(permitted_table(base + "lid=000001491012", survey))
        self.assertFalse(permitted_table(base + "lid=1&lid=2", survey))
        self.assertFalse(permitted_table(base + "toukei=00200522&tstat=2", survey))
        self.assertFalse(permitted_table(base + "tstat=2&url=example.com", survey))
        old = [{"key": "work", "status": "candidate"}]
        new = [{"key": "work", "status": "planned"}]
        with self.assertRaises(ValueError):
            compare(old, new)
        compare(new, old)

    def test_business_link_is_an_alert_not_a_new_observation(self):
        code = "business-table-calendar"
        feed = FEEDS[code]

        def result(markup):
            read = Reader(feed.roots, lambda *_: ("令和8年経済センサス" + markup).encode())
            read.feed_code = code
            return collect(read, feed.index)[1][0]["status"]

        self.assertEqual(result("順次更新いたします"), "planned")
        self.assertEqual(
            result('<a href="https://www.e-stat.go.jp/stat-search/files?lid=000001234567">統計表</a>'),
            "candidate",
        )
        with self.assertRaises(ValueError):
            result("掲載予定")
