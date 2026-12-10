import json
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_station_passengers as station
from publish_retail_rent import verify_flat


class StationPassengersPublicationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw_dir = station.DATA / "raw" / station.DATASET
        cls.raw = json.loads((cls.raw_dir / "manifest.json").read_bytes())
        cls.rows = station.read_archive(cls.raw_dir, cls.raw)
        cls.release, cls.payloads = station.build_release(cls.raw_dir)

    def test_pilot_profiles_match_independent_gml_values_and_published_files(self):
        verify_flat(station.DATA / "published" / station.DATASET, self.release, self.payloads)
        self.assertEqual(set(self.payloads), {"01202", "27144"})
        self.assertEqual(self.release["through"], self.raw["years"][-1])
        self.assertEqual(self.release["releasedOn"], self.raw["releasedOn"])
        namespaces = {"ksj": "http://nlftp.mlit.go.jp/ksj/schemas/ksj-app"}
        filename = self.raw["archive"]
        stem = filename.removesuffix("_GML.zip")
        with ZipFile(self.raw_dir / filename) as archive:
            xml = ElementTree.fromstring(archive.read(f"{stem}_GML/UTF-8/{stem}.xml"))
        pilot = {"01202": ("000455", [6008, 5522, 4268]), "27144": ("007773", [34918, 38192, 37072])}
        for code, (station_code, original_values) in pilot.items():
            with self.subTest(area_code=code):
                [profile] = json.loads(self.payloads[code])["stations"]
                features = [feature for feature in xml.findall("ksj:TheNumberofTheStationPassengersGettingonandoff", namespaces)
                            if feature.findtext("ksj:stationCode", namespaces=namespaces) == station_code]
                self.assertEqual(profile["stationCode"], station_code)
                self.assertEqual([row["year"] for row in profile["annual"]], self.raw["years"])
                observed = {}
                for row in profile["annual"]:
                    year = row["year"]
                    [feature] = [item for item in features
                                 if item.findtext(f"ksj:duplicate{year}", namespaces=namespaces) == "1"]
                    availability = int(feature.findtext(f"ksj:dataEorN{year}", namespaces=namespaces))
                    observed[year] = row["passengersPerDay"]
                    count = int(feature.findtext(f"ksj:passengers{year}", namespaces=namespaces)) if availability == 1 else None
                    self.assertEqual(row["passengersPerDay"], count)
                    self.assertEqual(row["duplicateCode"], 1)
                    self.assertEqual(row["availabilityCode"], availability)
                if self.raw["archiveSha256"] == "0785e932a32b3ec15e1a1345537ae145eafe1c07bf38d5c16c11ee2b391e7a28":
                    self.assertEqual([observed[year] for year in (2014, 2019, 2024)], original_values)

    def test_zero_non_public_and_ambiguous_source_rows_are_distinct(self):
        otori = next(item for item in self.raw["stations"] if item["areaCode"] == "27144")
        matches = [row for row in self.rows if row["S12_001c"] == otori["stationCode"]]
        self.assertEqual(len(matches), 2)
        representative, duplicate = sorted(matches, key=lambda row: row["S12_058"])
        with self.assertRaisesRegex(ValueError, "expected one representative"):
            station.station_profile([representative, representative], otori)
        self.assertEqual(duplicate["S12_061"], 0)
        self.assertIsNone(station.source_year(duplicate, 2024)["passengersPerDay"])
        not_public = {"S12_058": 1, "S12_059": 3, "S12_060": None, "S12_061": 0}
        self.assertEqual(station.source_year(not_public, 2024)["availabilityCode"], 3)
        self.assertIsNone(station.source_year(not_public, 2024)["passengersPerDay"])
        self.assertEqual(station.source_year({**not_public, "S12_059": 1}, 2024)["passengersPerDay"], 0)

    def test_modified_original_fails_the_archive_check(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / self.raw["archive"]).write_bytes(b"corrupt archive")
            with self.assertRaisesRegex(ValueError, "size or SHA-256 differs"):
                station.read_archive(root, self.raw)
