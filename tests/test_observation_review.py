"""The routine path is narrower than the set of valid snapshots."""

from copy import deepcopy
from unittest.mock import Mock
from datetime import date
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from observatory.editions import validate
from observatory.cities import latest_nursery_csv, meguro
from statistics_update_policy import check_recurring_rows, ManualReview


def snapshot(code):
    return json.loads((ROOT / "data/published" / code / "current.json").read_bytes())


def roll(value):
    d = date.fromisoformat((value + "-01")[:10])
    return d.replace(year=d.year + int(d.month == 12), month=d.month % 12 + 1).isoformat()[: len(value)]


def change_month(facts):
    after = deepcopy(facts)
    after["through"] = roll(facts["through"])
    for r in after["rows"]:
        r["period"] = after["through"]
        if "referenceMonth" in r:
            r["referenceMonth"] = roll(r["referenceMonth"])
        if "periods" in r:
            r["periods"] = [roll(t) for t in r["periods"]]
    return after


class Review(unittest.TestCase):
    def test_osaka_changes_in_coverage_and_ward_urls_stay_for_review(self):
        for code in ("osaka-nursery-tables", "osaka-nursery-attachments"):
            before = snapshot(code)
            after = change_month(before)
            validate(code, after)
            check_recurring_rows(code, before, after)
            with self.assertRaises(ManualReview):
                check_recurring_rows(code, before, change_month(after))
            with self.assertRaises(ManualReview):
                check_recurring_rows(code, before, before)
            altered = deepcopy(after)
            altered["rows"][0]["url"] = altered["rows"][1]["url"]
            with self.assertRaises(ManualReview):
                check_recurring_rows(code, before, altered)
            missing = deepcopy(after)
            for r in missing["rows"]:
                if r["classes"][1][0]:
                    r["classes"][1] = [0, None, None]
            with self.assertRaises(ManualReview):
                check_recurring_rows(code, before, missing)
            for r in after["rows"]:
                if r["classes"][1][0]:
                    r["classes"][1][1:] = [0, 0]
            # A reported zero may be true but must be checked if an entire source drops to zero.
            if any(r["classes"][1][2] for r in before["rows"]):
                with self.assertRaises(ManualReview):
                    check_recurring_rows(code, before, after)

    def test_a_large_drop_in_one_ward_cannot_disappear_into_city_totals(self):
        code = "osaka-nursery-tables"
        before = snapshot(code)
        after = change_month(before)
        row = max(after["rows"], key=lambda r: sum(cell[2] or 0 for cell in r["classes"]))
        for cell in row["classes"]:
            if cell[0]:
                cell[1:] = [0, 0]
        with self.assertRaises(ManualReview):
            check_recurring_rows(code, before, after)

    def test_yokohama_preserves_the_three_matched_months_and_ward_arithmetic(self):
        code = "yokohama-nursery-cohort"
        before = snapshot(code)
        after = change_month(before)
        validate(code, after)
        check_recurring_rows(code, before, after)
        after["rows"][0]["matched"] += 1
        with self.assertRaisesRegex(ValueError, "do not add up"):
            validate(code, after)
        after = change_month(before)
        for row in after["rows"]:
            row["fullWithQueue"][-1] = 0
        validate(code, after)
        with self.assertRaises(ManualReview):
            check_recurring_rows(code, before, after)

    def test_kobe_accepts_a_new_month_not_a_revision_or_dropped_district(self):
        code = "kobe-arrivals"
        data = snapshot(code)
        # Isolate one existing month and simulate an additional monthly block.
        before = {**data, "rows": [r for r in data["rows"] if r["period"] == data["through"]]}
        after = change_month(before)
        after["rows"] = sorted(
            after["rows"] + deepcopy(before["rows"]), key=lambda r: (r["area"], r["period"])
        )
        validate(code, after)
        check_recurring_rows(code, before, after)
        broken = deepcopy(after)
        broken["rows"].pop()
        with self.assertRaises(ManualReview):
            check_recurring_rows(code, before, broken)
        after["rows"][0]["arrivals"] += 1
        with self.assertRaises(ManualReview):
            check_recurring_rows(code, before, after)

    def test_changing_gross_counts_in_both_directions_cannot_hide_lost_coverage(self):
        facts = snapshot("migration-age-balance")
        row = facts["rows"][1]
        for direction in ("inbound", "outbound"):
            row[direction][0] += 1
            row[direction][7] += 1
        with self.assertRaisesRegex(ValueError, "reconcile"):
            validate("migration-age-balance", facts)


class DirectNurseryPublisher(unittest.TestCase):
    def test_no_date_and_conflicting_releases_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "No dated"):
            latest_nursery_csv({"resources": []})
        rows = [{"name": "令和8年11月20日", "url": f"https://example.test/{n}.csv"} for n in (1, 2)]
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            latest_nursery_csv({"resources": rows})
        rows[0]["name"] = "令和8年10月23日"
        self.assertEqual(latest_nursery_csv({"resources": rows}), ("2026-11-20", rows[1]["url"]))

    def test_do_not_follow_arbitrary_cross_catalogue_links(self):
        read = Mock()
        read.ckan.return_value = {
            "name": "t131105d0000000147",
            "title": "空き状況",
            "url": "https://example.test/other",
        }
        with self.assertRaisesRegex(ValueError, "catalogue owner"):
            meguro(read, "catalogue")
        read.ckan.assert_called_once_with("catalogue")
        read.assert_not_called()

    def test_wrong_organization_or_regressing_direct_version_is_not_used(self):
        for owner, message in (("別の区", "Different childcare"), ("目黒区", "appears older")):
            read = Mock()
            read.ckan.side_effect = [
                {
                    "name": "t131105d0000000147",
                    "title": "空き状況",
                    "url": "https://data.bodik.jp/dataset/131105_available_child_care",
                    "resources": [{"name": "2026年11月20日", "url": "https://example.test/new.csv"}],
                },
                {
                    "name": "131105_available_child_care",
                    "title": "空き状況",
                    "id": "4c8591a5-dff1-4e12-ad9a-420db9a960fe",
                    "organization": {"title": owner},
                    "resources": [{"name": "2026年10月23日", "url": "https://example.test/old.csv"}],
                },
            ]
            with self.assertRaisesRegex(ValueError, message):
                meguro(read, "catalogue")
            read.assert_not_called()
