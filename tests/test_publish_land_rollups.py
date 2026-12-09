import json
import sys
import unittest
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_land_rollups as rollups


class LandRollupTest(unittest.TestCase):
    def test_catalog_distinguishes_historical_survey_labels_from_directory_names(self):
        rows = [{"year": 2007}]
        codes = ["03305", "03216", "13100"]
        catalog = json.loads(rollups.area_catalog(dict.fromkeys(codes, rows), {"03305": ["滝沢"]}))
        names = {area["areaCode"]: (area["areaName"], area["nameSource"]) for area in catalog["areas"]}
        self.assertEqual(names["03305"], ("滝沢", "mlit_survey"))
        self.assertEqual(names["03216"], ("滝沢市", "mic_code_list"))
        self.assertEqual(names["13100"], ("東京都特別区部", "estat_special_ward_area"))

    def test_same_area_and_use_requirements_apply_at_each_geography(self):
        joined_ward = ("22138", "000", "001")
        unchanged_ward = ("22138", "000", "002")
        changed_use = ("22138", "000", "003")
        other_city = ("22203", "000", "001")
        prices = {joined_ward: 100, unchanged_ward: 200, changed_use: 900, other_city: 1000}
        matches = {
            joined_ward: (("22131", "000", "001"), 4),
            unchanged_ward: (unchanged_ward, 7),
            changed_use: (("22138", "005", "003"), 100),
            other_city: (("22131", "000", "004"), 10),
        }
        annual = defaultdict(list)
        rollups.summarize_year(prices, matches, 2024, None, annual)
        self.assertEqual(annual["22138"][0], {
            "year": 2024, "useCode": "000", "pointCount": 3,
            "medianYenPerM2": 200, "meanYenPerM2": 400,
            "matchedPointCount": 1, "medianChangePct": 0.7,
        })
        self.assertEqual(annual["22130"][0]["matchedPointCount"], 2)
        self.assertEqual(annual["22130"][0]["medianChangePct"], 0.55)
        self.assertEqual(annual["22"][0]["matchedPointCount"], 3)
        self.assertEqual(annual["22203"][0]["matchedPointCount"], 0)
        self.assertIsNone(annual["22203"][0]["medianChangePct"])

    def test_unavailable_predecessor_keeps_distribution_without_zero_count(self):
        annual = defaultdict(list)
        prices = {("01101", "000", "001"): 125, ("01101", "000", "002"): 0}
        rollups.summarize_year(prices, {}, 2007, "previous_archive_unavailable", annual)
        self.assertEqual(annual["01101"][0], {
            "year": 2007, "useCode": "000", "pointCount": 1,
            "medianYenPerM2": 125, "meanYenPerM2": 125,
            "rateUnavailableReason": "previous_archive_unavailable",
        })

    def test_legacy_link_checks_predecessor_price_and_tracks_renumbering(self):
        site, predecessor = ("47207", "000", "001"), ("47207", "000", "002")
        entry = {"year": 2022, "product_specification_version": "3.1", "geojson_member": "L01.geojson"}
        point = {
            "municipality_code": site[0], "use_code": site[1], "point_number": site[2],
            "price_yen_per_m2": 101, "yoy_pct": Decimal("1.0"), "previous_municipality_code": None,
            "previous_use_code": predecessor[1], "previous_point_number": predecessor[2],
            "previous_price_yen_per_m2": 100,
        }
        with (patch.object(rollups, "features", return_value=[point]),
              patch.object(rollups, "normalize_point", return_value=point)):
            matches = rollups.verified_comparisons(None, entry, {site: 101}, {predecessor: 100})
            self.assertEqual(matches, {site: (predecessor, 10)})
            for previous in ({}, {predecessor: 99}):
                with self.subTest(previous=previous), self.assertRaisesRegex(ValueError, "previous ZIP price disagrees"):
                    rollups.verified_comparisons(None, entry, {site: 101}, previous)


if __name__ == "__main__":
    unittest.main()
