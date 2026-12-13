from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_property_tax_receipts as receipts


class PropertyTaxReceiptsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = receipts.DATA / "raw" / receipts.DATASET
        cls.sources = receipts.source_entries(cls.raw)
        cls.manifest, cls.payloads = receipts.build_release(cls.raw, cls.sources)

    def annual(self, code):
        return {row["year"]: row for row in json.loads(self.payloads[code])["annual"]}

    def test_archive_formats_and_flat_release(self):
        through = self.sources[-1]["year"]
        self.assertGreaterEqual(through, 2025)
        self.assertEqual(self.manifest["years"], list(range(2015, through + 1)))
        self.assertEqual(self.manifest["through"], through)
        self.assertEqual(self.manifest["unit"], "千円")
        self.assertGreaterEqual(len(self.payloads), 1744)
        verification = self.manifest["yearlyVerification"]
        for release in verification:
            self.assertEqual((release["areaCount"], release["municipalityCount"], release["nonApplicableWardCount"]),
                             (1742, 1718, 23))
            self.assertEqual([part["tableNumber"] for part in release["parts"]], ["06", "06", "52"])
            if release["year"] <= 2025:
                kind = "xlsx" if release["year"] == 2025 else "csv"
                self.assertEqual([part["format"] for part in release["parts"]], [kind] * 3)
        receipts.verify_flat(receipts.DATA / "published" / receipts.DATASET, self.manifest, self.payloads)

    def test_municipal_values_match_legacy_csv_and_xlsx(self):
        sakai = self.annual("27140")
        for year, levied, received, planning in (
                (2015, 54538440, 54089505, 10065802),
                (2024, 60855229, 60642226, 11395708),
                (2025, 61455734, 61258029, 11633769)):
            with self.subTest(year=year):
                row = sakai[year]
                self.assertEqual(row["propertyTax"]["total"], {
                    "leviedThousandYen": levied, "receivedThousandYen": received,
                })
                self.assertEqual(row["cityPlanningTax"]["total"]["receivedThousandYen"], planning)
        self.assertEqual([sakai[2025]["propertyTax"][key]["receivedThousandYen"]
                          for key in ("land", "buildings", "depreciableAssets")], [24147902, 25885634, 11224493])
        # A reported depreciable asset receipt can exceed that subgroup's assessed amount.
        depreciation = sakai[2024]["propertyTax"]["depreciableAssets"]
        self.assertGreater(depreciation["receivedThousandYen"], depreciation["leviedThousandYen"])
        self.assertEqual(self.annual("27100")[2025]["propertyTax"]["total"]["receivedThousandYen"], 348595430)

    def test_distinguishes_tokyo_metropolitan_revenue_from_ward_placeholders(self):
        ward = self.annual("13101")[2025]
        self.assertEqual(ward, {
            "year": 2025, "areaName": "千代田区", "status": "tokyoMetropolitanTax",
            "propertyTax": None, "cityPlanningTax": None,
        })
        total = self.annual("13100")[2025]
        self.assertEqual((total["status"], total["areaName"]),
                         ("tokyoMetropolitanTaxTotal", "東京都課税分（主に23区）"))
        self.assertEqual(total["propertyTax"]["total"]["receivedThousandYen"], 1513853031)
        self.assertEqual(total["cityPlanningTax"]["total"]["receivedThousandYen"], 296260026)
        self.assertNotIn("13000", self.payloads)

    def test_preserves_zeros_and_original_year_codes(self):
        row = self.annual("01409")[2025]
        self.assertEqual(row["cityPlanningTax"]["total"],
                         {"leviedThousandYen": 0, "receivedThousandYen": 0})
        self.assertEqual(self.annual("01100")[2015]["areaName"], "札幌市")
        self.assertEqual(list(self.annual("04423")), [2015])
        self.assertEqual([year for year in self.annual("04216") if year <= 2025], list(range(2016, 2026)))
        self.assertNotIn("27144", self.payloads)

    def test_group_validation_preserves_missing_and_rejects_inconsistent_totals(self):
        totals = {"total": "10", "land": "11"}
        blank_value = receipts.amount("")
        self.assertIsNone(blank_value)
        values = {
            "10": {"leviedThousandYen": 100, "receivedThousandYen": 90},
            "11": {"leviedThousandYen": blank_value, "receivedThousandYen": 90},
        }
        self.assertIsNone(receipts.tax_group(values, totals, "test")["land"]["leviedThousandYen"])
        values["11"]["receivedThousandYen"] = 91
        with self.assertRaisesRegex(ValueError, "differs from its breakdown"):
            receipts.tax_group(values, totals, "test")
        with self.assertRaisesRegex(ValueError, "check digit"):
            receipts.authority_code("011003")

    def test_fetch_preserves_download_bytes_and_rejects_mismatch_before_writing(self):
        data = b"sample CSV workbook"
        entry = {
            "archive": "sample.csv.gz", "archiveSource": "https://www.e-stat.go.jp/stat-search/sample",
            "format": "csv", "sourceBytes": len(data), "sourceSha256": sha256(data).hexdigest(),
        }
        sources = [{"year": 2024, "parts": [entry]}]
        with TemporaryDirectory() as directory, patch.object(receipts, "sleep"):
            root = Path(directory)
            with patch.object(receipts, "build_opener") as build:
                build.return_value.open.return_value = BytesIO(b"x" * len(data))
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    receipts.fetch_archives(root, sources)
            self.assertEqual(list(root.iterdir()), [])
            with patch.object(receipts, "build_opener") as build:
                build.return_value.open.return_value = BytesIO(data)
                receipts.fetch_archives(root, sources)
                receipts.fetch_archives(root, sources)
                self.assertEqual(build.return_value.open.call_count, 1)
            self.assertEqual(receipts.archived_source(root / entry["archive"], entry), data)
