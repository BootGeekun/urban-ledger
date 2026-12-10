from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import file_digest, sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_prefecture_land_price_survey as survey
from test_pinned_resident_registry import restore_current_bytes_with_changed_locator


AUDITED_2026_SHA = "224c3251e287a5b806702659bc3ae649d2e670ac305306d7367302c140390e6b"
AUDITED_2026_ARCHIVE = survey.RAW / "2026-07-01" / f"L02-26_GML-{AUDITED_2026_SHA[:12]}.zip"


def point(code, use, number, price, status=4, previous_price=0, previous_use=None, previous_number=None,
          previous_selected=False, rate=0):
    return {"geometry": {"type": "Point", "coordinates": [141, 43]}, "properties": {
        "L02_020": code, "L02_001": use, "L02_002": number,
        "L02_003": previous_use or use, "L02_004": previous_number or number,
        "L02_005": 2026, "L02_006": price, "L02_007": Decimal(str(rate)), "L02_008": status,
        "L02_022": "標準地　1番2", "L02_023": "_",
        "L02_055": "0" * 42 + ("1" if previous_selected else "0") + "1",
        "L02_098": previous_price, "L02_099": price,
    }}


class PrefectureLandPriceSurvey(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index, cls.payloads = survey.build_release()
        cls.source = json.loads((survey.RAW / "manifest.json").read_bytes())
        cls.prefectures = {code: json.loads(raw) for code, raw in cls.payloads.items()}

    def test_all_retained_prefectures_reproduce_the_source_totals(self):
        survey.verify_flat(survey.PUBLISHED, self.index, self.payloads)
        published = self.index["counts"]
        self.assertEqual(published["sourcePointCount"], self.source["sourcePointCount"])
        self.assertEqual(published["forestPointCount"], self.source["forestPointCount"])
        self.assertEqual(published["pointCount"], published["sourcePointCount"] - published["forestPointCount"])
        self.assertEqual(self.index["asOf"], self.source["asOf"])
        self.assertEqual(self.index["sameSiteChange"], {
            "from": f"{self.index['year'] - 1}-07-01", "through": self.index["asOf"], "unit": "%", "sourceField": "L02_007",
        })
        self.assertEqual(len(self.payloads), 47)
        counts = Counter()
        municipalities = set()
        for code, prefecture in self.prefectures.items():
            self.assertEqual(prefecture["areaCode"], code)
            self.assertLess(len(self.payloads[code]), survey.MAX_SHARD_BYTES)
            self.assertEqual(prefecture["rows"].keys(), prefecture["sites"].keys())
            for municipality, uses in prefecture["rows"].items():
                self.assertEqual(municipality[:2] + "000", code)
                self.assertNotIn(municipality, municipalities)
                municipalities.add(municipality)
                sites = prefecture["sites"][municipality]
                keys = [(site["useCode"], site["serial"]) for site in sites]
                self.assertEqual(keys, sorted(set(keys)))
                prices = defaultdict(list)
                for site in sites:
                    prices[site["useCode"]].append(site["priceYenPerM2"])
                self.assertEqual(prices.keys(), uses.keys())
                for use, values in prices.items():
                    self.assertEqual(uses[use]["pointCount"], len(values))
                    self.assertEqual(uses[use]["medianYenPerM2"], survey.median_value(values))
                counts.update({use: summary["pointCount"] for use, summary in uses.items()})
                for summary in uses.values():
                    change = summary["sameSiteChange"]
                    count, percent = change["pointCount"], change["medianPercent"]
                    self.assertTrue(0 <= count <= summary["pointCount"])
                    if count:
                        ticks = Decimal(str(percent)) * (10 if count % 2 else 20)
                        self.assertEqual(ticks, ticks.to_integral_value())
                    else:
                        self.assertIsNone(percent)
        self.assertEqual(len(municipalities), published["publishedAreaCount"])
        self.assertLessEqual(counts.keys(), survey.USE_LABELS.keys())
        self.assertEqual(sum(counts.values()), published["pointCount"])
        self.assertEqual(self.index["sha256"], {code: sha256(raw).hexdigest() for code, raw in self.payloads.items()})

    def test_audited_2026_edition_agrees_with_independent_dbf_values(self):
        with AUDITED_2026_ARCHIVE.open("rb") as stream:
            self.assertEqual(file_digest(stream, "sha256").hexdigest(), AUDITED_2026_SHA)
        if self.source["archiveSha256"] == AUDITED_2026_SHA:
            rows = {code: stats for values in self.prefectures.values() for code, stats in values["rows"].items()}
            sites = {code: points for values in self.prefectures.values() for code, points in values["sites"].items()}
        else:
            registry_sha = "76378bfa269f3b3c5681eeb895929f2078a25d719bf5d3428d1394831e95df17"
            municipalities, prefectures, _ = survey.registry_codes(survey.REGISTRY, 2026, registry_sha, "")
            rows, sites, _, _ = survey.summarize_points(
                survey.point_features(AUDITED_2026_ARCHIVE, "L02-26.geojson"), 2026, municipalities, prefectures)
        self.assertEqual(len(rows), 1888)
        self.assertEqual(sum(v["sameSiteChange"]["pointCount"] for groups in rows.values() for v in groups.values()), 20828)
        for code, use, count, price, matched, percent in (
            ("01304", "000", 2, 3800, 2, -1.3), ("01575", "000", 2, 4525, 2, -2.15),
            ("01395", "000", 4, 21500, 4, 10.95), ("07548", "000", 2, 3335, 2, -0.75),
            ("47382", "000", 2, 8200, 2, 0.0), ("27144", "000", 10, 164500, 10, 2.3),
            ("01464", "005", 1, 6800, 0, None), ("02208", "005", 5, 14200, 4, -1.15),
        ):
            with self.subTest(code=code, use=use):
                self.assertEqual(rows[code][use], {
                    "pointCount": count, "medianYenPerM2": price,
                    "sameSiteChange": {"pointCount": matched, "medianPercent": percent},
                })
                self.assertNotIn("020", rows[code])
        self.assertNotIn("005", rows["01304"])
        self.assertEqual(sites["01517"][0], {
            "useCode": "000", "serial": "001", "priceYenPerM2": 3800,
            "location": "北海道　礼文郡礼文町大字香深村字ヘウケトンナイ３０番１６", "address": None,
            "coordinates": [141.05231, 45.31150389000004],
        })
        self.assertEqual(sites["27127"][0]["address"], "長柄中１－６－５")

    def test_preserves_source_text_and_rejects_invalid_site_fields(self):
        feature = point("01304", "000", "001", 500)
        key = ("01304", "000", "001")
        self.assertEqual(survey.site_details(feature, key, 500)["location"], "標準地　1番2")
        for missing in ("_", "", None):
            feature["properties"]["L02_023"] = missing
            self.assertIsNone(survey.site_details(feature, key, 500)["address"])
        feature["geometry"]["coordinates"] = [43, 141]
        with self.assertRaisesRegex(ValueError, "longitude or latitude"):
            survey.site_details(feature, key, 500)
        feature["geometry"]["coordinates"] = [141, 43]
        feature["properties"]["L02_022"] = "_"
        with self.assertRaisesRegex(ValueError, "location"):
            survey.site_details(feature, key, 500)

    def test_does_not_round_a_half_yen_or_fill_a_missing_use(self):
        rows, sites, forest, total = survey.summarize_points(
            [point("01304", "000", "001", 1), point("01304", "000", "002", 2), point("01900", "020", "001", 100)],
            2026, {"01304"}, {"01000"})
        self.assertEqual(rows, {"01304": {"000": {"pointCount": 2, "medianYenPerM2": 1.5,
                                               "sameSiteChange": {"pointCount": 0, "medianPercent": None}}}})
        self.assertEqual((forest, total), (1, 3))
        self.assertEqual(set(sites), {"01304"})
        self.assertIs(type(survey.median_value([1, 3])), int)

    def test_rejects_duplicate_nonpositive_and_unknown_points(self):
        first = point("01304", "000", "001", 500)
        properties = first["properties"]
        for invalid, error in ((properties, "Duplicate"), ({**properties, "L02_006": 0}, "point or price"),
                               ({**properties, "L02_020": "01999"}, "geography"),
                               ({**properties, "L02_001": "020"}, "forest code")):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                survey.summarize_points([first, {**first, "properties": invalid}], 2026, {"01304"}, {"01000"})

    def test_same_site_change_uses_signed_tenths_and_keeps_midpoints_and_zero(self):
        observations = [
            point("01304", "000", "001", 1001, 1, 1000, previous_selected=True, rate=0.1),
            point("01304", "000", "002", 1002, 2, 1000, previous_number="009", previous_selected=True, rate=0.2),
            point("01304", "000", "003", 999, 1, 1000, previous_use="005", previous_selected=True, rate=-0.1),
            point("01304", "000", "004", 2000, 1, 0, previous_selected=True),
            point("01304", "000", "005", 2000, 5, 0),
            point("01304", "000", "006", 2000, 1, 1000, previous_selected=False, rate=100),
            point("01304", "005", "001", 999, 1, 1000, previous_selected=True, rate=-0.1),
            point("01304", "005", "002", 998, 1, 1000, previous_selected=True, rate=-0.2),
            point("01304", "009", "001", 999, 1, 1000, previous_selected=True, rate=-0.1),
            point("01304", "009", "002", 1001, 1, 1000, previous_selected=True, rate=0.1),
        ]
        rows, _, _, _ = survey.summarize_points(observations, 2026, {"01304"}, {"01000"})
        result = rows["01304"]
        self.assertEqual(result["000"]["pointCount"], 6)
        self.assertEqual({use: stats["sameSiteChange"] for use, stats in result.items()}, {
            "000": {"pointCount": 2, "medianPercent": 0.15},
            "005": {"pointCount": 2, "medianPercent": -0.15},
            "009": {"pointCount": 2, "medianPercent": 0.0},
        })
        self.assertNotIn("-0.0", json.dumps(result))

    def test_rejects_wrong_official_rates_and_reused_previous_site(self):
        first = point("01304", "000", "001", 3950, 1, 4000, previous_selected=True, rate=-1.3)
        wrong_rate = {"properties": {**first["properties"], "L02_007": Decimal("-1.2")}}
        same_previous = point("01304", "000", "002", 3950, 2, 4000, previous_number="001",
                              previous_selected=True, rate=-1.3)
        with self.assertRaisesRegex(ValueError, "official rate disagrees"):
            survey.summarize_points([wrong_rate], 2026, {"01304"}, {"01000"})
        with self.assertRaisesRegex(ValueError, "Duplicate L02 previous site"):
            survey.summarize_points([first, same_previous], 2026, {"01304"}, {"01000"})

    def simulate_registry_correction(self, root):
        year, digest = self.source["year"], self.source["registryArchiveSha256"]
        entry, original = survey.read_pinned_source(survey.REGISTRY, year, digest)
        revision = root / "revisions" / str(year) / digest
        revision.mkdir(parents=True)
        (revision / "manifest.json").write_text(json.dumps(entry))
        (revision / entry["file"]).write_bytes(original)
        corrected = b"new independent edition for the same year"
        (root / entry["file"]).write_bytes(corrected)
        catalog = {"files": [{**entry, "sha256": sha256(corrected).hexdigest(), "size_bytes": len(corrected)}]}
        (root / "manifest.json").write_text(json.dumps(catalog))
        return revision

    def test_same_year_correction_does_not_change_the_retained_L02_release(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            revision = self.simulate_registry_correction(root)
            index, payloads = survey.build_release(survey.RAW, root)
            self.assertEqual(index, self.index)
            self.assertEqual(payloads, self.payloads)
            (revision / "manifest.json").unlink()
            with self.assertRaisesRegex(ValueError, f"{self.source['year']}: pinned resident registry edition .* is missing"):
                survey.build_release(survey.RAW, root)

    def test_download_locator_change_preserves_approved_registry_provenance(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            revision = self.simulate_registry_correction(root)
            restore_current_bytes_with_changed_locator(root, revision)
            self.assertEqual(survey.build_release(survey.RAW, root), (self.index, self.payloads))

    def test_rejects_an_incorrect_archive_digest(self):
        with TemporaryDirectory() as tmp:
            raw = Path(tmp)
            manifest = json.loads((survey.RAW / "manifest.json").read_bytes())
            archive = raw / manifest["asOf"] / manifest["file"]
            archive.parent.mkdir()
            shutil.copyfile(survey.RAW / manifest["asOf"] / manifest["file"], archive)
            digest = manifest["archiveSha256"]
            manifest["archiveSha256"] = digest[:-1] + ("0" if digest[-1] != "0" else "1")
            (raw / "manifest.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                survey.reviewed_source(raw)
