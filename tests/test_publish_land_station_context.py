import json
from hashlib import sha256
from pathlib import Path
import sys
import tempfile
import unittest
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import prepare_land_prices_update as update
import publish_land_station_context as context
from publish_land_prices import package_area_release
from publish_retail_rent import verify_flat, write_flat


class StationObservationTest(unittest.TestCase):
    def observation(self, *fields):
        return context.station_observation([
            {f"S12_{6 + offset:03d}": value for offset, value in enumerate(record)}
            for record in fields
        ], 2011)

    def test_yearly_flags_keep_zero_missing_data_and_other_line_distinct(self):
        for flags, expected in (
            ((1, 1, None, 0), (0, None)),
            ((1, 2, None, 0), (None, "no_data")),
            ((1, 3, None, 0), (None, "not_public")),
            ((2, 1, None, 0), (None, "other_line")),
            ((3, 4, "廃止", 0), (None, "no_station")),
            ((0, 0, None, 0), (None, "source_undefined")),
            ((1, 3, None, 131), (None, "source_inconsistent")),
            ((2, 1, None, 553), (None, "source_inconsistent")),
            ((3, 4, None, 150), (None, "source_inconsistent")),
        ):
            with self.subTest(flags=flags):
                observation = self.observation(flags)
                self.assertEqual((observation["passengersPerDay"], observation["missingReason"]), expected)
                self.assertEqual(observation["note"], flags[2])

    def test_multiple_representatives_are_ambiguous_even_when_values_agree(self):
        row = (1, 1, None, 700)
        self.assertEqual(self.observation(row, row)["missingReason"], "multiple_representatives")
        self.assertIsNone(self.observation(row, row)["passengersPerDay"])
        self.assertEqual(self.observation(row, (2, 1, None, 0))["passengersPerDay"], 700)

    def test_point_to_line_search_checks_adjacent_grid_cell(self):
        shapes = [[(135.999, 35.001), (135.999, 35.003)],
                  [(136.018, 35.001), (136.018, 35.003)]]
        cells = {(context.grid_position(shape[0][0]), context.grid_position(shape[0][1])): {i}
                 for i, shape in enumerate(shapes)}
        # First line lies in the adjacent bucket and the projection lies inside the segment.
        self.assertEqual([(round(distance), i) for distance, i in
                          context.nearby_features([136.001, 35.002], shapes, cells)], [(182, 0)])


class StationContextPublicationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.land_dir = context.DATA / "published/land-points"
        cls.station_dir = context.DATA.parent / context.STATION_RAW
        cls.manifest, cls.payloads = context.build_release(cls.land_dir, cls.station_dir)

    def test_versions_coverage_and_known_examples(self):
        verify_flat(context.DATA.parent / context.PUBLISHED, self.manifest, self.payloads)
        land = json.loads((self.land_dir / "current.json").read_bytes())
        station = json.loads((self.station_dir / "manifest.json").read_bytes())
        update.check_station_context_pins(self.manifest, land, station)
        self.assertEqual(self.payloads.keys(), land["areas"].keys())
        self.assertEqual(self.manifest["verification"]["pointCount"], land["pointCount"])
        if (self.manifest["landAsOf"], self.manifest["through"]) != ("2026-01-01", 2024):
            return
        verification = self.manifest["verification"]
        self.assertEqual([verification[key] for key in ("pointsWithCandidate", "pointsWithGeometry", "candidateLinks")],
                         [14168, 15266, 35129])
        self.assertEqual((verification["uncodedFeatureCount"], verification["uncodedPublishedFeatureCount"]), (237, 0))
        yokohama = json.loads(self.payloads["14103"])
        candidates = yokohama["points"]["000-007"]["candidates"]
        self.assertEqual(len(candidates), 8)
        self.assertEqual(candidates[0], {"stationCode": "004653", "straightLineDistanceM": 401})
        self.assertEqual(yokohama["profiles"]["004653"]["annual"][-1]["passengersPerDay"], 9177)
        self.assertEqual(yokohama["profiles"]["004628"]["annual"][-1]["note"], "横浜高速鉄道・みなとみらい21線を含む")
        hakodate = json.loads(self.payloads["01202"])
        self.assertEqual(hakodate["profiles"]["000455"]["annual"][-1]["passengersPerDay"], 4268)
        sakai = json.loads(self.payloads["27144"])
        self.assertEqual(sakai["points"]["000-007"], {"nearbyGeometryCount": 1,
            "candidates": [{"stationCode": "007746", "straightLineDistanceM": 861}]})
        self.assertEqual(sakai["profiles"]["007773"]["annual"][-1]["passengersPerDay"], 37072)
        hokuto = json.loads(self.payloads["01236"])
        sapporo = json.loads(self.payloads["01102"])
        self.assertEqual(hokuto["points"]["000-007"], {"nearbyGeometryCount": 0, "candidates": []})
        self.assertEqual(sapporo["points"]["000-001"], {"nearbyGeometryCount": 1, "candidates": []})

    def test_stale_either_source_is_rejected_before_preparation(self):
        land = json.loads((self.land_dir / "current.json").read_bytes())
        station = json.loads((self.station_dir / "manifest.json").read_bytes())
        for key in ("landPointsVersion", "landArchiveSha256", "landAsOf", "archiveSha256", "through"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "out-of-date"):
                update.check_station_context_pins({**self.manifest, key: "different"}, land, station)

    def test_next_s12_fiscal_edition_can_keep_pinned_land_same_year(self):
        previous_station = json.loads((self.station_dir / "manifest.json").read_bytes())
        with ZipFile(self.station_dir / previous_station["archive"]) as archive:
            collection = json.loads(archive.read("S12-25_GML/UTF-8/S12-25_NumberOfPassengers.geojson"))
        feature = next(feature for feature in collection["features"] if
                       (feature["properties"]["S12_001c"], feature["properties"]["S12_058"]) == ("007773", 1))
        feature["properties"].update(S12_062=1, S12_063=1, S12_064="試験用", S12_065=40000)
        collection["features"] = [feature]
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            name = "S12-26_GML.zip"
            with ZipFile(temp / name, "w") as archive:
                archive.writestr("S12-26_GML/UTF-8/S12-26_NumberOfPassengers.geojson", json.dumps(collection))
            hypothetical = (temp / name).read_bytes()
            station = {**previous_station, "archive": name, "years": list(range(2011, 2026)),
                "source": previous_station["source"].replace("2024", "2025"),
                "archiveSource": previous_station["archiveSource"].replace("S12-25", "S12-26"),
                "archiveBytes": len(hypothetical), "archiveSha256": sha256(hypothetical).hexdigest(),
                "archiveCoverage": {"featureCount": 1, "stationCodeCount": 1, "groupCodeCount": 1,
                                    "uncodedFeatureCount": 0, "repeatedStationCodeCount": 0}}
            (temp / "manifest.json").write_text(json.dumps(station), encoding="utf-8")
            index, payloads = context.build_release(self.land_dir, temp)
        self.assertEqual(index["through"], 2025)
        self.assertEqual(index["landPointsVersion"], self.manifest["landPointsVersion"])
        annual = json.loads(payloads["27144"])["profiles"]["007773"]["annual"]
        self.assertEqual([(row["year"], row["passengersPerDay"]) for row in annual[-2:]],
                         [(2024, 37072), (2025, 40000)])

    def test_tampered_land_point_shard_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            original = json.loads((self.land_dir / "current.json").read_bytes())
            metadata = {key: value for key, value in original.items() if key not in ("version", "areas", "sha256")}
            manifest, payloads = package_area_release(metadata, {
                "27144": json.loads((self.land_dir / "areas/27144.json").read_bytes()),
            })
            write_flat(temp, manifest, payloads)
            (temp / "areas/27144.json").write_bytes(b"{}\n")
            with self.assertRaisesRegex(ValueError, "shard checksum mismatch"):
                context.build_release(temp, self.station_dir)


if __name__ == "__main__":
    unittest.main()
