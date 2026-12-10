from collections import Counter
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_urban_district_plans as plans


class UrbanDistrictPlans(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index, cls.payloads = plans.build_release()
        cls.areas = {code: json.loads(payload) for code, payload in cls.payloads.items()}
        cls.records, cls.prefectures, cls.names, _ = plans.read_geography(plans.REGISTRY, plans.AS_OF)
        _, cls.source_rows = plans.read_edition(plans.RAW)
        _, cls.totals = plans.read_totals(cls.source_rows, cls.prefectures)

    def test_entire_retained_publication_and_national_control_totals(self):
        plans.verify_flat(plans.PUBLISHED, self.index, self.payloads)
        self.assertEqual(self.index["counts"], {
            "cityCount": 828, "districtCount": 9023, "areaHa": 185821.6, "districtImprovementAreaHa": 168084.3,
            "redevelopmentPromotionAreaHa": 3573.1, "publishedAreaCount": 850, "jointDistrictCount": 5,
        })
        self.assertEqual(len(self.index["prefectureCounts"]), 47)
        self.assertNotIn("00000", self.areas)
        self.assertEqual(sum(p["districtCount"] for p in self.index["prefectureCounts"].values()), 9023)
        self.assertEqual(sum((Decimal(str(p["areaHa"])) for p in self.index["prefectureCounts"].values())),
                         Decimal("185821.6"))
        self.assertEqual(self.index["sha256"], {code: sha256(data).hexdigest() for code, data in self.payloads.items()})

    def test_manifest_uses_integers_for_whole_areas_and_keeps_the_fractional_areas(self):
        manifest = json.loads((plans.PUBLISHED / "current.json").read_bytes())
        hokkaido = manifest["prefectureCounts"]["01000"]
        self.assertEqual(hokkaido["redevelopmentPromotionAreaHa"], 134)
        self.assertIs(type(hokkaido["redevelopmentPromotionAreaHa"]), int)
        self.assertEqual(hokkaido["areaHa"], 10468.4)
        for totals in (manifest["counts"], *manifest["prefectureCounts"].values()):
            for field in plans.AREA_FIELDS:
                value = totals[field]
                if value == int(value):
                    self.assertIs(type(value), int, field)

    def test_every_detail_preserves_the_source_and_joint_rows_are_counted_once(self):
        locations = Counter()
        for code, area in self.areas.items():
            self.assertEqual(area["areaCode"], code)
            for row in area["rows"]:
                number = row["sourceRow"]
                source = self.source_rows[number - 1]
                for field, column in (("name", 8), ("areaHa", 10), ("goal", 13), ("decisionDateText", 17),
                                      ("buildingMatters", 16)):
                    self.assertEqual(row[field], source[column] if source[column] is not None else "")
                if "areaCodes" in row:
                    self.assertIn(code, row["areaCodes"])
                    self.assertEqual(row["sourceCity"], source[6])
                locations[number] += 1
        self.assertEqual(list(sorted(locations)), list(range(68, 9091)))
        self.assertEqual(sum(locations.values()), 9030)
        self.assertEqual([locations[n] for n in range(3480, 3485)], [2, 3, 2, 2, 3])

    def test_toyosu_designated_city_scope_and_town_aliases(self):
        self.assertEqual([len(self.areas[code]["rows"]) for code in ("13108", "27100", "27140", "27341")],
                         [15, 47, 19, 1])
        self.assertNotIn("27106", self.areas)
        self.assertNotIn("27144", self.areas)
        toyosu = next(row for row in self.areas["13108"]["rows"] if row["sourceRow"] == 3050)
        self.assertEqual((toyosu["name"], toyosu["areaHa"], toyosu["decisionDateText"]),
                         ("豊洲地区", 102.2, "H5.7.19/H30.6.18"))
        self.assertEqual(self.areas["40344"]["areaName"], "糟屋郡須惠町")
        self.assertEqual([row["sourceRow"] for row in self.areas["40344"]["rows"]], [8615])
        self.assertEqual(self.areas["27341"]["areaName"], "泉北郡忠岡町")

    def test_preserves_blank_goal_zero_area_and_nonstandard_date(self):
        rows = {row["sourceRow"]: row for area in self.areas.values() for row in area["rows"]}
        self.assertEqual(rows[6115]["goal"], "")
        self.assertEqual(rows[923]["areaHa"], 0)
        self.assertEqual(rows[916]["decisionDateText"], "H10.9.22/H6.7.1")
        self.assertEqual(rows[2083]["decisionDateText"], "R2.3.27/0")
        self.assertEqual(sum(row[9] is None for row in self.source_rows[67:]), 692)

    def test_refuses_missing_area_and_details_that_disagree_with_the_official_subtotal(self):
        for value, error in ((None, "Invalid or missing area"), (16.5, "北海道.*official totals")):
            with self.subTest(value=value):
                rows = self.source_rows.copy()
                row = list(rows[67])
                row[10] = value
                rows[67] = tuple(row)
                with self.assertRaisesRegex(ValueError, error):
                    plans.read_details(rows, self.records, self.names, self.totals)

    def test_refuses_an_ambiguous_municipality_and_unlisted_joint_name(self):
        alias = ("大阪府", "忠岡町")
        names = {**self.names, alias: ["27342"]}
        short_names = plans.county_short_names(self.records)
        with self.assertRaisesRegex(ValueError, "ambiguous municipality"):
            plans.area_codes(*alias, 6706, self.records, names, short_names)
        with self.assertRaisesRegex(ValueError, "Unmatched or ambiguous municipality"):
            plans.area_codes("東京都", "品川区・新宿区", 3480, self.records, self.names, short_names)

    def test_refuses_source_bytes_that_disagree_with_the_pinned_manifest(self):
        with TemporaryDirectory() as tmp:
            raw = Path(tmp)
            entry = json.loads((plans.RAW / "manifest.json").read_bytes())
            copyfile(plans.RAW / "manifest.json", raw / "manifest.json")
            workbook = raw / entry["file"]
            copyfile(plans.RAW / entry["file"], workbook)
            with workbook.open("r+b") as archive:
                archive.write(b"x")
            with self.assertRaisesRegex(ValueError, "SHA-256 differs"):
                plans.read_edition(raw)
