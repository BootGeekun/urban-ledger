import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_prefecture_land_price_survey as latest
import publish_prefecture_land_price_survey_history as history


class PrefectureLandPriceSurveyHistory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index, cls.payloads = history.build_release()

    def rows(self, prefecture):
        return json.loads(self.payloads[prefecture])["rows"]

    def test_retained_history_and_year_specific_rights(self):
        history.verify_flat(history.PUBLISHED, self.index, self.payloads)
        sources = self.index["sources"]
        self.assertEqual([source["year"] for source in sources], list(range(2017, 2027)))
        self.assertEqual(sources[0]["license"], history.LEGACY_TERMS)
        self.assertEqual(sources[0]["licenseLabel"], "商用可")
        self.assertTrue(all(source["license"] == latest.LICENSE for source in sources[1:]))
        self.assertEqual(sources[0]["counts"], {
            "sourcePointCount": 21621, "pointCount": 21117, "forestPointCount": 504, "publishedAreaCount": 1888,
        })
        self.assertEqual(len(self.payloads), 47)

    def test_prices_and_municipal_codes_belong_to_the_source_year(self):
        rebun = self.rows("01000")["01517"]
        self.assertEqual(rebun["2018"]["000"], {"pointCount": 2, "medianYenPerM2": 3950})
        self.assertEqual(rebun["2026"]["000"], {"pointCount": 2, "medianYenPerM2": 3250})
        self.assertNotIn("020", rebun["2018"])
        hamamatsu = self.rows("22000")
        self.assertEqual(set(hamamatsu["22131"]), {str(year) for year in range(2017, 2024)})
        self.assertEqual(set(hamamatsu["22138"]), {"2024", "2025", "2026"})

    def test_latest_year_matches_every_current_prefecture_file(self):
        for prefecture in self.payloads:
            with self.subTest(prefecture=prefecture):
                current = json.loads((latest.PUBLISHED / "areas" / f"{prefecture}.json").read_bytes())
                expected = {
                    area: {use: {"pointCount": row["pointCount"], "medianYenPerM2": row["medianYenPerM2"]}
                           for use, row in uses.items()}
                    for area, uses in current["rows"].items()
                }
                historical = {area: years["2026"] for area, years in self.rows(prefecture).items() if "2026" in years}
                self.assertEqual(historical, expected)

    def test_rejects_an_unapproved_archive_or_incorrect_record_count(self):
        entry = json.loads((history.RAW / "history-manifest.json").read_bytes())["sources"][0]
        original = entry["archiveSha256"]
        incorrect = original[:-1] + ("0" if original[-1] != "0" else "1")
        with self.assertRaisesRegex(ValueError, "size or SHA-256 differs"):
            history.read_edition(history.RAW, {**entry, "archiveSha256": incorrect})
        with self.assertRaisesRegex(ValueError, "unexpected DBF header, row count or length"):
            history.read_edition(history.RAW, {**entry, "sourcePointCount": entry["sourcePointCount"] + 1})


if __name__ == "__main__":
    unittest.main()
