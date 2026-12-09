import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_housing_rent as housing
from extract_housing_rent_2013_geographies import read_geography_archive


class HousingRentPublicationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = housing.DATA / "raw" / housing.DATASET
        cls.manifest, cls.payloads = housing.build_release(cls.archive)

    def test_area_and_edition_coverage_with_original_codes(self):
        self.assertEqual(self.manifest["years"], [2013, 2018, 2023])
        self.assertEqual(self.manifest["unit"], "円/月・1住戸")
        self.assertEqual(len(self.payloads), 1039)
        self.assertEqual([v["areaCount"] for v in self.manifest["yearlyVerification"]], [1036, 1039, 1039])
        self.assertEqual([v["markerCounts"] for v in self.manifest["yearlyVerification"]],
                         [{"-": 6324}, {"-": 5384}, {"-": 5754}])
        self.assertEqual([v["meanColumn"] for v in self.manifest["yearlyVerification"]], ["AF", "AG", "AA"])
        for area_code, expected in {"00000": "a", "27000": "a", "27100": "1", "27144": "0", "28221": "2"}.items():
            with self.subTest(area_code=area_code):
                data = json.loads(self.payloads[area_code])
                self.assertEqual(data["areaCode"], area_code)
                self.assertEqual([row["areaTypeCode"] for row in data["annual"]], [expected] * 3)
        self.assertEqual([row["areaName"] for row in json.loads(self.payloads["28221"])["annual"]],
                         ["篠山市", "篠山市", "丹波篠山市"])

    def test_published_official_mean_for_either_year_matches_original(self):
        for area_code, expected in {"27127": [77227, 76242, 79427], "27144": [54211, 53009, 59262],
                                    "14103": [83391, 83797, 93718], "00000": [58869, 59954, 63934],
                                    "01000": [45579, 46536, 48635], "27000": [59571, 60316, 64906]}.items():
            with self.subTest(area_code=area_code):
                blob = self.payloads[area_code]
                self.assertEqual(hashlib.sha256(blob).hexdigest(), self.manifest["sha256"][area_code])
                annual = json.loads(blob)["annual"]
                self.assertEqual([row["values"]["0"]["2"] for row in annual], expected)
                for row in annual:
                    self.assertEqual(sum(map(len, row["values"].values())), 36)
                    self.assertEqual(set(row["values"]["5"]), {"0"})

    def test_legacy_excludes_unpublished_geographies_and_keeps_source_names(self):
        lacking_2013 = {code for code, content in self.payloads.items()
                        if json.loads(content)["annual"][0]["year"] != 2013}
        self.assertEqual(lacking_2013, {"03216", "04216", "40231"})
        sakai = json.loads(self.payloads["27144"])["annual"][0]
        self.assertEqual((sakai["areaName"], sakai["sourceAreaIdentifier"]), ("西区", "2714456"))
        old_city = json.loads(self.payloads["04203"])["annual"][0]
        self.assertEqual(old_city["areaName"], "塩竃市")

    def test_legacy_provenance_distinguishes_all_official_geographies(self):
        edition = self.manifest["yearlyVerification"][0]
        self.assertEqual(edition["archiveCount"], 95)
        self.assertEqual(edition["majorCityComparisonCount"], 21)
        self.assertEqual((edition["publishedValueCount"], edition["zeroValueCount"], edition["blankValueCount"]),
                         (30972, 0, 0))
        self.assertEqual(edition["surveyDate"], "2013-10-01")
        self.assertEqual(edition["source"], "https://www.stat.go.jp/data/jyutaku/2013/tyousake.html")
        self.assertNotIn("viewTableNumber", edition)
        default = edition["defaultAreaSource"]
        self.assertEqual((default["source"], default["tableNumber"], default["viewTableNumber"]),
                         ("https://www.e-stat.go.jp/dbview?sid=0003105143", "84", "203-1-2"))
        sources = edition["areaSources"]
        self.assertEqual(set(sources), {f"{p:02d}000" for p in range(48)})
        for code, number, file_id in (("00000", "113", "000028504577"), ("01000", "96", "000028109980"),
                                      ("27000", "96", "000028111167")):
            with self.subTest(code=code):
                self.assertEqual(sources[code]["tableNumber"], number)
                self.assertEqual(sources[code]["source"], f"https://www.e-stat.go.jp/stat-search/files?stat_infid={file_id}")
                self.assertEqual(sources[code]["archiveSource"],
                                 f"https://www.e-stat.go.jp/stat-search/file-download?statInfId={file_id}&fileKind=0")
                row = json.loads(self.payloads[code])["annual"][0]
                self.assertEqual(row["sourceAreaIdentifier"], code + ("00" if code == "00000" else "24"))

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

    def test_invalid_legacy_inputs_leave_prior_publication_in_place(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw, out = root / "raw", root / "out"
            legacy_dir = raw / "2013"
            legacy_dir.mkdir(parents=True)
            out.mkdir()
            (raw / "manifest.json").write_bytes((self.archive / "manifest.json").read_bytes())
            pointer = out / "current.json"
            pointer.write_bytes(b"{}\n")
            actual_manifest = (self.archive / "2013/manifest.json").read_bytes()
            for legacy_manifest, failure in ((b"{}", "SHA-256 differs"), (actual_manifest, "Missing source workbook")):
                (legacy_dir / "manifest.json").write_bytes(legacy_manifest)
                stderr = io.StringIO()
                with (patch.object(sys, "argv", ["publish_housing_rent.py", "--raw", str(raw), "--output", str(out)]),
                      contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as outcome):
                    housing.main()
                self.assertEqual(outcome.exception.code, 1)
                self.assertIn(failure, stderr.getvalue())
                self.assertEqual({path.name for path in out.iterdir()}, {"current.json"})
                self.assertEqual(pointer.read_bytes(), b"{}\n")

    def test_aggregate_extractor_rejects_the_wrong_table_or_prefecture(self):
        raw = self.archive / "2013-geographies"
        entries = {item["areaCode"]: item for item in json.loads((raw / "manifest.json").read_bytes())["archives"]}
        national, hokkaido, osaka = (entries[code] for code in ("00000", "01000", "27000"))
        for expected, replacement, failure in ((national, hokkaido, "expected only worksheet A203"),
                                               (osaka, hokkaido, "original aggregate code or geographic caption")):
            with self.subTest(code=expected["areaCode"]), tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                data = (raw / replacement["archive"]).read_bytes()
                (path / expected["archive"]).write_bytes(data)
                pinned = {**expected, "archiveBytes": len(data), "archiveSha256": hashlib.sha256(data).hexdigest()}
                with self.assertRaisesRegex(ValueError, failure):
                    read_geography_archive(path, pinned, expected["areaName"])


if __name__ == "__main__":
    unittest.main()
