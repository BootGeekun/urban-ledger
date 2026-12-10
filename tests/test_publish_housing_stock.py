import hashlib
import json
from pathlib import Path
from shutil import copyfile, copytree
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
        self.assertEqual(self.manifest["years"], [2013, 2018, 2023])
        self.assertEqual(self.manifest["unit"], "戸")
        self.assertEqual(len(self.payloads), 1348)
        editions = self.manifest["yearlyVerification"]
        self.assertEqual([edition["areaCount"] for edition in editions], [1340, 1310, 1283])
        self.assertEqual([edition["referenceDate"] for edition in editions], ["2013-10-01", "2018-10-01", "2023-10-01"])
        self.assertEqual([edition["referenceTime"] for edition in editions], ["00:00", "00:00", "00:00"])
        self.assertEqual([edition["source"] for edition in editions], [
            "https://www.e-stat.go.jp/stat-search/files?stat_infid=000028248852",
            "https://www.e-stat.go.jp/dbview?sid=0003355290", "https://www.e-stat.go.jp/dbview?sid=0004021421",
        ])
        self.assertEqual([edition["publishedValueCount"] for edition in editions], [6692, 6547, 6413])
        for edition, marks in zip(editions, (8, 3, 2), strict=True):
            self.assertEqual((edition["blankValueCount"], edition["zeroValueCount"], edition["markerCounts"]),
                             (0, 0, {"-": marks}))
        self.assertIn("大熊町・双葉町は全域", editions[1]["coverageNote"])
        self.assertIn("南相馬市に原表の掲載行があり", editions[2]["coverageNote"])

    def test_selected_published_stock_counts_are_unadjusted(self):
        for code, expected in {
            "00000": [[62407400, 53616300, 8791100, 8488600, 4327200], [65046700, 55665000, 9381700, 9001600, 4435800]],
            "27000": [[4680200, 3949600, 730700, 709400, 453900], [4928600, 4197000, 731600, 701900, 436100]],
            "27127": [[94640, 80190, 14450, 12910, 9630], [103050, 89710, 13350, 11400, 8020]],
            "27144": [[63480, 54500, 8980, 8690, 4390], [66610, 58650, 7960, 7540, 3800]],
            "14103": [[60470, 52780, 7690, 7070, 4760], [64750, 57110, 7640, 7210, 3990]],
        }.items():
            with self.subTest(code=code):
                self.assertEqual([[row[field] for field in stock.FIELDS] for row in self.annual(code) if row["year"] != 2013], expected)
        kita = self.annual("27127")[-1]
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
        self.assertEqual([row["year"] for row in self.annual("01345")], [2013, 2018])
        self.assertEqual([row["year"] for row in self.annual("24344")], [2023])
        self.assertEqual([row["year"] for row in self.annual("22137")], [2013, 2018, 2023])
        self.assertNotIn("22140", self.payloads)
        self.assertNotIn("07545", self.payloads)
        self.assertEqual([row["areaName"] for row in self.annual("28221")], ["篠山市", "篠山市", "丹波篠山市"])

    def test_symbol_blank_and_numeric_zero_have_distinct_values(self):
        self.assertEqual(stock.project_counts((30, "-", None, 0, 0)), {
            "totalDwellings": 30, "occupiedDwellings": None, "unoccupiedDwellings": None, "vacantDwellings": 0,
            "rentalVacantDwellings": 0, "sourceMarkers": {"occupiedDwellings": "-"},
        })
        with self.assertRaisesRegex(ValueError, "Unexpected housing stock count"):
            stock.project_counts(("unexpected", 0, 0, 0, 0))
        with self.assertRaisesRegex(ValueError, "exceeds the published vacancy total"):
            stock.project_counts((100, 80, 20, 10, 20))
        for code, year, vacant in (("27321", 2013, 750), ("27321", 2018, 970), ("29342", 2023, 330)):
            row = next(row for row in self.annual(code) if row["year"] == year)
            self.assertEqual((row["vacantDwellings"], row["rentalVacantDwellings"], row["sourceMarkers"]),
                             (vacant, None, {"rentalVacantDwellings": "-"}))

    def test_missing_or_changed_workbook_does_not_build_a_release(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            copyfile(self.raw / "manifest.json", directory / "manifest.json")
            copytree(self.raw / "2013", directory / "2013")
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

    def test_2013_sources_and_original_cell_coordinates(self):
        for area, expected, cells, identifier in (
            ("00000", (60628600, 52102200, 8526400, 8195600, 4291800),
             ("J19", "K19", "N19", "P19", "T19"), "000028248852"),
            ("27127", (81980, 70780, 11200, 10200, 6950),
             ("J40", "K40", "N40", "P40", "R40"), "000028113071"),
            ("27144", (65200, 55000, 10190, 9460, 5720),
             ("J46", "K46", "N46", "P46", "R46"), "000028113071"),
            ("14103", (58470, 50810, 7660, 7090, 5220),
             ("J20", "K20", "N20", "P20", "R20"), "000028112110"),
        ):
            row = self.annual(area)[0]
            self.assertEqual(row["year"], 2013)
            self.assertEqual(tuple(row[field] for field in stock.FIELDS), expected)
            self.assertEqual(row["verification"]["statInfId"], identifier)
            self.assertEqual(row["verification"]["sourceCells"], dict(zip(stock.FIELDS, cells, strict=True)))
            self.assertEqual(row["verification"]["viewTableNumber"], "1-1" if area == "00000" else "2-1")

    def test_2013_old_areas_and_fukushima_scope_are_preserved(self):
        self.assertEqual([row["year"] for row in self.annual("03305")], [2013])
        self.assertEqual([row["year"] for row in self.annual("03216")], [2018, 2023])
        self.assertEqual(sum(len(json.loads(data)["annual"]) == 3 for data in self.payloads.values()), 1275)
        for index, (whole, partial) in enumerate((
            ({"07542", "07543", "07545", "07546", "07547", "07548", "07564"},
             {"07211", "07212", "07308", "07541", "07544"}),
            ({"07545", "07546"}, {"07212", "07543", "07547", "07548", "07564"}),
            (set(), {"07212", "07543", "07545", "07546", "07547", "07548", "07564"}),
        )):
            scope = self.manifest["yearlyVerification"][index]["coverageExclusions"]
            self.assertEqual(set(scope["wholeAreaCodes"]), whole)
            self.assertEqual(set(scope["partialAreaCodes"]), partial)
            self.assertEqual(set(scope["affectedAreaCodes"]), {"00000", "07000"} | whole | partial)
        self.assertEqual([row["rentalVacantDwellings"] for row in self.annual("07212")], [470, 2190, 3980])

    def test_revised_legacy_workbook_and_unexpected_year_require_review(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary) / "raw"
            copytree(self.raw, directory)
            inventory = directory / "2013/manifest.json"
            legacy = json.loads(inventory.read_bytes())
            first, second = legacy["archives"][1:3]
            target = inventory.parent / first["archive"]
            target.write_bytes((inventory.parent / second["archive"]).read_bytes())
            with self.assertRaisesRegex(ValueError, "unexpected archive size|SHA-256 differs"):
                stock.build_release(directory)
            first["archiveBytes"] = target.stat().st_size
            first["archiveSha256"] = hashlib.sha256(target.read_bytes()).hexdigest()
            inventory.write_text(json.dumps(legacy))
            with self.assertRaisesRegex(ValueError, "invalid or duplicate area"):
                stock.build_release(directory)
            legacy["year"] = 2026
            inventory.write_text(json.dumps(legacy))
            with self.assertRaisesRegex(ValueError, "Expected the 2013 national"):
                stock.build_release(directory)
