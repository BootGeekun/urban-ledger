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
        return json.loads(self.payloads[code])["annual"]

    def test_retained_archives_and_flat_release(self):
        self.assertEqual(self.manifest["years"], list(range(2016, 2026)))
        self.assertEqual(self.manifest["through"], 2025)
        self.assertEqual(len(self.payloads), 1721)
        records = self.manifest["yearlyVerification"]
        self.assertTrue(all(record["areaCount"] == 1719 for record in records))
        self.assertEqual([record["zeroAreaCount"] for record in records], [2, 1] + [0] * 8)
        self.assertTrue(all(not any(record["missingCount"].values()) for record in records))
        self.assertEqual(records[-1]["archiveSource"], "https://www.soumu.go.jp/main_content/001077119.xlsx")
        assessments.verify_flat(assessments.DATA / "published" / assessments.DATASET, self.manifest, self.payloads)

    def test_matches_workbook_totals_and_population(self):
        expected = {
            "27100": ("大阪市", 106218914, 23441573731, 9693350311, 220691),
            "27140": ("堺市", 64956158, 4561811796, 1613006221, 70229),
            "13100": ("特別区", 316753446, 162186965401, 59558265377, 512029),
        }
        for code, (name, area, assessed, taxable, rounded_average) in expected.items():
            with self.subTest(code=code):
                self.assertEqual(self.annual(code)[-1], {
                    "year": 2025, "areaName": name, "areaM2": area,
                    "assessedThousandYen": assessed, "taxableThousandYen": taxable,
                })
                self.assertEqual(round(assessed * 1000 / area), rounded_average)
        self.assertEqual(self.annual("01100")[-1]["areaName"], "札幌市")
        self.assertNotIn("13101", self.payloads)
        self.assertNotIn("27144", self.payloads)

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

    def test_fetch_does_not_publish_unverified_workbook_and_skips_existing_archive(self):
        content = b"example workbook"
        entry = {
            "archive": "example.xlsx", "archiveSource": "https://www.soumu.go.jp/main_content/example.xlsx",
            "archiveBytes": len(content), "archiveSha256": sha256(content).hexdigest(),
        }
        with TemporaryDirectory() as directory:
            raw = Path(directory)
            with patch.object(assessments, "source_entries", return_value=[entry]), patch.object(assessments, "sleep"):
                with patch.object(assessments, "build_opener") as build:
                    build.return_value.open.return_value = BytesIO(b"x" * len(content))
                    with self.assertRaisesRegex(ValueError, "SHA-256"):
                        assessments.fetch_archives(raw)
                    self.assertEqual(list(raw.iterdir()), [])
                with patch.object(assessments, "build_opener") as build:
                    build.return_value.open.return_value = BytesIO(content)
                    assessments.fetch_archives(raw)
                    assessments.fetch_archives(raw)
                    self.assertEqual(build.return_value.open.call_count, 1)
                self.assertEqual((raw / entry["archive"]).read_bytes(), content)
