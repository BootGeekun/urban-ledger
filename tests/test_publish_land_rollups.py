import json
import sys
import unittest
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_land_rollups as rollups
from historical_land_links import HistoricalPoint, historical_comparisons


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

    def test_historical_links_use_coordinates_for_an_area_change_with_reused_serial(self):
        continued = ("09201", "005", "001")
        renumbered = ("09201", "005", "039")
        predecessor = ("09306", "005", "001")
        old = {
            continued: HistoricalPoint("宇都宮市旧住所", (139.8, 36.6), None, None),
            predecessor: HistoricalPoint("旧町の住所", (139.9, 36.6), None, None),
        }
        new = {
            continued: HistoricalPoint("宇都宮市旧住所", (139.8, 36.6), ("005", "001"), None),
            renumbered: HistoricalPoint("宇都宮市編入区域", (139.9, 36.6), ("005", "001"), None),
        }
        comparisons, unchecked = historical_comparisons(
            new, {continued: 200_000, renumbered: 71_000}, old, {continued: 200_000, predecessor: 70_000},
        )
        self.assertEqual(comparisons, {continued: (continued, 0), renumbered: (predecessor, 14)})
        self.assertEqual(unchecked, set())

    def test_historical_summary_keeps_prices_when_no_predecessor_can_be_verified(self):
        site = ("22130", "000", "001")
        old = {site: HistoricalPoint("元の住所", (137.7, 34.7), None, None)}
        new = {site: HistoricalPoint("元の住所", (137.7, 34.7), ("000", "001"), 100)}
        comparisons, unchecked = historical_comparisons(new, {site: 102}, old, {site: 101})
        self.assertEqual(comparisons, {})
        self.assertEqual(unchecked, {site})
        annual = defaultdict(list)
        rollups.summarize_year({site: 102}, comparisons, 2015, None, annual, unverified=unchecked)
        self.assertEqual(annual["22130"][0], {
            "year": 2015, "useCode": "000", "pointCount": 1, "meanYenPerM2": 102,
            "medianYenPerM2": 102, "matchedPointCount": 0, "medianChangePct": None,
            "unverifiedPreviousPointCount": 1,
        })

    def test_historical_price_link_with_changed_address_requires_nearby_coordinates(self):
        site = ("40231", "000", "001")
        old = {site: HistoricalPoint("元の住所", (130.4, 33.5), None, None)}
        for case, lat, expected in (("zero", 33.5, True), ("near", 33.5005, True), ("far", 33.5015, False)):
            with self.subTest(distance=case):
                new = {site: HistoricalPoint("変更後の住所", (130.4, lat), ("000", "001"), 100)}
                comparisons, unchecked = historical_comparisons(new, {site: 102}, old, {site: 100})
                self.assertEqual(comparisons, {site: (site, 20)} if expected else {})
                self.assertEqual(unchecked, set() if expected else {site})

    def test_historical_coordinate_precision_recovers_area_change_for_prefecture_only(self):
        old_site, new_site = ("04423", "000", "001"), ("04216", "000", "001")
        old = {old_site: HistoricalPoint("富谷町の住所", (140.86666472000013, 38.36282611), None, None)}
        new = {new_site: HistoricalPoint("富谷市の住所", (140.86666472, 38.36282611), ("000", "001"), 100)}
        comparisons, unchecked = historical_comparisons(new, {new_site: 102}, old, {old_site: 100})
        self.assertEqual(comparisons, {new_site: (old_site, 20)})
        self.assertEqual(unchecked, set())
        annual = defaultdict(list)
        rollups.summarize_year({new_site: 102}, comparisons, 2017, None, annual)
        self.assertEqual(annual["04"][0]["matchedPointCount"], 1)
        self.assertEqual(annual["04"][0]["medianChangePct"], 2)
        self.assertEqual(annual["04216"][0]["matchedPointCount"], 0)
        self.assertIsNone(annual["04216"][0]["medianChangePct"])

    def test_historical_comparison_rejects_multiple_claims_to_a_predecessor(self):
        old_site = ("22131", "000", "001")
        old = {old_site: HistoricalPoint("元の住所", (137.7, 34.7), None, None)}
        duplicate_site = ("22131", "000", "002")
        point = HistoricalPoint("元の住所", (137.7, 34.7), ("000", "001"), None)
        new = {old_site: point, duplicate_site: point}
        comparisons, unchecked = historical_comparisons(new, {old_site: 102, duplicate_site: 120}, old, {old_site: 101})
        self.assertEqual(comparisons, {})
        self.assertEqual(unchecked, {old_site, duplicate_site})

    def test_historical_comparison_does_not_reuse_predecessor_with_an_ambiguous_claim(self):
        continued, alternate = ("22131", "000", "001"), ("22132", "000", "001")
        competing = ("22131", "000", "002")
        old = {
            continued: HistoricalPoint("元の住所", (137.7, 34.7), None, None),
            alternate: HistoricalPoint("別の住所", (137.8, 34.7), None, None),
        }
        new = {
            continued: HistoricalPoint("元の住所", (137.7, 34.7), ("000", "001"), None),
            competing: HistoricalPoint("元の住所", (137.8, 34.7), ("000", "001"), None),
        }
        comparisons, unchecked = historical_comparisons(
            new, {continued: 102, competing: 120}, old, {continued: 101, alternate: 120},
        )
        self.assertEqual(comparisons, {})
        self.assertEqual(unchecked, {continued, competing})


if __name__ == "__main__":
    unittest.main()
