from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_prefecture_land_price_survey as survey
from test_pinned_resident_registry import registry_after_correction, restore_current_bytes_with_changed_locator


class PrefectureLandPriceSurvey(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index, cls.payloads = survey.build_release()
        cls.prefectures = {code: json.loads(raw) for code, raw in cls.payloads.items()}

    def test_all_retained_prefectures_reproduce_the_source_totals(self):
        survey.verify_flat(survey.PUBLISHED, self.index, self.payloads)
        self.assertEqual(self.index["counts"], {
            "pointCount": 21041, "publishedAreaCount": 1888, "forestPointCount": 415, "sourcePointCount": 21456,
        })
        self.assertEqual(self.index["asOf"], "2026-07-01")
        self.assertEqual(len(self.payloads), 47)
        counts = Counter()
        municipalities = set()
        for code, prefecture in self.prefectures.items():
            self.assertEqual(prefecture["areaCode"], code)
            for municipality, uses in prefecture["rows"].items():
                self.assertEqual(municipality[:2] + "000", code)
                self.assertNotIn(municipality, municipalities)
                municipalities.add(municipality)
                counts.update({use: summary["pointCount"] for use, summary in uses.items()})
        self.assertEqual(len(municipalities), 1888)
        self.assertEqual(counts, {"000": 14707, "003": 145, "005": 5301, "009": 888})
        self.assertEqual(self.index["sha256"], {code: sha256(raw).hexdigest() for code, raw in self.payloads.items()})

    def test_regional_medians_agree_with_independent_dbf_values(self):
        for code, count, value in (("01304", 2, 3800), ("07548", 2, 3335), ("47382", 2, 8200), ("27144", 10, 164500)):
            with self.subTest(code=code):
                rows = self.prefectures[code[:2] + "000"]["rows"]
                self.assertEqual(rows[code]["000"], {"pointCount": count, "medianYenPerM2": value})
                self.assertNotIn("020", rows[code])
        self.assertNotIn("005", self.prefectures["01000"]["rows"]["01304"])

    def test_does_not_round_a_half_yen_or_fill_a_missing_use(self):
        def point(code, use, number, price):
            return {"properties": {"L02_020": code, "L02_001": use, "L02_002": number, "L02_005": 2026,
                                   "L02_006": price, "L02_099": price}}
        rows, forest, total = survey.summarize_points(
            [point("01304", "000", "001", 1), point("01304", "000", "002", 2), point("01900", "020", "001", 100)],
            2026, {"01304"}, {"01000"})
        self.assertEqual(rows, {"01304": {"000": {"pointCount": 2, "medianYenPerM2": 1.5}}})
        self.assertEqual((forest, total), (1, 3))
        self.assertIs(type(survey.median_price([1, 3])), int)

    def test_rejects_duplicate_nonpositive_and_unknown_points(self):
        point = {"L02_020": "01304", "L02_001": "000", "L02_002": "001", "L02_005": 2026,
                 "L02_006": 500, "L02_099": 500}
        for invalid, error in ((point, "Duplicate"), ({**point, "L02_006": 0}, "point or price"),
                               ({**point, "L02_020": "01999"}, "geography"),
                               ({**point, "L02_001": "020"}, "forest code")):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                survey.summarize_points([{"properties": p} for p in (point, invalid)], 2026, {"01304"}, {"01000"})

    def test_same_year_correction_does_not_change_the_retained_L02_release(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            _, revision = registry_after_correction(root, {2026})[2026]
            index, payloads = survey.build_release(survey.RAW, root)
            self.assertEqual(index, self.index)
            self.assertEqual(payloads, self.payloads)
            (revision / "manifest.json").unlink()
            with self.assertRaisesRegex(ValueError, "2026: pinned resident registry edition .* is missing"):
                survey.build_release(survey.RAW, root)

    def test_download_locator_change_preserves_approved_registry_provenance(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            _, revision = registry_after_correction(root, {2026})[2026]
            restore_current_bytes_with_changed_locator(root, revision)
            self.assertEqual(survey.build_release(survey.RAW, root), (self.index, self.payloads))

    def test_rejects_an_incorrect_archive_digest(self):
        with TemporaryDirectory() as tmp:
            raw = Path(tmp)
            manifest = json.loads((survey.RAW / "manifest.json").read_bytes())
            archive = raw / manifest["asOf"] / manifest["file"]
            archive.parent.mkdir()
            shutil.copyfile(survey.RAW / manifest["asOf"] / manifest["file"], archive)
            manifest["archiveSha256"] = manifest["archiveSha256"][:-1] + "0"
            (raw / "manifest.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                survey.reviewed_source(raw)
