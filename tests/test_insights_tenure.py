import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from insights.model import Analysis
from insights.tenure import populate
from publish_census_rental_tenure import DATASET, ROW_FIELDS


SOURCE = "https://www.e-stat.go.jp/stat-search/files?stat_infid=000040528753"


class CensusLedger:
    def __init__(self):
        self.area_calls = []
        self.areas = {}
        self.release = {
            "schemaVersion": 1, "year": 2025, "asOf": "2025-10-01", "edition": "不詳補完値",
            "tableNumber": "7-1", "rowFields": list(ROW_FIELDS),
            "archives": {"27": {"prefectureName": "大阪府", "source": SOURCE,
                                "statisticalTableId": "000040528753"}},
        }

    def manifest(self, dataset):
        if dataset != DATASET:
            raise ValueError(dataset)
        return self.release

    def area(self, dataset, code):
        if dataset != DATASET:
            raise ValueError(dataset)
        self.area_calls.append(code)
        return self.areas.get(code)


class TenureAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.ledger = CensusLedger()
        self.city = {"areaCode": "27127", "areaName": "大阪市北区", "prefectureName": "大阪府", "parent": "27100"}
        self.area = {
            "areaCode": "27127", "areaName": "大阪市北区", "statisticalTableId": "000040528753",
            "rows": [
                ["-", 1, "-", "-", 94_711, 52_288, "", "", ""],
                ["0010", 2, "町", "-", 2_100, 1_000, "", "", ""],
                ["0020", 2, "別の町", "-", "X", "X", "秘匿地域", "0010", ""],
            ],
        }
        self.ledger.areas = {"27127": self.area}

    def results(self):
        result = Analysis(self.city, self.ledger)
        populate(result)
        return result

    def test_uses_the_published_level_one_numerator_and_denominator(self):
        result = self.results()
        fact = result.facts["renter_share"]
        self.assertEqual(fact["period"], "2025-10-01")
        self.assertEqual(fact["areaCode"], "27127")
        self.assertEqual(fact["unit"], "世帯・％")
        self.assertEqual(fact["sources"], [SOURCE])
        self.assertEqual(fact["values"]["households"], 94_711)
        self.assertEqual(fact["values"]["privateRenters"], 52_288)
        self.assertAlmostEqual(fact["values"]["percent"], 52_288 / 94_711 * 100)
        self.assertIn("住宅に住む一般世帯94,711世帯", fact["text"])
        self.assertIn("52,288世帯（55.2%）", fact["text"])
        self.assertIn("不詳補完値", fact["text"])

    def test_missing_designated_city_is_not_built_from_its_wards(self):
        self.city = {**self.city, "areaCode": "27100", "areaName": "大阪市", "parent": None}
        result = self.results()
        self.assertNotIn("renter_share", result.facts)
        self.assertEqual(self.ledger.area_calls, ["27100"])
        self.assertTrue(any("大阪市全体" in message for message in result.limitations))

    def test_missing_duplicate_or_non_total_level_one_receives_no_fact(self):
        total = self.area["rows"][0]
        towns = self.area["rows"][1:]
        for rows in (towns, [total, *towns, total], [["0010", *total[1:]], *towns]):
            with self.subTest(rows=rows):
                self.area["rows"] = rows
                self.assertNotIn("renter_share", self.results().facts)

    def test_level_one_confidentiality_merge_and_missing_values_prevent_a_fact(self):
        total = self.area["rows"][0]
        for column, value in ((4, "X"), (5, "-"), (5, None), (6, "秘匿地域"), (7, "0010"), (8, "0010;0020"),
                              (4, 0), (5, 100_000), (5, -1), (5, True)):
            with self.subTest(column=column, value=value):
                modified = total.copy()
                modified[column] = value
                self.area["rows"][0] = modified
                self.assertNotIn("renter_share", self.results().facts)
        self.area["rows"][0] = [*total[:5], 0, *total[6:]]
        self.assertEqual(self.results().facts["renter_share"]["values"]["percent"], 0)

    def test_area_and_prefectural_table_mismatch_prevent_a_fact(self):
        for key, value in (("areaName", "別の区"), ("areaCode", "27128"), ("statisticalTableId", "000040528529")):
            with self.subTest(key=key, value=value):
                self.ledger.areas["27127"] = {**self.area, key: value}
                self.assertNotIn("renter_share", self.results().facts)
        self.ledger.areas["27127"] = self.area
        archive = self.ledger.release["archives"]["27"]
        archive["prefectureName"] = "滋賀県"
        self.assertNotIn("renter_share", self.results().facts)
        archive["prefectureName"] = "大阪府"
        archive["source"] = "https://www.e-stat.go.jp/stat-search/files?stat_infid=000040528529"
        self.assertNotIn("renter_share", self.results().facts)

    def test_unexpected_census_edition_or_layout_is_rejected(self):
        self.ledger.release["edition"] = "原数値"
        with self.assertRaisesRegex(ValueError, "edition or row layout"):
            self.results()
        self.ledger.release["edition"] = "不詳補完値"
        self.ledger.release["rowFields"][4], self.ledger.release["rowFields"][5] = (
            self.ledger.release["rowFields"][5], self.ledger.release["rowFields"][4],
        )
        with self.assertRaisesRegex(ValueError, "edition or row layout"):
            self.results()


if __name__ == "__main__":
    unittest.main()
