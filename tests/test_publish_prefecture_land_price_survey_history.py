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
        cls.retained = {entry["year"]: entry for entry in json.loads(
            (history.RAW / "history-manifest.json").read_bytes())["sources"]}

    def rows(self, prefecture):
        return json.loads(self.payloads[prefecture])["rows"]

    def test_retained_history_and_year_specific_rights(self):
        history.verify_flat(history.PUBLISHED, self.index, self.payloads)
        sources = self.index["sources"]
        self.assertEqual([source["year"] for source in sources], list(range(2017, self.index["throughYear"] + 1)))
        self.assertEqual(sources[0]["license"], history.LEGACY_TERMS)
        self.assertEqual(sources[0]["licenseLabel"], "商用可")
        self.assertTrue(all(source["license"] == latest.LICENSE for source in sources[1:]))
        for source in sources:
            counts = source["counts"]
            self.assertEqual(counts["sourcePointCount"], self.retained[source["year"]]["sourcePointCount"])
            self.assertEqual(counts["sourcePointCount"], counts["pointCount"] + counts["forestPointCount"])
        self.assertEqual(len(self.payloads), 47)

    def test_prices_and_municipal_codes_belong_to_the_source_year(self):
        for year, digest, length, count, price in (
            (2018, "78784da86ebdf068f7f63b15c34fd976d15cdf0f7d7124a8cfcd3c49e3c2a3d9", 17519541, 21563, 3950),
            (2026, "224c3251e287a5b806702659bc3ae649d2e670ac305306d7367302c140390e6b", 17647275, 21456, 3250),
        ):
            with self.subTest(year=year):
                entry = self.retained[year]
                if entry["archiveSha256"] == digest:
                    sample = self.rows("01000")["01517"][str(year)]
                else:
                    stem = f"L02-{year % 100:02}"
                    audited = {**entry, "archiveSha256": digest, "archiveBytes": length,
                               "file": f"{stem}_GML-{digest[:12]}.zip", "dbf": f"{stem}.dbf", "sourcePointCount": count}
                    sample = history.read_edition(history.RAW, audited)[0]["01517"]
                self.assertEqual(sample["000"], {"pointCount": 2, "medianYenPerM2": price})
        rebun = self.rows("01000")["01517"]
        self.assertNotIn("020", rebun["2018"])
        hamamatsu = self.rows("22000")
        self.assertEqual({year for year in hamamatsu["22131"] if year <= "2026"}, {str(year) for year in range(2017, 2024)})
        self.assertEqual({year for year in hamamatsu["22138"] if year <= "2026"}, {"2024", "2025", "2026"})

    def test_latest_year_matches_every_current_prefecture_file(self):
        index = json.loads((latest.PUBLISHED / "current.json").read_bytes())
        self.assertEqual(index["year"], self.index["throughYear"])
        self.assertEqual(index["archiveSha256"], self.index["sources"][-1]["archiveSha256"])
        year = str(index["year"])
        for prefecture in self.payloads:
            with self.subTest(prefecture=prefecture):
                current = json.loads((latest.PUBLISHED / "areas" / f"{prefecture}.json").read_bytes())
                expected = {
                    area: {use: {"pointCount": row["pointCount"], "medianYenPerM2": row["medianYenPerM2"]}
                           for use, row in uses.items()}
                    for area, uses in current["rows"].items()
                }
                historical = {area: years[year] for area, years in self.rows(prefecture).items() if year in years}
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
