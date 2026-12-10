import copy
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import prepare_land_prices_update as update
from ingest_land_prices import point_features
from publish_land_points import DATA, site_details
from publish_land_prices import package_area_release
from publish_retail_rent import write_flat


class LandPointHistoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raw = DATA / "raw/land-prices"
        manifest = json.loads((raw / "manifest.json").read_text())
        edition = next(row for row in manifest["archives"] if row["year"] == 2026)
        cls.features = {}
        for feature in point_features(raw / edition["file"], edition["geojson_member"]):
            fields = feature["properties"]
            code = tuple(fields[f"L01_{field:03}"] for field in (1, 2, 3))
            if code in {("27144", "000", "002"), ("27144", "005", "003"), ("01202", "005", "004"),
                        ("14103", "000", "007"), ("14103", "000", "009"), ("01103", "000", "015"),
                        ("01101", "000", "001"), ("01204", "005", "014")}:
                cls.features[code] = feature
            if fields["L01_010"] == 5:
                cls.features.setdefault("biennial", feature)
            if fields["L01_051"] == "_":
                cls.features.setdefault("no_zoning", feature)

    def test_station_frontage_and_site_renumbering_preserve_official_values(self):
        site = ("27144", "005", "003")
        actual_site, point = site_details(self.features[site], 2026)
        self.assertEqual(site, actual_site)
        self.assertEqual(point["nearestTransport"], "鳳")
        self.assertEqual(point["roadDistanceM"], 0)
        self.assertEqual(point["transportProximity"], "駅前広場接面")
        self.assertEqual(point["pricesYenPerM2"], [330000, 337000, 363000, 392000, 435000])
        self.assertEqual(point["historyChanges"][-2], "20000000000000")
        self.assertEqual(point["earlierHistory"], {
            "firstYear": 2021, "pricesYenPerM2": [323000], "historyChanges": ["4" + "0" * 13],
        })
        self.assertEqual(point["coordinates"], [135.46006194, 34.53267111])
        self.assertIn("駅前商業地域", point["surroundingLandUse"])
        self.assertIsNone(point["residentialAddress"])

    def test_replacement_and_biennial_dont_inherit_prices(self):
        _, replacement = site_details(self.features[("27144", "000", "002")], 2026)
        self.assertEqual(replacement["pricesYenPerM2"], [None, None, None, None, 132000])
        self.assertNotIn("earlierHistory", replacement)
        self.assertEqual(replacement["historyChanges"][-1][0], "4")
        _, biennial = site_details(self.features["biennial"], 2026)
        self.assertIsNone(biennial["pricesYenPerM2"][-2])
        self.assertGreater(biennial["pricesYenPerM2"][-1], 0)
        self.assertEqual(biennial["historyChanges"][-1][0], "5")
        self.assertEqual(biennial["historyChanges"][-2], "9" * 14)

    def test_other_municipalities_keep_local_addresses_and_selection(self):
        _, hakodate = site_details(self.features[("01202", "005", "004")], 2026)
        self.assertEqual(hakodate["residentialAddress"], "若松町２０－１")
        self.assertEqual(hakodate["nearestTransport"], "函館駅前")
        self.assertEqual(hakodate["transportProximity"], "近接")
        self.assertEqual(hakodate["pricesYenPerM2"][-1], 160000)
        _, yokohama = site_details(self.features[("14103", "000", "009")], 2026)
        self.assertEqual(yokohama["pricesYenPerM2"], [None, None, None, 680000, 778000])
        self.assertEqual(yokohama["historyChanges"][-2][0], "4")

    def test_earlier_history_preserves_first_year_and_suspension(self):
        _, sapporo = site_details(self.features[("01101", "000", "001")], 2026)
        history = sapporo["earlierHistory"]
        self.assertEqual(history["firstYear"], 1983)
        self.assertEqual(len(history["pricesYenPerM2"]), 39)
        self.assertEqual(len(history["historyChanges"]), 39)
        self.assertEqual(history["pricesYenPerM2"][:2], [126000, 133000])
        self.assertEqual(history["historyChanges"][:2], [None, "10001000000000"])
        _, asahikawa = site_details(self.features[("01204", "005", "014")], 2026)
        history = asahikawa["earlierHistory"]
        self.assertEqual(history["firstYear"], 1995)
        self.assertEqual(history["pricesYenPerM2"][-2:], [43500, None])
        self.assertEqual(history["historyChanges"][-1], "9" * 14)

    def test_latest_site_area_and_zoning_preserve_distinct_source_values(self):
        _, yokohama = site_details(self.features[("14103", "000", "007")], 2026)
        _, sapporo = site_details(self.features[("01103", "000", "015")], 2026)
        self.assertEqual(yokohama["useCode"], sapporo["useCode"])
        self.assertEqual((yokohama["siteAreaM2"], yokohama["zoning"]), (96, "第一種住居地域"))
        self.assertEqual((sapporo["siteAreaM2"], sapporo["zoning"]), (1763, "近隣商業地域"))
        self.assertIsNone(site_details(self.features["no_zoning"], 2026)[1]["zoning"])
        self.assertNotIn("siteAreaM2", sapporo["earlierHistory"])
        self.assertNotIn("zoning", sapporo["earlierHistory"])

    def test_known_future_zoning_code_and_invalid_source_values(self):
        feature = copy.deepcopy(self.features[("14103", "000", "007")])
        feature["properties"]["L01_051"] = "田園住"
        self.assertEqual(site_details(feature, 2026)[1]["zoning"], "田園住居地域")

        for field, value, error in (
            ("L01_027", 0, "invalid standard-site area"),
            ("L01_027", True, "invalid standard-site area"),
            ("L01_051", "新用途", "unknown urban-planning zoning code"),
            ("L01_051", "", "unknown urban-planning zoning code"),
        ):
            with self.subTest(field=field, value=value):
                feature = copy.deepcopy(self.features[("14103", "000", "007")])
                feature["properties"][field] = value
                with self.assertRaisesRegex(ValueError, error):
                    site_details(feature, 2026)

    def test_next_edition_shifts_history_fields_to_its_five_year_window(self):
        feature = copy.deepcopy(self.features[("27144", "005", "003")])
        fields = feature["properties"]
        # In the next 4.0 edition the annual price columns first gain one slot.
        # The previous movement columns move one position and the new one goes last.
        for number in range(148, 105, -1):
            fields[f"L01_{number + 1:03}"] = fields[f"L01_{number:03}"]
        fields.update(L01_007=2027, L01_009=0, L01_106=435000, L01_150="10000000000000")
        fields["L01_061"] += "1"
        _, point = site_details(feature, 2027)
        self.assertEqual(point["pricesYenPerM2"], [337000, 363000, 392000, 435000, 435000])
        self.assertEqual([value[0] for value in point["historyChanges"]], list("11211"))
        self.assertEqual(point["earlierHistory"], {
            "firstYear": 2021,
            "pricesYenPerM2": [323000, 330000],
            "historyChanges": ["4" + "0" * 13, "1" + "0" * 13],
        })

    def test_same_year_archive_correction_can_change_only_earlier_history(self):
        source = self.features[("27144", "005", "003")]
        feature = copy.deepcopy(source)
        feature["properties"]["L01_100"] = 324000  # 2021 price
        _, original = site_details(source, 2026)
        _, corrected = site_details(feature, 2026)
        self.assertEqual(corrected.pop("earlierHistory")["pricesYenPerM2"], [324000])
        self.assertEqual(original.pop("earlierHistory")["pricesYenPerM2"], [323000])
        self.assertEqual(original, corrected)

    def test_rejects_history_inconsistent_with_official_flags(self):
        for field, value, error in (
            ("L01_101", 50000, "inconsistent selection and price"),
            ("L01_062", 50000, "inconsistent selection and price for 1983"),
            ("L01_106", "10000000000000", "inconsistent attribute movement for 1984"),
            ("L01_144", "10000000000000", "inconsistent attribute movement"),
            ("L01_148", "10000000000000", "latest attribute movement disagrees"),
        ):
            with self.subTest(field=field):
                feature = copy.deepcopy(self.features[("27144", "000", "002")])
                feature["properties"][field] = value
                with self.assertRaisesRegex(ValueError, error):
                    site_details(feature, 2026)


