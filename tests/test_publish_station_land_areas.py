import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_station_land_areas as publication
from source_update_errors import LocalUpdateError
from source_update_pr import UpdateError, validate_paths


class StationLandAreasTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = publication.DATA.parent
        cls.target = root / publication.PUBLISHED
        cls.context = json.loads((root / publication.CONTEXT / "current.json").read_bytes())
        cls.directory = json.loads((root / publication.DIRECTORY / "current.json").read_bytes())
        cls.files = publication.read_release(cls.target, cls.context, cls.directory)

    def test_national_keys_and_link_totals_match_both_sources(self):
        manifest = json.loads(self.files[Path("current.json")])
        rows = {}
        for path, raw in self.files.items():
            if path.parent == Path("shards"):
                shard = json.loads(raw)
                self.assertTrue(all(code.startswith(path.stem) for code in shard))
                rows.update(shard)
        index_path = publication.DATA.parent / publication.DIRECTORY / "index.json"
        index = json.loads(index_path.read_bytes())
        self.assertEqual(set(rows), {f"{row[0]:06d}" for row in index["stations"]})
        self.assertEqual(sum(area["pointCount"] for areas in rows.values() for area in areas),
                         self.context["verification"]["candidateLinks"])
        if (manifest["landAsOf"] == "2026-01-01"
                and manifest["landStationContextVersion"] == "11fc0fe8953b19ef99627b2abaca1b312cce1fec1a57d11f81d0a98e3ddba833"
                and manifest["stationArchiveSha256"] == "0785e932a32b3ec15e1a1345537ae145eafe1c07bf38d5c16c11ee2b391e7a28"):
            self.assertEqual(manifest["verification"], {"candidateLinks": 35129, "multipleAreaStationCount": 1458,
                "stationCount": 10187, "stationsWithNearbyPoints": 5867})
            self.assertEqual(rows["000227"], [
                {"areaCode": "01102", "pointCount": 5, "nearestDistanceM": 116},
                {"areaCode": "01101", "pointCount": 8, "nearestDistanceM": 296},
                {"areaCode": "01103", "pointCount": 3, "nearestDistanceM": 375},
            ])
            self.assertEqual(rows["000228"], [])  # Another line reports this series.
            self.assertEqual(rows["000357"], [])  # Published riders, no nearby standard site.

    def test_replacement_and_retired_shard_are_staged_as_deltas(self):
        updated = Path("shards/0002.json")
        retired = Path("shards/0004.json")
        current = Path("current.json")
        files = {**self.files, current: b"new manifest", updated: b"new shard"}
        del files[retired]
        with TemporaryDirectory() as directory:
            stage = Path(directory)
            self.assertEqual(publication.stage_release(stage, self.files, self.files), [])
            paths = publication.stage_release(stage, self.files, files)
            self.assertEqual(paths, [publication.PUBLISHED / path for path in (current, updated, retired)])
            self.assertEqual((stage / publication.PUBLISHED / updated).read_bytes(), files[updated])
            self.assertFalse((stage / publication.PUBLISHED / retired).exists())

    def test_missing_shard_and_incompatible_directory_version_are_rejected(self):
        with self.assertRaisesRegex(LocalUpdateError, "out-of-date"):
            publication.read_release(self.target, self.context, {**self.directory, "version": "different"})
        with TemporaryDirectory() as directory:
            stage = Path(directory)
            publication.write_release(stage, self.files)
            removed = stage / next(path for path in self.files if path.parent == Path("shards"))
            removed.unlink()
            with self.assertRaisesRegex(LocalUpdateError, "inconsistent"):
                publication.read_release(stage, self.context, self.directory)

    def test_patch_scope_for_either_source(self):
        modified = b":100644 100644 abc def M\0data/published/station-land-areas/"
        deleted = b":100644 000000 abc def D\0data/published/station-land-areas/"
        for source in ("land-prices", "station-passengers"):
            for entry in (modified + b"current.json\0", deleted + b"shards/0004.json\0"):
                with patch("source_update_pr.git", return_value=entry):
                    self.assertEqual(len(validate_paths(source, "base", "tree")), 1)
            for entry in (deleted + b"current.json\0", modified + b"shards/001.json\0",
                          modified + b"index.json\0"):
                with patch("source_update_pr.git", return_value=entry), self.assertRaises(UpdateError):
                    validate_paths(source, "base", "tree")


if __name__ == "__main__":
    unittest.main()
