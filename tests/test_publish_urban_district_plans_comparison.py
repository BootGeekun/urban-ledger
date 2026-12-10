from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_urban_district_plans as plans
import publish_urban_district_plans_comparison as comparison


class UrbanDistrictPlansComparison(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest, cls.payloads = comparison.build_release()
        cls.areas = {code: json.loads(data) for code, data in cls.payloads.items()}

    def test_regeneration_leaves_the_current_dataset_and_version_unchanged(self):
        plans.verify_flat(comparison.PUBLISHED, self.manifest, self.payloads)
        current, payloads = plans.build_release()
        plans.verify_flat(plans.PUBLISHED, current, payloads)
        self.assertEqual(self.manifest["districtPlansVersion"], current["version"])
        self.assertEqual(current["version"], "329a46058861ab5f22e18af1635dc7a40bca97fe710ef379fdf17d664484a4ec")
        self.assertEqual(self.manifest["sha256"],
                         {code: sha256(data).hexdigest() for code, data in self.payloads.items()})
        self.assertEqual(self.manifest["counts"], {
            "previousDistrictCount": 9028, "districtCount": 9023, "matchedDistrictCount": 9023,
            "changedDistrictCount": 363, "previousOnlyDistrictCount": 5, "currentOnlyDistrictCount": 0,
            "previousDetailsMissingCount": 166, "publishedAreaCount": 210,
        })

    def test_old_empty_fields_are_distinct_from_a_populated_zero_area(self):
        row, = self.areas["27100"]["rows"]
        self.assertEqual(row, {"sourceRow": 6563, "previous": {"sourceRow": 6566, "detailsMissing": True,
            "fields": {"areaHa": 0, "goal": "", "decisionDateText": "", "buildingMatters": ""}}})
        row, = self.areas["40216"]["rows"]
        self.assertEqual((row["sourceRow"], row["previous"]["sourceRow"]), (8577, 8581))
        self.assertTrue(row["previous"]["detailsMissing"])
        self.assertNotIn(8561, [row["sourceRow"] for row in self.areas["40216"]["rows"]])
        self.assertNotIn(8571, [row["sourceRow"] for row in self.areas["40216"]["rows"]])
        akita = next(row["previous"] for row in self.areas["05201"]["rows"] if row["sourceRow"] == 923)
        self.assertEqual(akita["fields"]["areaHa"], 1.1)
        self.assertNotIn("detailsMissing", akita)
        self.assertNotIn("27140", self.areas)

    def test_preserves_the_old_only_name_and_distinct_same_name_record(self):
        shinjuku = self.areas["13104"]
        old, = shinjuku["previousOnly"]
        self.assertEqual((old["sourceRow"], old["name"], old["areaHa"]), (3007, "若葉地区※令和7年3月6日廃止", 5.6))
        exact_match = next(row["previous"] for row in shinjuku["rows"] if row["sourceRow"] == 3004)
        self.assertEqual(exact_match["sourceRow"], 3031)
        self.assertIsNone(self.manifest["previousEdition"]["correctedOn"])
        self.assertEqual(self.manifest["previousEdition"]["asOf"], "2024-03-31")
        self.assertEqual(self.manifest["previousEdition"]["archiveBytes"], 3184640)

    def test_old_only_records_are_available_even_without_any_changed_current_rows(self):
        preserved = {row["sourceRow"] for area in self.areas.values() for row in area["previousOnly"]}
        self.assertEqual(preserved, {514, 2694, 3007, 7962, 8674})
        self.assertTrue(any(area["previousOnly"] and not area["rows"] for area in self.areas.values()))

    def test_raw_text_and_shared_area_membership_both_define_the_match(self):
        kind = ("東京都", "江東区・品川区", "ある地区")
        original = (*kind, ("13108", "13109"))
        altered_scope = (*kind, ("13108",))
        altered_name = ("東京都", "江東区・品川区", "ある地区 ", ("13108", "13109"))
        old = {"sourceRow": 1, "name": "ある地区"}
        for current_key in (altered_scope, altered_name):
            with self.subTest(current_key=current_key):
                areas, counts = comparison.compare({original: old}, {current_key: {"sourceRow": 2}}, [])
                self.assertEqual(counts["matchedDistrictCount"], 0)
                self.assertEqual(counts["currentOnlyDistrictCount"], 1)
                self.assertEqual(areas["13108"], {"rows": [], "previousOnly": [old]})
