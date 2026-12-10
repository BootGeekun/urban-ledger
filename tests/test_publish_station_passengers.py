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
        self.assertEqual(self.release["through"], 2024)
        self.assertEqual(self.release["releasedOn"], "2026-04-24")
        namespaces = {"ksj": "http://nlftp.mlit.go.jp/ksj/schemas/ksj-app", "gml": "http://www.opengis.net/gml/3.2"}
        gml_id = f"{{{namespaces['gml']}}}id"
        with ZipFile(self.raw_dir / station.ARCHIVE) as archive:
            xml = ElementTree.fromstring(archive.read("S12-25_GML/UTF-8/S12-25.xml"))
        pilot = {"01202": ("sp9214", "000455", [6008, 5522, 4268]), "27144": ("sp3818", "007773", [34918, 38192, 37072])}
        for code, (feature_id, station_code, values) in pilot.items():
            with self.subTest(area_code=code):
                [profile] = json.loads(self.payloads[code])["stations"]
                feature = xml.find(f"ksj:TheNumberofTheStationPassengersGettingonandoff[@{gml_id}='{feature_id}']", namespaces)
                self.assertEqual(profile["stationCode"], station_code)
                self.assertEqual(feature.findtext("ksj:stationCode", namespaces=namespaces), station_code)
                self.assertEqual([row["year"] for row in profile["annual"]], list(range(2011, 2025)))
                observed = {}
                for row in profile["annual"]:
                    year = row["year"]
                    observed[year] = row["passengersPerDay"]
                    self.assertEqual(row["passengersPerDay"], int(feature.findtext(f"ksj:passengers{year}", namespaces=namespaces)))
                    self.assertEqual(row["duplicateCode"], int(feature.findtext(f"ksj:duplicate{year}", namespaces=namespaces)))
                    self.assertEqual(row["availabilityCode"], int(feature.findtext(f"ksj:dataEorN{year}", namespaces=namespaces)))
                    self.assertIsNone(row["note"])
                self.assertEqual([observed[year] for year in (2014, 2019, 2024)], values)

    def test_zero_non_public_and_ambiguous_source_rows_are_distinct(self):
        otori = next(item for item in self.raw["stations"] if item["areaCode"] == "27144")
        matches = [row for row in self.rows if row["S12_001c"] == otori["stationCode"]]
        self.assertEqual(len(matches), 2)
        representative, duplicate = sorted(matches, key=lambda row: row["S12_058"])
        with self.assertRaisesRegex(ValueError, "expected one representative"):
            station.station_profile([representative, representative], otori)
        self.assertEqual(duplicate["S12_061"], 0)
        self.assertIsNone(station.source_year(duplicate, 2024)["passengersPerDay"])
        yoshio = next(row for row in self.rows if row["S12_001c"] == "009891")
        self.assertEqual(station.source_year(yoshio, 2014)["availabilityCode"], 3)
        self.assertIsNone(station.source_year(yoshio, 2014)["passengersPerDay"])
        tsubojiri = next(row for row in self.rows if row["S12_001c"] == "008522")
        self.assertEqual(station.source_year(tsubojiri, 2024)["passengersPerDay"], 0)

    def test_modified_original_fails_the_archive_check(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / station.ARCHIVE).write_bytes(b"corrupt archive")
            with self.assertRaisesRegex(ValueError, "size or SHA-256 differs"):
                station.read_archive(root, self.raw)
