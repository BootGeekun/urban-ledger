import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from insights.project_tenure import renter_comparisons
from publish_census_rental_tenure import DATASET, EDITION, ESTAT, ROW_FIELDS, TABLE


AREA_CODE = "13201"
TABLE_ID = "000000000001"
SOURCE = f"{ESTAT}files?stat_infid={TABLE_ID}"


def row(code, level, town, aza, housed, renters, flag="", target="", includes=""):
    return [code, level, town, aza, housed, renters, flag, target, includes]


class CensusLedger:
    def __init__(self):
        self.release = {
            "schemaVersion": 1, "year": 2025, "asOf": "2025-10-01", "edition": EDITION,
            "tableNumber": TABLE, "rowFields": list(ROW_FIELDS),
            "archives": {"13": {"source": SOURCE, "statisticalTableId": TABLE_ID}},
        }
        self.data = {
            "areaCode": AREA_CODE, "areaName": "架空市", "statisticalTableId": TABLE_ID,
            "rows": [
                row("-", 1, "-", "-", 5_000, 1_500),
                row("0001", 3, "川辺町", "-", 900, 430),
                row("000101", 4, "川辺町", "一丁目", 600, 330),
                row("000102", 4, "川辺町", "二丁目", 300, 100),
                row("0002", 2, "丘町", "-", 70, 0),
                row("0003", 2, "南町", "-", 100, "-"),
            ],
        }

    def area(self, dataset, code):
        if (dataset, code) != (DATASET, AREA_CODE):
            raise AssertionError((dataset, code))
        return self.data

    def manifest(self, dataset):
        if dataset != DATASET:
            raise AssertionError(dataset)
        return self.release


class RenterComparisonTests(unittest.TestCase):
    def setUp(self):
        self.ledger = CensusLedger()

    def compare(self, towns):
        return renter_comparisons(self.ledger, AREA_CODE, towns)

    def test_one_period_per_town_and_published_city_total(self):
        table, = self.compare(["川辺町一丁目", "川辺町二丁目", "丘町", "南町"])
        self.assertEqual((table["id"], table["unit"], table["periodKind"], table["periods"]),
                         ("town_renters", "%", "year", ["2025"]))
        self.assertEqual(table["series"], [
            {"label": "川辺町一丁目", "values": [55.0]},
            {"label": "川辺町二丁目", "values": [33.3]},
            {"label": "丘町", "values": [0.0]},
            {"label": "南町", "values": [None]},
            {"label": "架空市全体", "values": [30.0]},
        ])
        self.assertIn("2025年10月1日", table["summary"])
        self.assertIn("330／600世帯", table["summary"])
        self.assertIn("住宅に住む一般世帯", table["method"])
        self.assertIn("丘町は分母が100世帯未満", table["caution"])
        self.assertEqual(table["sources"], [SOURCE])

    def test_disjoint_names_no_fuzzy_matching_or_invented_total(self):
        self.ledger.data["rows"].pop(0)
        table, = self.compare(["川辺町", "丘町", "川辺町1丁目"])
        self.assertEqual(table["series"], [
            {"label": "川辺町", "values": [47.8]},
            {"label": "丘町", "values": [0.0]},
            {"label": "川辺町1丁目", "values": [None]},
        ])
        with self.assertRaises(ValueError):
            self.compare(["川辺町", "川辺町一丁目"])
        self.assertEqual(self.compare(["川辺町一丁目", "別の市の町"]), [])
        self.ledger.data = None
        self.assertEqual(self.compare(["川辺町一丁目", "丘町"]), [])

    def test_confidential_merges_block_affected_subtotals_across_town_boundaries(self):
        rows = self.ledger.data["rows"]
        rows[3] = row("000102", 4, "川辺町", "二丁目", "X", "X", "秘匿地域", "000401")
        rows.extend([
            row("0004", 3, "浜町", "-", 290, 70),
            row("000401", 4, "浜町", "一丁目", 250, 65, "合算地域あり", "", "000102"),
            row("0005", 2, "東町", "-", 200, 50),
        ])
        for town in ("川辺町", "浜町", "川辺町二丁目", "浜町一丁目"):
            with self.subTest(town=town):
                table, = self.compare([town, "東町", "丘町"])
                self.assertEqual(table["series"][0], {"label": town, "values": [None]})
        self.assertEqual(self.compare(["川辺町", "浜町"]), [])

    def test_internal_merge_leaves_unflagged_parent_usable(self):
        rows = self.ledger.data["rows"]
        rows[2] = row("000101", 4, "川辺町", "一丁目", 900, 430, "合算地域あり", "", "000102")
        rows[3] = row("000102", 4, "川辺町", "二丁目", "X", "X", "秘匿地域", "000101")
        table, = self.compare(["川辺町", "丘町"])
        self.assertEqual(table["series"][0], {"label": "川辺町", "values": [47.8]})
        self.assertEqual(self.compare(["川辺町一丁目", "川辺町二丁目"]), [])

    def test_ambiguous_names_and_zero_denominators_have_no_share(self):
        self.ledger.data["rows"].extend([
            row("0004", 2, "南町", "-", 19, 4),
            row("0005", 2, "東町", "-", 0, 0),
        ])
        table, = self.compare(["川辺町一丁目", "丘町", "南町", "東町"])
        self.assertEqual(table["series"][2:4], [
            {"label": "南町", "values": [None]}, {"label": "東町", "values": [None]},
        ])

    def test_bad_count_and_duplicate_code_are_corruption(self):
        rows = self.ledger.data["rows"]
        valid = rows[2]
        for count in (True, 601, -1, None, "1"):
            with self.subTest(count=count):
                rows[2] = [*valid[:5], count, *valid[6:]]
                with self.assertRaises(ValueError):
                    self.compare(["川辺町一丁目", "丘町"])
        rows[2] = valid
        rows.append(valid)
        with self.assertRaises(ValueError):
            self.compare(["川辺町一丁目", "丘町"])

    def test_rejects_source_mismatches_and_invalid_arguments(self):
        for towns in (["丘町"], ["丘町", "丘町"], ["丘町", 3], ["丘町", " 南町"]):
            with self.subTest(towns=towns), self.assertRaises(ValueError):
                self.compare(towns)
        with self.assertRaises(ValueError):
            renter_comparisons(self.ledger, "13", ["丘町", "南町"])
        self.ledger.data["statisticalTableId"] = "000000000002"
        with self.assertRaises(ValueError):
            self.compare(["川辺町一丁目", "丘町"])
        self.ledger.data["statisticalTableId"] = TABLE_ID
        self.ledger.release["asOf"] = "2020-10-01"
        with self.assertRaises(ValueError):
            self.compare(["川辺町一丁目", "丘町"])


if __name__ == "__main__":
    unittest.main()
