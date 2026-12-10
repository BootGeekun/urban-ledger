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
        if (self.manifest["landAsOf"] != "2026-01-01"
                or self.manifest["landArchiveSha256"] != "fad8bbe76d25b682ccf761a492ddc2de001e0345569e044481d62ea84233faf8"
                or self.manifest["archiveSha256"] != "0785e932a32b3ec15e1a1345537ae145eafe1c07bf38d5c16c11ee2b391e7a28"):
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
        year = previous_station["years"][-1]
        stem = previous_station["archive"].removesuffix("_GML.zip")
        with ZipFile(self.station_dir / previous_station["archive"]) as archive:
            collection = json.loads(archive.read(f"{stem}_GML/UTF-8/{stem}_NumberOfPassengers.geojson"))
        offset = 6 + 4 * (year - 2011)
        feature = next(feature for feature in collection["features"] if
                       (feature["properties"]["S12_001c"], feature["properties"][f"S12_{offset:03d}"]) == ("007773", 1))
        previous_value = feature["properties"][f"S12_{offset + 3:03d}"]
        feature["properties"].update({f"S12_{offset + 4 + i:03d}": value
                                      for i, value in enumerate((1, 1, "試験用", 40000))})
        collection["features"] = [feature]
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            next_stem = f"S12-{(year + 2) % 100:02d}"
            name = f"{next_stem}_GML.zip"
            with ZipFile(temp / name, "w") as archive:
                archive.writestr(f"{next_stem}_GML/UTF-8/{next_stem}_NumberOfPassengers.geojson", json.dumps(collection))
            hypothetical = (temp / name).read_bytes()
            station = {**previous_station, "archive": name, "years": list(range(2011, year + 2)),
                "source": previous_station["source"].replace(str(year), str(year + 1)),
                "archiveSource": previous_station["archiveSource"].replace(stem, next_stem),
                "archiveBytes": len(hypothetical), "archiveSha256": sha256(hypothetical).hexdigest(),
                "archiveCoverage": {"featureCount": 1, "stationCodeCount": 1, "groupCodeCount": 1,
                                    "uncodedFeatureCount": 0, "repeatedStationCodeCount": 0}}
            (temp / "manifest.json").write_text(json.dumps(station), encoding="utf-8")
            index, payloads = context.build_release(self.land_dir, temp)
        self.assertEqual(index["through"], year + 1)
        self.assertEqual(index["landPointsVersion"], self.manifest["landPointsVersion"])
        annual = json.loads(payloads["27144"])["profiles"]["007773"]["annual"]
        self.assertEqual([(row["year"], row["passengersPerDay"]) for row in annual[-2:]],
                         [(year, previous_value), (year + 1, 40000)])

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
