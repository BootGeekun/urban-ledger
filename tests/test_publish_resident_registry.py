import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_resident_registry as registry


class ResidentRegistryPublicationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = registry.DATA / "raw" / registry.DATASET
        cls.manifest, cls.payloads, cls.catalog = registry.build_release(cls.raw)

    def rows(self, code):
        payload = self.payloads[code]
        self.assertEqual(hashlib.sha256(payload).hexdigest(), self.manifest["sha256"][code])
        area = json.loads(payload)
        self.assertEqual(area["areaCode"], code)
        return {row["year"]: row for row in area["annual"]}

    def test_source_totals_and_tokyo_sum_cover_nationwide_areas(self):
        self.assertEqual(self.manifest["years"], list(range(2014, 2027)))
        verification = self.manifest["yearlyVerification"]
        self.assertEqual(sum(edition["officialAreaCount"] for edition in verification), 29615)
        self.assertEqual(sum(edition["unpublishedAreaCount"] for edition in verification), 7)
        self.assertEqual(verification[-1]["referenceDate"], "2026-01-01")
        self.assertNotIn("retrievedAt", verification[-1])
        samples = {
            "00000": (123767642, 61747140, "official"), "27000": (8775326, 4618574, "official"),
            "13100": (9796723, 5600989, "sum"), "27127": (143711, 91702, "official"),
            "27144": (134676, 66034, "official"), "01695": (0, 0, "official"),
        }
        for code, expected in samples.items():
            with self.subTest(code=code):
                row = self.rows(code)[2026]
                self.assertEqual((row["population"], row["households"], row["sourceKind"]), expected)
        wards = [self.rows(code)[2026] for code in registry.TOKYO_WARD_CODES]
        self.assertEqual(tuple(sum(row[key] for row in wards) for key in ("population", "households")), samples["13100"][:2])

    def test_catalog_preserves_latest_source_label_and_historical_coverage(self):
        self.assertEqual(hashlib.sha256(self.catalog).hexdigest(), self.manifest["catalog"]["sha256"])
        entries = {area["areaCode"]: area for area in json.loads(self.catalog)["areas"]}
        self.assertEqual(entries.keys(), self.payloads.keys())
        self.assertEqual(entries["22137"], {
            "areaCode": "22137", "areaName": "浜松市天竜区（再編前）", "prefectureName": "静岡県",
            "geographyType": "designated_city_ward", "firstYear": 2014, "lastYear": 2024,
        })
        self.assertEqual(entries["22140"]["firstYear"], 2024)
        self.assertEqual(entries["22140"]["areaName"], "浜松市天竜区")
        self.assertTrue({"county", "islands"}.issubset({area["geographyType"] for area in entries.values()}))
        old = self.rows("22137")[2024]
        self.assertEqual((old["population"], old["households"], old["sourceMarker"]), (None, None, "***"))
        self.assertEqual(min(self.rows("22140")), 2024)

    def test_current_stock_columns_and_reported_total_are_verified_in_the_original_2026_book(self):
        entry = json.loads((self.raw / "manifest.json").read_bytes())["files"][-1]
        rows = registry.xlsx_rows(registry.read_source(self.raw, entry, 2026), entry)
        total = rows[registry.check_headers(rows, entry, 2026)]
        self.assertNotEqual(total[3] + total[4], total[5])
        self.assertEqual(self.rows("00000")[2026]["population"], total[5])
        rows[2] = (*rows[2][:3], "2025年", *rows[2][4:])
        with self.assertRaisesRegex(ValueError, "stock or prior-year"):
            registry.check_headers(rows, entry, 2026)

    def test_incomplete_or_corrupted_original_is_rejected(self):
        entry = json.loads((self.raw / "manifest.json").read_bytes())["files"][0]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, "Missing source workbook.*juki2014.xls"):
                registry.read_source(root, entry, 2014)
            (root / entry["file"]).write_bytes(b"x" * entry["size_bytes"])
            with self.assertRaisesRegex(ValueError, "size or SHA-256 differs"):
                registry.read_source(root, entry, 2014)


if __name__ == "__main__":
    unittest.main()
