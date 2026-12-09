import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_housing_rent as housing


class HousingRentPublicationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = housing.DATA / "raw" / housing.DATASET
        cls.manifest, cls.payloads = housing.build_release(cls.archive)

    def test_area_and_edition_coverage_with_original_codes(self):
        self.assertEqual(self.manifest["years"], [2018, 2023])
        self.assertEqual(self.manifest["unit"], "円/月・1住戸")
        self.assertEqual(len(self.payloads), 1039)
        self.assertEqual([v["areaCount"] for v in self.manifest["yearlyVerification"]], [1039, 1039])
        self.assertEqual([v["markerCounts"] for v in self.manifest["yearlyVerification"]], [{"-": 5384}, {"-": 5754}])
        self.assertEqual([v["meanColumn"] for v in self.manifest["yearlyVerification"]], ["AG", "AA"])
        for area_code, expected in {"00000": "a", "27000": "a", "27100": "1", "27144": "0", "28221": "2"}.items():
            with self.subTest(area_code=area_code):
                data = json.loads(self.payloads[area_code])
                self.assertEqual(data["areaCode"], area_code)
                self.assertEqual([row["areaTypeCode"] for row in data["annual"]], [expected, expected])
        self.assertEqual([row["areaName"] for row in json.loads(self.payloads["28221"])["annual"]],
                         ["篠山市", "丹波篠山市"])

    def test_published_official_mean_for_either_year_matches_original(self):
        for area_code, expected in {"27127": [76242, 79427], "27144": [53009, 59262],
                                    "14103": [83797, 93718], "00000": [59954, 63934]}.items():
            with self.subTest(area_code=area_code):
                blob = self.payloads[area_code]
                self.assertEqual(hashlib.sha256(blob).hexdigest(), self.manifest["sha256"][area_code])
                annual = json.loads(blob)["annual"]
                self.assertEqual([row["values"]["0"]["2"] for row in annual], expected)
                for row in annual:
                    self.assertEqual(sum(map(len, row["values"].values())), 36)
                    self.assertEqual(set(row["values"]["5"]), {"0"})

    def test_zero_and_publication_marker_and_blank_remain_distinguishable(self):
        self.assertEqual([housing.mean_value(value) for value in (0, "-", None)], [0, "-", None])
        with self.assertRaisesRegex(ValueError, "Unexpected rent value"):
            housing.mean_value("0")

    def test_absent_and_changed_workbook_fail_with_source_identity(self):
        preflight = json.loads((self.archive / "manifest.json").read_bytes())["sources"][0]
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory)
            with self.assertRaisesRegex(ValueError, "Missing source workbook.*000031865913"):
                housing.archived_workbook(raw, preflight, housing.LAYOUTS[2018])
            (raw / preflight["archive"]).write_bytes(b"x" * preflight["archiveBytes"])
            with self.assertRaisesRegex(ValueError, "size or SHA-256 differs"):
                housing.archived_workbook(raw, preflight, housing.LAYOUTS[2018])


if __name__ == "__main__":
    unittest.main()
