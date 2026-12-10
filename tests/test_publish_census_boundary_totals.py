import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_census_boundary_totals as census
from publish_retail_rent import verify_flat


class CensusBoundaryTotalsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest, cls.payloads = census.build_release(census.RAW)
        cls.areas = {code: json.loads(raw) for code, raw in cls.payloads.items()}

    def test_published_shards_and_coverage(self):
        verify_flat(census.PUBLISHED, self.manifest, self.payloads)
        self.assertEqual(set(self.areas), census.PREFECTURES | {census.NATIONAL})
        self.assertEqual(self.manifest["counts"], {
            "allRegions": 1961, "municipalAndWards": 1913, "prefectures": 47, "national": 1,
        })
        for code, shard in self.areas.items():
            self.assertEqual(shard["areaCode"], code)
            self.assertTrue(all(key.startswith(code[:2]) for key in shard["rows"]))
            self.assertNotIn("9", {row[0] for row in shard["rows"].values()})
        self.assertEqual(set(self.areas["00000"]["rows"]), {"00000"})
        self.assertEqual(sum(len(shard["rows"]) for shard in self.areas.values()), 1961)
        self.assertLess(max(map(len, self.payloads.values())), 512 * 1024)

    def test_comparison_uses_current_wards_and_retains_the_official_missing_marker(self):
        shizuoka = self.areas["22000"]["rows"]
        self.assertNotIn("22135", shizuoka)
        self.assertEqual(shizuoka["22138"], ["0", "浜松市中央区", 591034, 607937, -16903, -278039,
                                           264399, 254516, 9883, 388306])
        self.assertEqual(self.areas["07000"]["rows"]["07546"], ["3", "双葉町", 211, "-", 211, "-",
                                                                    160, "-", 160, "-"])
        self.assertEqual(self.areas["14000"]["rows"]["14150"][2:4], [718908, 725489])
        self.assertEqual(self.manifest["changePercentScale"], 100000)

    def test_rejects_inconsistent_changes_and_archive_checksum(self):
        with self.assertRaisesRegex(ValueError, "change rate"):
            census.check_comparison("22138", 591034, 607937, -16903, -280000)
        with self.assertRaisesRegex(ValueError, "without a published base count"):
            census.check_comparison("07546", 211, "-", 211, 0)
        with TemporaryDirectory() as path:
            raw_dir = Path(path)
            source, body = census.read_source(census.RAW)
            (raw_dir / source["file"]).write_bytes(b"?" + body[1:])
            (raw_dir / "manifest.json").write_text(json.dumps(source), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                census.read_source(raw_dir)
