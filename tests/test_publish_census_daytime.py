import csv
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_census_daytime as daytime


class CensusDaytimePublicationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = daytime.DATA / "raw" / daytime.DATASET
        cls.index, cls.payloads = daytime.build_release(cls.raw)

    def rows(self, code):
        data = self.payloads[code]
        self.assertEqual(sha256(data).hexdigest(), self.index["sha256"][code])
        self.assertEqual(self.index["areas"][code], f"versions/{self.index['version']}/{code}.json")
        area = json.loads(data)
        self.assertEqual(area["areaCode"], code)
        return {row["year"]: row for row in area["annual"]}

    def test_national_coverage_and_official_downtown_and_suburban_values(self):
        evidence = self.index["yearlyVerification"]
        self.assertEqual(self.index["years"], [2015, 2020])
        self.assertEqual([item["areaCount"] for item in evidence], [1965, 1965])
        self.assertEqual([item["statisticalTableId"] for item in evidence], ["000031586670", "000032214141"])
        self.assertEqual([item["sourceColumns"]["daytimePopulation"] for item in evidence], ["P", "R"])
        cases = {
            "27127": [(123667, 411133, 26394, 313860, 332.4516645508), (139376, 420354, 30573, 311551, 301.59712)],
            "27144": [(135746, 131263, 39057, 34574, 96.6975085822), (135375, 129579, 37751, 31955, 95.71856)],
            "00000": [(127094745, 127094745, "-", "-", 100), (126146099, 126146099, "-", "-", 100)],
        }
        for code, expected in cases.items():
            with self.subTest(code=code):
                self.assertEqual([tuple(row[key] for key in daytime.FIELDS) for row in self.rows(code).values()], expected)
        tokyo = self.rows("13100")[2020]
        self.assertEqual((tokyo["areaName"], tokyo["areaTypeCode"], tokyo["inflowPopulation"]), ("特別区部", "1", 3037976))

    def test_unknown_destination_residents_come_from_2020_daytime_population_only(self):
        field = "unknownDestinationResidents"
        evidence = self.index["yearlyVerification"]
        self.assertEqual(self.index["units"][field], "人")
        self.assertNotIn(field, evidence[0]["sourceColumns"])
        self.assertEqual(evidence[1]["sourceColumns"][field], "W")
        for code, expected in {"00000": 17930853, "27127": 48105, "27144": 23193,
                               "10366": 2, "07546": "-"}.items():
            with self.subTest(code=code):
                rows = self.rows(code)
                self.assertNotIn(field, rows[2015])
                self.assertEqual(rows[2020][field], expected)

    def test_not_published_counts_and_changes_in_area_code_are_not_filled(self):
        futaba = self.rows("07546")
        self.assertEqual([tuple(row[key] for key in daytime.FIELDS) for row in futaba.values()],
                         [("-", 322, "-", 322, "-"), ("-", 997, "-", 997, "-")])
        mikurajima = self.rows("13382")[2020]
        self.assertEqual((mikurajima["outflowPopulation"], mikurajima["daytimeNighttimeRatio"]), ("-", 102.16718))
        for old, current in (("04423", "04216"), ("40305", "40231")):
            self.assertEqual(list(self.rows(old)), [2015])
            self.assertEqual(list(self.rows(current)), [2020])
        self.assertEqual(list(self.rows("22137")), [2015, 2020])
        self.assertNotIn("22140", self.payloads)

    def test_wrong_archive_id_and_digest_fail(self):
        original = json.loads((self.raw / "manifest.json").read_bytes())["sources"][0]
        with self.assertRaisesRegex(ValueError, "unexpected original Census table metadata"):
            daytime.read_archive(self.raw, {**original, "statisticalTableId": "000032214141"}, 2015)
        with self.assertRaisesRegex(ValueError, "source SHA-256 differs"):
            daytime.read_archive(self.raw, {**original, "archiveSha256": "0" * 64}, 2015)

    def test_wrong_csv_flow_header_is_rejected(self):
        path = self.raw / "2015-table-1.csv"
        with path.open(encoding="cp932", newline="") as source:
            records = csv.reader(source)
            headers = [next(records) for _ in range(14)]
        headers[12][19], headers[12][20] = headers[12][20], headers[12][19]
        with TemporaryDirectory() as directory:
            bad = Path(directory) / "altered.csv"
            with bad.open("w", encoding="cp932", newline="") as output:
                csv.writer(output).writerows(headers)
            with self.assertRaisesRegex(ValueError, "Unexpected Census 2015 header"):
                list(daytime.csv_rows(bad))


class CensusDaytimeValueTest(unittest.TestCase):
    def test_unknown_destination_counts_validate_known_values_and_preserve_markers(self):
        row = {"nighttimePopulation": 100, "daytimePopulation": 120}
        parse = daytime.unknown_destination_residents
        self.assertEqual(parse("10366", row, {"O": 2, "P": "-", "W": 2}), 2)
        self.assertEqual(parse("10366", row, {"O": 2, "P": 3, "W": "X"}), "X")
        self.assertIsNone(parse("10366", row, {"O": "-", "P": "-"}))
        for cells in ({"O": 2, "P": 3, "W": 4}, {"O": 2, "P": 3, "W": 6},
                      {"O": 8, "P": "-", "W": 5}, {"W": 101}):
            with self.subTest(cells=cells), self.assertRaisesRegex(ValueError, "unknown destination population"):
                parse("10366", row, cells)

    def test_invalid_and_missing_values_are_distinct(self):
        cases = [
            ([100, 101, 1, 3, "101"], "totals do not reconcile"),
            ([100, 102, 1, 3, "101"], "ratio does not reconcile"),
            ([100, 102, 1, 3, "102.000001"], "precision"),
            ([100, 102, -1, 3, "102"], "population count"),
        ]
        for values, reason in cases:
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, reason):
                daytime.area_row(2020, "10366", "3", "上野村", values)
        _, row = daytime.area_row(2020, "10366", "3", "上野村", [0, 1, None, "X", "-"])
        self.assertEqual(tuple(row[key] for key in daytime.FIELDS), (0, 1, None, "X", "-"))


if __name__ == "__main__":
    unittest.main()
