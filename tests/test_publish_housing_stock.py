import hashlib
import json
from pathlib import Path
from shutil import copyfile
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_housing_stock as stock


class HousingStockPublicationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = stock.DATA / "raw" / stock.DATASET
        cls.manifest, cls.payloads = stock.build_release(cls.raw)

    def annual(self, area):
        content = self.payloads[area]
        self.assertEqual(hashlib.sha256(content).hexdigest(), self.manifest["sha256"][area])
        return json.loads(content)["annual"]

    def test_all_source_regions_per_year_and_reference_dates(self):
        self.assertEqual(self.manifest["years"], [2018, 2023])
        self.assertEqual(self.manifest["unit"], "戸")
        self.assertEqual(len(self.payloads), 1312)
        editions = self.manifest["yearlyVerification"]
        self.assertEqual([edition["areaCount"] for edition in editions], [1310, 1283])
        self.assertEqual([edition["referenceDate"] for edition in editions], ["2018-10-01", "2023-10-01"])
        self.assertEqual([edition["referenceTime"] for edition in editions], ["00:00", "00:00"])
        self.assertEqual([edition["source"] for edition in editions], [
            "https://www.e-stat.go.jp/dbview?sid=0003355290", "https://www.e-stat.go.jp/dbview?sid=0004021421",
        ])
        self.assertEqual([edition["publishedValueCount"] for edition in editions], [6547, 6413])
        for edition, marks in zip(editions, (3, 2), strict=True):
            self.assertEqual((edition["blankValueCount"], edition["zeroValueCount"], edition["markerCounts"]),
                             (0, 0, {"-": marks}))
        self.assertIn("大熊町・双葉町は全域", editions[0]["coverageNote"])
        self.assertIn("南相馬市に原表の掲載行があり", editions[1]["coverageNote"])

    def test_selected_published_stock_counts_are_unadjusted(self):
        for code, expected in {
            "00000": [[62407400, 53616300, 8791100, 8488600, 4327200], [65046700, 55665000, 9381700, 9001600, 4435800]],
            "27000": [[4680200, 3949600, 730700, 709400, 453900], [4928600, 4197000, 731600, 701900, 436100]],
            "27127": [[94640, 80190, 14450, 12910, 9630], [103050, 89710, 13350, 11400, 8020]],
            "27144": [[63480, 54500, 8980, 8690, 4390], [66610, 58650, 7960, 7540, 3800]],
            "14103": [[60470, 52780, 7690, 7070, 4760], [64750, 57110, 7640, 7210, 3990]],
        }.items():
            with self.subTest(code=code):
                self.assertEqual([[row[field] for field in stock.FIELDS] for row in self.annual(code)], expected)
        kita = self.annual("27127")[1]
        self.assertEqual(kita["occupiedDwellings"] + kita["unoccupiedDwellings"] - kita["totalDwellings"], 10)
        self.assertEqual(kita["areaName"], "大阪市　北区")

    def test_source_geography_membership_names_and_old_codes(self):
        for code, kind in {
            "00000": "national", "27000": "prefecture", "13100": "special_ward_area",
            "13101": "special_ward", "27100": "designated_city", "27127": "designated_city_ward",
            "01202": "municipality", "24344": "municipality",
        }.items():
            with self.subTest(code=code):
                self.assertEqual({row["geographyType"] for row in self.annual(code)}, {kind})
        self.assertEqual([row["year"] for row in self.annual("01345")], [2018])
        self.assertEqual([row["year"] for row in self.annual("24344")], [2023])
        self.assertEqual([row["year"] for row in self.annual("22137")], [2018, 2023])
        self.assertNotIn("22140", self.payloads)
        self.assertNotIn("07545", self.payloads)
        self.assertEqual([row["areaName"] for row in self.annual("28221")], ["篠山市", "丹波篠山市"])

    def test_symbol_blank_and_numeric_zero_have_distinct_values(self):
        self.assertEqual(stock.project_counts((30, "-", None, 0, 0)), {
            "totalDwellings": 30, "occupiedDwellings": None, "unoccupiedDwellings": None, "vacantDwellings": 0,
            "rentalVacantDwellings": 0, "sourceMarkers": {"occupiedDwellings": "-"},
        })
        with self.assertRaisesRegex(ValueError, "Unexpected housing stock count"):
            stock.project_counts(("unexpected", 0, 0, 0, 0))
        with self.assertRaisesRegex(ValueError, "exceeds the published vacancy total"):
            stock.project_counts((100, 80, 20, 10, 20))
        for code, year, vacant in (("27321", 2018, 970), ("29342", 2023, 330)):
            row = next(row for row in self.annual(code) if row["year"] == year)
            self.assertEqual((row["vacantDwellings"], row["rentalVacantDwellings"], row["sourceMarkers"]),
                             (vacant, None, {"rentalVacantDwellings": "-"}))

    def test_missing_or_changed_workbook_does_not_build_a_release(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            copyfile(self.raw / "manifest.json", directory / "manifest.json")
            for year in (2018, 2023):
                name = f"{year}-table-1-2.xlsx"
                archive = directory / name
                with self.assertRaisesRegex(ValueError, f"Missing {name}"):
                    stock.build_release(directory)
                copyfile(self.raw / name, archive)
            data = bytearray(archive.read_bytes())
            data[-1] ^= 1
            archive.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "SHA-256 differs"):
                stock.build_release(directory)