class StageLandPointsTest(unittest.TestCase):
    def test_latest_snapshot_can_remove_an_area_in_a_new_year(self):
        original = package_area_release({"through": "2026"}, {
            "22137": {"areaCode": "22137", "points": []},
            "27144": {"areaCode": "27144", "points": []},
        })
        replacement = {"22140": {"areaCode": "22140", "points": []},
                       "27144": {"areaCode": "27144", "points": []}}
        with TemporaryDirectory() as directory:
            path = Path(directory)
            repo, stage = path / "repo", path / "stage"
            write_flat(repo / update.LAND_POINTS, *original)
            with (patch.object(update, "REPO", repo),
                  self.assertRaisesRegex(update.ManualReview, "same-year correction")):
                update.stage_land_snapshot(stage, original[0], package_area_release({"through": "2026"}, replacement))
            self.assertFalse((stage / update.LAND_POINTS).exists())
            with patch.object(update, "REPO", repo):
                changes = update.stage_land_snapshot(stage, original[0],
                                                   package_area_release({"through": "2027"}, replacement))
            self.assertEqual(changes, [update.LAND_POINTS / file for file in
                                       ("areas/22137.json", "areas/22140.json", "current.json")])
            self.assertFalse((stage / update.LAND_POINTS / "areas/22137.json").exists())
            self.assertTrue((repo / update.LAND_POINTS / "areas/22137.json").exists())

    def test_same_editions_emit_no_changes_and_corrections_emit_only_changed_shards(self):
        original = package_area_release({"through": "2026"}, {"27144": {"points": [1]}, "01202": {"points": [2]}})
        corrected = package_area_release({"through": "2026"}, {"27144": {"points": [3]}, "01202": {"points": [2]}})
        with TemporaryDirectory() as directory:
            path = Path(directory)
            write_flat(path / "repo" / update.LAND_POINTS, *original)
            with patch.object(update, "REPO", path / "repo"):
                self.assertEqual(update.stage_land_snapshot(path / "same", original[0], original), [])
                changed = update.stage_land_snapshot(path / "updated", original[0], corrected)
        self.assertEqual(changed, [update.LAND_POINTS / "areas/27144.json", update.LAND_POINTS / "current.json"])
