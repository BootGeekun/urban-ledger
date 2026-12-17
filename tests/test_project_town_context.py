"""A statistical table can omit the county, but never the administrative code."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from insights.project_context import DAYTIME, ProjectLedger, statistical_names
from insights.project_local_context import CONTEXT_LIMITS, add_context_tables
from insights.project_release_checks import _table
from insights.projects import instant


WHEN = instant("2026-12-18T04:16:46+09:00")


class TownContextTests(unittest.TestCase):
    def setUp(self):
        self.ledger = ProjectLedger(ROOT / "data/published")

    def read(self, code, *groups):
        tables, gaps = [], []
        add_context_tables(self.ledger, code, list(groups), tables, gaps, WHEN)
        for table in tables:
            _table(table, WHEN, {}, code)
        return {table["id"]: table for table in tables}, gaps

    def test_county_is_optional_only_in_the_statistical_row_for_that_code(self):
        for code, names in (
            ("27301", {"三島郡島本町", "島本町"}),
            ("28481", {"赤穂郡上郡町", "上郡町"}),
            ("10366", {"多野郡上野村", "上野村"}),
            ("40344", {"糟屋郡須惠町", "須惠町", "須恵町"}),
            ("04203", {"塩竈市", "塩竃市"}),
            ("21219", {"郡上市"}),
            ("28221", {"丹波篠山市"}),
        ):
            with self.subTest(code=code):
                self.assertEqual(statistical_names(self.ledger.cities[code]), names)
        other = {**self.ledger.cities["40344"], "areaCode": "99999"}
        self.assertNotIn("須恵町", statistical_names(other))
        self.assertEqual(self.read("01696", "daytime")[0], {})  # 国後郡泊村 has no row.
        self.assertIn("daytime", self.read("01403", "daytime")[0])  # 古宇郡泊村 has its own row.

    def test_five_families_keep_the_full_official_name(self):
        for code in ("27301", "28481", "40344"):
            with self.subTest(code=code):
                tables, gaps = self.read(code, *CONTEXT_LIMITS)
                self.assertEqual(gaps, [])
                self.assertEqual(tables.keys(), {"daytime", "domestic_migration", "rental_vacancies",
                                                "population_projection", "economic_establishments", "economic_employees"})
                for table in tables.values():
                    self.assertIn(self.ledger.cities[code]["areaName"], table["title"])
                    self.assertNotIn("市区", table["caution"])

    def test_glyph_variant_restores_2013_only_for_the_same_code(self):
        table = self.read("04203", "rental_vacancies")[0]["rental_vacancies"]
        self.assertEqual(table["series"][0]["values"][table["periods"].index("2013-10-01")], 590)

    def test_net_migration_can_have_opposite_signs_for_different_age_groups(self):
        table = self.read("01303", "domestic_migration")[0]["domestic_migration"]
        i = table["periods"].index("2025")
        self.assertEqual([s["values"][i] for s in table["series"]], [5, -79])
        self.assertIn("転入超過と転出超過が逆", table["caution"])

    def test_ignored_markers_do_not_create_zeroes_or_stop_the_other_years(self):
        tables, _ = self.read("07543", "daytime")
        table = tables["daytime"]
        at = table["periods"].index("2015")
        self.assertEqual(table["series"][0]["values"][at], 2961)
        self.assertIsNone(table["series"][1]["values"][at])
        self.assertIn("2020年", table["summary"])
        self.assertNotIn("2015年", table["summary"])
        tables, gaps = self.read("07546", "daytime", "domestic_migration")
        self.assertEqual(tables.keys(), {"domestic_migration"})
        self.assertIn("この町", gaps[0])
        self.assertIn("同じ年", gaps[0])

    def test_different_county_and_unrecognized_markers_are_not_accepted(self):
        source = self.ledger.area(DAYTIME, "27301")
        with patch.object(self.ledger, "area", return_value=source):
            for row in source["annual"]:
                row["areaName"] = "別の郡島本町"
            self.assertEqual(self.read("27301", "daytime")[0], {})
            source["annual"][-1].update(areaName="島本町", nighttimePopulation="?")
            with self.assertRaisesRegex(ValueError, "Invalid daytime population"):
                self.read("27301", "daytime")
