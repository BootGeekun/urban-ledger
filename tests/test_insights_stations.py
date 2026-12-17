import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from insights.model import Analysis
from insights.stations import add_nearby_station


class StationLedger:
    def __init__(self, root):
        self.root = root
        self.years = [2022, 2023, 2024]
        self.context_header = {"landAsOf": "2026-01-01", "landPointsVersion": "land-v1",
                               "archiveSha256": "s12-v1", "through": 2024, "years": self.years, "unit": "人/日",
                               "landSource": "https://example.org/land"}
        self.directory = {"archiveSha256": "s12-v1", "through": 2024, "years": self.years, "unit": "人/日",
                          "source": "https://example.org/stations", "archiveSource": "https://example.org/s12"}
        self.land_header = {"asOf": "2026-01-01", "version": "land-v1"}
        self.context = {"areaCode": "27127", "points": {}, "profiles": {}}
        self.land = {"areaCode": "27127", "asOf": "2026-01-01", "points": []}
        self.directory_profiles = {}

    def manifest(self, name):
        return {"land-station-context": self.context_header, "station-directory": self.directory,
                "land-points": self.land_header}[name]

    def area(self, name, code):
        if code != "27127":
            raise AssertionError(f"Unexpected area lookup: {code}")
        return {"land-station-context": self.context, "land-points": self.land}[name]

    def station(self, code, name, counts=(100, 110, 120), group=None):
        profile = {"stationName": name, "operator": "鉄道事業者", "line": "路線名", "groupCode": group or code,
                   "annual": [{"year": year, "passengersPerDay": count, "availabilityCode": 1,
                               "duplicateCode": 1, "missingReason": None, "note": None}
                              for year, count in zip(self.years, counts)]}
        self.context["profiles"][code] = profile
        self.directory_profiles[code] = {**profile, "stationCode": code}
        return profile

    def point(self, number, station_code, *, use="000", name="駅名", road_distance=500, distance=300):
        self.land["points"].append({"useCode": use, "pointNumber": number,
                                    "nearestTransport": name, "roadDistanceM": road_distance})
        self.context["points"][f"{use}-{number}"] = {
            "candidates": [{"stationCode": station_code, "straightLineDistanceM": distance}],
        }

    def publish_shard(self):
        path = "shards/0001.json"
        target = self.root / "station-directory" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(self.directory_profiles).encode()
        target.write_bytes(raw)
        self.directory["shards"] = {"0001": {"path": path, "sha256": hashlib.sha256(raw).hexdigest()}}
        return target


class NearbyStationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.ledger = StationLedger(Path(self.temp.name))
        self.city = {"areaCode": "27127", "areaName": "大阪市北区", "parent": "27100"}
        self.code = "000123"
        self.station = self.ledger.station(self.code, "駅名")
        self.ledger.point("001", self.code, distance=800, road_distance=1000)
        self.ledger.point("002", self.code, distance=250, name="駅　名")

    def result(self):
        a = Analysis(self.city, self.ledger)
        add_nearby_station(a)
        return a

    def test_local_example_has_location_context_and_machine_readable_station_identity(self):
        self.ledger.publish_shard()
        fact = self.result().facts["station_nearby_000123"]
        self.assertEqual(fact["dataset"], "land-station-context")
        self.assertEqual(fact["period"], "2023/2024")
        self.assertEqual(fact["values"], {"before": 110, "after": 120, "delta": 10})
        self.assertEqual(fact["unit"], "人/日")
        self.assertEqual(fact["station"], {
            "stationCode": "000123", "stationName": "駅名", "operator": "鉄道事業者", "line": "路線名",
        })
        self.assertIn("2026年の地価公示で、大阪市北区の住宅地の標準地2地点", fact["text"])
        self.assertIn("最寄りの交通施設名が「駅名」と一致", fact["text"])
        self.assertIn("鉄道事業者・路線名", fact["text"])
        self.assertIn("2023年度110人、2024年度120人", fact["text"])
        self.assertIn("駅を表す線まで直線800m以内でした（最短約250m）", fact["text"])
        self.assertEqual(len(fact["sources"]), 3)

    def test_does_not_use_parent_area_when_local_context_is_missing(self):
        self.ledger.context = None
        self.assertEqual(self.result().facts, {})

    def test_requires_two_residential_sites_with_matching_nearest_facility_and_distances(self):
        self.ledger.land["points"][1]["nearestTransport"] = "同じグループの別の駅名"
        self.ledger.point("003", self.code, use="005")
        self.ledger.point("004", self.code, road_distance=1001)
        self.ledger.point("005", self.code, distance=801)
        self.ledger.publish_shard()
        self.assertEqual(self.result().facts, {})

    def test_groups_with_another_public_line_are_excluded_even_outside_the_area(self):
        self.ledger.station("000124", "駅名", group=self.code)
        self.ledger.publish_shard()
        self.assertEqual(self.result().facts, {})

    def test_publication_without_a_clean_consecutive_three_years_or_with_a_large_jump_is_excluded(self):
        # Each case reads its own ledger to keep cached releases scoped to their reader.
        for field, value in (("passengersPerDay", 130), ("passengersPerDay", 0), ("note", "別路線の数を含む"),
                             ("duplicateCode", 2), ("availabilityCode", 4), ("missingReason", "no_station")):
            with self.subTest(field=field, value=value):
                ledger = StationLedger(Path(self.temp.name))
                station = ledger.station(self.code, "駅名")
                station["annual"][1][field] = value
                ledger.point("001", self.code)
                ledger.point("002", self.code)
                ledger.publish_shard()
                a = Analysis(self.city, ledger)
                add_nearby_station(a)
                self.assertEqual(a.facts, {})

    def test_station_selection_is_independent_of_the_direction_or_size_of_passenger_change(self):
        self.ledger.station("000124", "別駅", counts=(2200, 2600, 3000))
        self.ledger.point("003", "000124", name="別駅", distance=200)
        self.ledger.point("004", "000124", name="別駅", distance=120)
        self.ledger.point("005", self.code, distance=550)
        self.ledger.publish_shard()
        self.assertEqual(list(self.result().facts), ["station_nearby_000123"])

    def test_edition_mismatch_prevents_the_join(self):
        self.ledger.directory["archiveSha256"] = "other"
        with self.assertRaisesRegex(ValueError, "Mismatched land and station editions"):
            self.result()

    def test_shard_paths_and_hashes_are_verified(self):
        target = self.ledger.publish_shard()
        self.ledger.directory["shards"]["0001"]["path"] = "shards/../current.json"
        with self.assertRaisesRegex(ValueError, "Invalid station shard"):
            self.result()
        self.ledger.publish_shard()
        target.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
            self.result()

    def test_context_series_must_match_the_directory_identity_and_observations(self):
        self.ledger.publish_shard()
        self.ledger.context["profiles"][self.code] = {**self.station, "line": "別路線"}
        with self.assertRaisesRegex(ValueError, "Land context and station series disagree"):
            self.result()


if __name__ == "__main__":
    unittest.main()
