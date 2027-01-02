from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile
from io import BytesIO

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_population_projections as projections


class PopulationValuesTest(unittest.TestCase):
    def test_age_groups_and_year_kind(self):
        ages = tuple(range(20))
        totals = (3, 75, 112, 27, 85)
        actual = projections.population(2020, 190, ages, "test region", totals)
        forecast = projections.population(2045, 190, ages, "test region", totals)
        self.assertEqual(actual["kind"], "census_base")
        self.assertEqual(forecast["kind"], "projection")
        self.assertEqual(actual["ageGroups"]["20-29"], 9)
        self.assertEqual(sum(actual["ageGroups"][group] for group in ("0-14", "15-64", "65+")), 190)

    def test_invalid_value_or_subtotal_raises(self):
        with self.assertRaisesRegex(ValueError, "match total"):
            projections.population(2020, 21, [1] * 20, "test region", (3, 10, 7, 2, 5))
        with self.assertRaisesRegex(ValueError, "match source subtotals"):
            projections.population(2020, 20, [1] * 20, "test region", (3, 10, 7, 2, 6))

    def test_valid_prefecture_and_municipal_codes(self):
        self.assertEqual(projections.area_code(1000), "01000")
        self.assertEqual(projections.area_code(1101), "01101")
        self.assertEqual(projections.area_code("13101"), "13101")
        for invalid in ("1101", "48001", "020011", 2001.1, True):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                projections.area_code(invalid)

    def test_shared_strings_skip_phonetic_annotation(self):
        archive = BytesIO()
        with ZipFile(archive, "w") as book:
            book.writestr("xl/sharedStrings.xml",
                          f'<sst xmlns="{projections.XLSX[1:-1]}"><si><t>総数</t></si>'
                          '<si><r><t>（再掲）</t></r><r><t>65歳以上</t></r>'
                          '<rPh sb="0" eb="2"><t>サイケイ</t></rPh></si></sst>')
        with ZipFile(archive) as book:
            self.assertEqual(projections.shared_strings(book), ["総数", "（再掲）65歳以上"])


class PopulationPublicationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = projections.verify_published(projections.PUBLISHED, projections.RAW)

    def area(self, code):
        return projections.read_area(projections.PUBLISHED, self.index, code)

    def test_release_counts_and_metadata(self):
        self.assertEqual(self.index["dataset"], "population-projections")
        self.assertEqual((self.index["releaseYear"], self.index["publishedOn"]), (2023, "2023-12-22"))
        self.assertEqual(self.index["years"], list(projections.YEARS))
        self.assertEqual(len(self.index["prefectures"]), 47)
        self.assertEqual(self.index["areaCount"], 1953)
        self.assertEqual(self.area("01000")["series"]["2020"]["population"], 5224614)
        self.assertEqual(self.area("13101")["geographyType"], "special_ward")

    def test_fukuoka_higashi_population_and_older_ages(self):
        series = self.area("40131")["series"]
        self.assertEqual([(series[str(y)]["population"], series[str(y)]["ageGroups"]["20-29"])
                          for y in projections.YEARS], [
            (322503, 42430), (330259, 42167), (337419, 41990), (341566, 42849),
            (342329, 41553), (340201, 38274), (336456, 36152),
        ])
        self.assertEqual(series["2050"]["ageGroups"]["65+"], 103974)
        self.assertEqual(series["2050"]["ageGroups"]["75+"], 62117)
        self.assertEqual(series["2020"]["kind"], "census_base")
        self.assertEqual(series["2025"]["kind"], "projection")

    def test_hamamatsu_uses_new_reference_codes_and_keeps_dated_old_geographies(self):
        old = self.area("22137")
        wards = {code: self.area(code) for code in projections.HAMAMATSU}
        self.assertEqual(old["retiredOn"], "2024-01-01")
        self.assertEqual(old["source"], "national")
        self.assertEqual(old["geographyDate"], "2023-12-01")
        for code, area in wards.items():
            self.assertEqual(area["areaName"], projections.HAMAMATSU[code])
            self.assertEqual(area["source"], "hamamatsu")
            self.assertEqual(area["geographyDate"], "2024-01-01")
        self.assertEqual(wards["22138"]["series"]["2020"]["population"], 607923)
        self.assertEqual(wards["22139"]["series"]["2045"]["population"], 138788)
        self.assertEqual(old["series"], wards["22140"]["series"])

    def test_hamadori_member_codes_do_not_expose_individual_values(self):
        doc = projections.read_prefecture(projections.PUBLISHED, self.index, "07")
        self.assertTrue(doc["areas"].keys().isdisjoint(projections.HAMADORI.keys() | {"07999"}))
        self.assertIsNone(self.area("07204"))
        region = doc["combinedAreas"]["fukushima_hamadori"]
        self.assertEqual(region["sourceCode"], "07999")
        self.assertEqual(region["memberMunicipalities"], projections.HAMADORI)
        self.assertEqual(region["series"]["2020"]["population"], 452508)
        self.assertEqual(region["series"]["2045"]["population"], 331391)

    def test_urban_ledger_986_city_ward_coverage(self):
        path = projections.DATA / "published" / "regional-insights" / "current.json"
        cohort = json.loads(path.read_bytes())
        # Monthly prose updates change the edition, even if the January 2026 city
        # and ward codes are identical. Keep the original edition under test too.
        targets = cohort["areas"].keys()
        digest = sha256("\n".join(sorted(targets)).encode("ascii")).hexdigest()
        if (cohort["version"] != "e85827ee95046b44a798878e3e949b016d6fc8ab2655eb323dbdd3f85df91c96"
                and digest != "2d528c9d854b5d4fcb1ae09d38203c8dfb8dbd17d6086f5c42f1ebc501915413"):
            self.skipTest("The regional insights cohort has since changed")
        codes = set()
        for prefix in self.index["prefectures"]:
            codes.update(projections.read_prefecture(projections.PUBLISHED, self.index, prefix)["areas"])
        self.assertEqual((len(targets), len(targets & codes)), (986, 983))
        self.assertEqual(targets - codes, {"07204", "07209", "07212"})

    def test_raw_hash_and_published_shard_hash_fail_closed(self):
        source = projections.read_source_manifest(projections.RAW)
        source["sourceFiles"]["national"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "SHA-256 differs"):
            projections.checked_paths(projections.RAW, source)
        with TemporaryDirectory() as directory:
            target = Path(directory)
            shard = target / "prefectures" / "40.json"
            shard.parent.mkdir()
            shard.write_bytes((projections.PUBLISHED / "prefectures" / "40.json").read_bytes() + b"\n")
            with self.assertRaisesRegex(ValueError, "shard SHA-256 mismatch"):
                projections.read_prefecture(target, self.index, "40")

    def test_invalid_shard_path_and_manifest_rejected(self):
        manifest = {**self.index, "prefectures": {**self.index["prefectures"]}}
        manifest["prefectures"]["40"] = {**manifest["prefectures"]["40"], "path": "../40.json"}
        with self.assertRaisesRegex(ValueError, "Unexpected IPSS prefecture shard"):
            projections.read_prefecture(projections.PUBLISHED, manifest, "40")
        with TemporaryDirectory() as directory:
            target = Path(directory)
            (target / "current.json").write_bytes(projections.json_bytes({**self.index, "releaseYear": 2028}))
            with self.assertRaisesRegex(ValueError, "Unexpected IPSS publication manifest"):
                projections.read_published_manifest(target)

    @unittest.skipUnless(os.environ.get("IPSS_TEST_REBUILD") == "1", "Enable full XLSX replay with IPSS_TEST_REBUILD=1")
    def test_rebuild_matches_published_bytes(self):
        manifest, payloads = projections.build_release(projections.RAW)
        projections.verify_release(projections.PUBLISHED, manifest, payloads)


if __name__ == "__main__":
    unittest.main()
