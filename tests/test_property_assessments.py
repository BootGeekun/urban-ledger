from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_property_assessments as assessments


class PropertyAssessmentsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = assessments.DATA / "raw" / assessments.DATASET
        cls.manifest, cls.payloads = assessments.build_release(cls.raw)

    def annual(self, code):
        return [row for row in json.loads(self.payloads[code])["annual"] if row["year"] <= 2025]

    def test_retained_archives_and_flat_release(self):
        self.assertEqual(self.manifest["years"], list(range(2016, self.manifest["through"] + 1)))
        self.assertEqual(sum(bool(self.annual(code)) for code in self.payloads), 1721)
        records = [row for row in self.manifest["yearlyVerification"] if row["year"] <= 2025]
        self.assertTrue(all(record["areaCount"] == 1719 for record in records))
        self.assertEqual([record["zeroAreaCount"] for record in records], [2, 1] + [0] * 8)
        self.assertTrue(all(not any(record["missingCount"].values()) for record in records))
        self.assertEqual(records[-1]["archiveSource"], "https://www.soumu.go.jp/main_content/001077119.xlsx")
        for entry in records:
            building = entry["buildings"]
            self.assertEqual((building["year"], building["source"]), (entry["year"], entry["source"]))
            self.assertEqual((building["tableNumber"], building["areaCount"]), ("22", 1719))
        self.assertEqual(records[-1]["buildings"]["archiveSource"],
                         "https://www.soumu.go.jp/main_content/001077120.xlsx")
        assessments.verify_flat(assessments.DATA / "published" / assessments.DATASET, self.manifest, self.payloads)

    def test_matches_workbook_totals_and_population(self):
        expected = {
            "27100": ("大阪市", 106218914, 23441573731, 9693350311, 220691),
            "27140": ("堺市", 64956158, 4561811796, 1613006221, 70229),
            "13100": ("特別区", 316753446, 162186965401, 59558265377, 512029),
        }
        for code, (name, area, assessed, taxable, rounded_average) in expected.items():
            with self.subTest(code=code):
                total = self.annual(code)[-1]
                self.assertIn("byUse", total)
                total.pop("byUse")
                total.pop("buildings")
                self.assertEqual(total, {
                    "year": 2025, "areaName": name, "areaM2": area,
                    "assessedThousandYen": assessed, "taxableThousandYen": taxable,
                })
                self.assertEqual(round(assessed * 1000 / area), rounded_average)
        self.assertEqual(self.annual("01100")[-1]["areaName"], "札幌市")
        self.assertNotIn("13101", self.payloads)
        self.assertNotIn("27144", self.payloads)

    def test_publishes_original_land_use_rows(self):
        sakai = self.annual("27140")[-1]
        classes = {
            "smallResidential": (32065350, 2502782862, 412674681),
            "generalResidential": (4661790, 292107469, 97048369),
            "nonResidential": (28229018, 1766921465, 1103283171),
        }
        self.assertEqual(sakai["byUse"], {
            name: dict(zip(assessments.MEASURES, amounts, strict=True))
            for name, amounts in classes.items()
        })
        for payload in self.payloads.values():
            for row in json.loads(payload)["annual"]:
                self.assertEqual(row["byUse"].keys(), classes.keys())
        self.assertIn("smallResidential", self.manifest["methods"]["byUse"])

    def test_count_missing_total_or_breakdown_once_per_municipality_and_measure(self):
        for measure in assessments.MEASURES:
            for use in assessments.LAND_USES.values():
                with self.subTest(measure=measure, use=use):
                    row = self.annual("27140")[-1]
                    self.assertIsNotNone(row[measure])
                    row["byUse"][use][measure] = None
                    expected = {key: int(key == measure) for key in assessments.MEASURES}
                    self.assertEqual(assessments.missing_land_counts({"27140": row}), expected)
                    row[measure] = None
                    self.assertEqual(assessments.missing_land_counts({"27140": row}), expected)

    def test_preserves_independent_rounded_area_totals(self):
        for code, year, difference in (("46492", 2018, 1), ("27213", 2021, -1)):
            with self.subTest(code=code, year=year):
                row = next(entry for entry in self.annual(code) if entry["year"] == year)
                self.assertEqual(row["areaM2"] - sum(use["areaM2"] for use in row["byUse"].values()), difference)
                self.assertEqual(row["taxableThousandYen"],
                                 sum(use["taxableThousandYen"] for use in row["byUse"].values()))

    def test_area_rounding_tolerance_does_not_apply_to_thousand_yen(self):
        base = {"A": 271403, "C": "堺市", "G": 0, "H": 0, "I": 0, "J": 0, "K": 0,
                "L": 0, "M": 0, "N": 0, "O": 0}
        records = [{**base, "D": name} for name in assessments.LAND_USES]
        with self.assertRaisesRegex(ValueError, "taxableThousandYen differs"):
            assessments.collect_year(2025, [*records, {**base, "D": assessments.LAND_TOTAL, "M": 1, "O": 1}])
        with self.assertRaisesRegex(ValueError, "incomplete land-use"):
            assessments.collect_year(2025, records)
        with self.assertRaisesRegex(ValueError, "duplicate land-use"):
            assessments.collect_year(2025, [*records, records[0]])

    def test_preserves_year_specific_geography_and_reported_zero(self):
        self.assertEqual([r["year"] for r in self.annual("04423")], [2016])
        self.assertEqual(self.annual("04216")[0]["year"], 2017)
        self.assertEqual(self.annual("40305")[-1]["year"], 2018)
        self.assertEqual(self.annual("40231")[0]["year"], 2019)
        self.assertEqual(self.annual("28221")[3]["areaName"], "篠山市")
        self.assertEqual(self.annual("28221")[4]["areaName"], "丹波篠山市")
        self.assertEqual(self.annual("07547")[0]["areaM2"], 0)
        self.assertGreater(self.annual("07547")[2]["areaM2"], 0)

    def test_preserves_blank_and_checks_reported_split(self):
        raw = {
            "A": 271403, "C": "堺市", "G": None, "H": 0, "I": 0,
            "J": 0, "K": 0, "L": 0, "M": None, "N": None, "O": None,
        }
        code, observation = assessments.observation(2025, raw)
        self.assertEqual(code, "27140")
        self.assertIsNone(observation["areaM2"])
        self.assertEqual(observation["assessedThousandYen"], 0)
        self.assertIsNone(observation["taxableThousandYen"])
        with self.assertRaisesRegex(ValueError, "exemption group totals"):
            assessments.observation(2025, {**raw, "J": 100})
        with self.assertRaisesRegex(ValueError, "whole units"):
            assessments.observation(2025, {**raw, "J": 0.5})
        with self.assertRaisesRegex(ValueError, "check digit"):
            assessments.observation(2025, {**raw, "A": 271404})

    def test_buildings_match_original_totals_and_strict_workbook(self):
        expected = {
            2022: ((261604, 47781984, 1827841286), (196354, 17552900, 483690407), (65250, 30229084, 1344150879)),
            2025: ((261457, 48656685, 1940859430), (196017, 17783446, 522499481), (65440, 30873239, 1418359949)),
        }
        for row in self.annual("27140"):
            if row["year"] in expected:
                fields = ("count", "floorAreaM2", "assessedThousandYen")
                categories = ("total", "wooden", "nonWooden")
                self.assertEqual(row["buildings"], {
                    category: dict(zip(fields, totals, strict=True))
                    for category, totals in zip(categories, expected[row["year"]], strict=True)
                })
        self.assertIn("第22表", self.manifest["credit"])

    def test_buildings_require_complete_rows_and_match_land_geography(self):
        land = {"27140": {"areaName": "堺市"}}
        row = {"A": 271403, "C": "堺市", "D": "計・総数", "F": 0, "G": 0, "H": 0}
        rows = [{**row, "D": label} for label in assessments.BUILDING_ROWS]
        with self.assertRaisesRegex(ValueError, "building municipality coverage"):
            assessments.collect_building_year(2025, [], land)
        with self.assertRaisesRegex(ValueError, "incomplete building"):
            assessments.collect_building_year(2025, [row], land)
        with self.assertRaisesRegex(ValueError, "municipality differs"):
            assessments.collect_building_year(2025, [{**row, "C": "大阪市"}], land)
        with self.assertRaisesRegex(ValueError, "nonnegative whole units"):
            assessments.collect_building_year(2025, [{**row, "H": None}], land)
        with self.assertRaisesRegex(ValueError, "exemption totals differ"):
            assessments.collect_building_year(2025, [
                {**record, "F": int(record["D"] == "木造・総数")} for record in rows
            ], land)
        with self.assertRaisesRegex(ValueError, "construction totals differ"):
            assessments.collect_building_year(2025, [
                {**record, "F": int(record["D"] in ("木造・総数", "木造・法定免税点以上のもの"))}
                for record in rows
            ], land)

    def test_fetch_does_not_publish_unverified_workbook_and_skips_existing_archive(self):
        content = b"example workbook"
        entry = {
            "archive": "land.xlsx", "archiveSource": "https://www.soumu.go.jp/main_content/example.xlsx",
            "archiveBytes": len(content), "archiveSha256": sha256(content).hexdigest(),
        }
        building = {**entry, "archive": "building.xlsx"}
        with TemporaryDirectory() as directory:
            raw = Path(directory)
            (raw / entry["archive"]).write_bytes(content)
            sources = [{**entry, "buildings": building}]
            with patch.object(assessments, "source_entries", return_value=sources), patch.object(assessments, "sleep"):
                with patch.object(assessments, "build_opener") as build:
                    build.return_value.open.return_value = BytesIO(b"x" * len(content))
                    with self.assertRaisesRegex(ValueError, "SHA-256"):
                        assessments.fetch_archives(raw)
                    self.assertEqual(list(raw.iterdir()), [raw / entry["archive"]])
                with patch.object(assessments, "build_opener") as build:
                    build.return_value.open.return_value = BytesIO(content)
                    assessments.fetch_archives(raw)
                    assessments.fetch_archives(raw)
                    self.assertEqual(build.return_value.open.call_count, 1)
                self.assertEqual((raw / building["archive"]).read_bytes(), content)
