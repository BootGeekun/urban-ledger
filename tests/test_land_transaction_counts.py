"""Check monthly municipal land transaction publication against retained source data."""

from hashlib import sha256
import json
from pathlib import Path
from shutil import copytree
import sys
from tempfile import TemporaryDirectory
import unittest

import xlrd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_land_transaction_counts as land


class LandTransactionCountsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = land.read_manifest()
        cls.current = json.loads((land.PUBLISHED / "current.json").read_bytes())
        cls.editions = {edition["year"]: edition for edition in cls.manifest["editions"]}

    def area(self, code):
        return json.loads((land.PUBLISHED / self.current["areas"][code]["path"]).read_bytes())

    def site_version(self, record):
        return sha256(land.json_bytes({key: value for key, value in record.items() if key != "version"})).hexdigest()

    def test_regenerates_retained_release_offline(self):
        self.assertEqual(land.publish(verify=True), self.current)
        self.assertEqual(self.current["from"], "2005-04")
        self.assertGreaterEqual(self.current["through"], "2026-02")
        self.assertGreaterEqual(len(self.current["areas"]), 2728)
        self.assertEqual(self.current["version"], self.site_version(self.current))
        self.assertEqual(self.current["terms"], land.TERMS)
        self.assertEqual(self.current["source"], land.SOURCE)
        self.assertEqual(self.current["sources"][0]["sha256"], self.editions[2005]["sha256"])

    def test_covers_source_month_columns_for_partial_and_full_years(self):
        for year, first, end, sheet in (
            (2005, "2005-04", "2005-12", "2005のクロス集計"),
            (2019, "2019-01", "2019-12", "2020年5月公開時点データ_2019_のクロス集計"),
        ):
            with self.subTest(year=year):
                table = land.read_workbook(land.edition_payload(land.RAW, self.editions[year]), year)
                self.assertEqual((table.months[0], table.months[-1], table.sheet_name), (first, end, sheet))
                self.assertEqual({area.prefecture_code for area in table.areas.values()}, land.PREFECTURES)
        monthly = [record["month"] for record in self.current["months"]]
        expected = [f"{year}-{month:02d}" for year in self.editions for month in range(1, 13)
                    if self.current["from"] <= f"{year}-{month:02d}" <= self.current["through"]]
        self.assertEqual(monthly, expected)

    def test_preserves_source_rows_for_collisions_and_renames(self):
        naka = {row["month"]: row for row in self.area("08226")["rows"]}
        self.assertIsNone(naka["2005-04"]["transactionCount"])
        self.assertEqual(naka["2005-04"]["missingReason"], "ambiguousSourceRows")
        self.assertEqual({row["sourceAreaName"]: row["transactionCount"]
                          for row in naka["2005-04"]["sourceRows"]}, {"稲敷市": 31, "那珂市": 4})
        self.assertIsNone(naka["2005-05"]["transactionCount"])
        self.assertEqual(naka["2005-07"]["transactionCount"], 40)
        maebaru = self.area("40222")
        self.assertEqual((maebaru["areaName"], maebaru["through"]), ("前原市", "2009-12"))
        self.assertIsNone(maebaru["rows"][-1]["transactionCount"])
        self.assertEqual(self.area("40230")["areaName"], "糸島市")
        tanba = self.area("28221")
        rows = {row["month"]: row for row in tanba["rows"]}
        self.assertEqual(tanba["areaName"], "丹波篠山市")
        self.assertEqual(rows["2018-12"]["sourceAreaName"], "篠山市")
        self.assertEqual(rows["2019-05"]["transactionCount"], 35)
        self.assertEqual({row["sourceAreaName"] for row in rows["2019-05"]["sourceRows"]},
                         {"篠山市", "丹波篠山市"})
        self.assertEqual(rows["2019-05"]["reconciliation"]["sourceAreaName"], "丹波篠山市")
        self.assertEqual(rows["2019-06"]["transactionCount"], 49)

    def test_regional_reference_resolves_only_pinned_aliases_and_months(self):
        reference = land.read_reconciliations(land.RAW, self.manifest["reconciliation"])
        self.assertEqual(sum(parts is not None for parts, _, _ in reference.values()), 38)
        first = self.area("12410")
        rows = {row["month"]: row for row in first["rows"]}
        january = rows["2007-01"]
        self.assertEqual(january["transactionCount"], 58)
        self.assertEqual(january["reconciliation"], {
            "url": "https://www.mlit.go.jp/common/001303312.xls",
            "sha256": "5bdde49c59f9a874b35ecc82df8ddd77786994562e953494e36895a7e8dca3af",
            "sheet": "千葉県", "sourceRow": 52, "sourceAreaName": "横芝光町",
        })
        self.assertEqual(first["source"], land.SOURCE)
        self.assertEqual(first["editing"], land.EDITING)
        self.assertNotIn("reconciliation", rows["2007-07"])
        for code, month in (("08226", "2005-04"), ("12381", "2006-03"), ("04215", "2008-06"),
                            ("40222", "2009-12"), ("12402", "2012-12")):
            with self.subTest(code=code, month=month):
                row = next(row for row in self.area(code)["rows"] if row["month"] == month)
                self.assertIsNone(row["transactionCount"])
                self.assertEqual(row["missingReason"], "ambiguousSourceRows")
                self.assertNotIn("reconciliation", row)
        with self.assertRaisesRegex(ValueError, "disagrees with the municipal workbook"):
            land.reconcile_row({**january, "missingReason": "ambiguousSourceRows", "sourceRows": []},
                               "12410", reference)

    def test_provisional_regional_values_are_separate_from_the_municipal_series(self):
        for code, other in (("27127", 244), ("27144", 92)):
            row = next(row for row in self.area(code)["rows"] if row["month"] == "2026-02")
            source = self.editions[2026]
            original = land.read_workbook(land.edition_payload(land.RAW, source), 2026)
            self.assertEqual(row["transactionCount"], original.areas[code].rows[1]["transactionCount"])
            self.assertEqual(row["regionalComparison"]["transactionCount"], other)
            self.assertTrue(row["regionalComparison"]["url"].endswith("/002026328.xls"))
        payload = (land.PUBLISHED / "areas/27127.json").read_bytes()
        self.assertEqual(len(payload.splitlines()), len(self.area("27127")["rows"]) + 2)

    def test_retains_designated_city_changes_with_original_codes(self):
        first = self.area("01101")
        self.assertEqual((first["prefectureCode"], first["geographyType"]), ("01", "designated_city_ward"))
        self.assertEqual(first["rows"][0], {"month": "2005-04", "transactionCount": 608})
        self.assertEqual(self.area("13101")["geographyType"], "special_ward")
        self.assertEqual(self.area("27127")["areaName"], "大阪市北区")
        sakai = self.area("27201")
        self.assertEqual((sakai["areaName"], sakai["lastReportedMonth"]), ("堺市", "2006-03"))
        self.assertEqual(sakai["rows"][-1]["missingReason"], "sourceBlank")
        self.assertEqual(self.area("27144")["firstReportedMonth"], "2006-04")
        self.assertEqual(self.area("22137")["lastReportedMonth"], "2023-12")
        self.assertEqual(self.area("22140")["firstReportedMonth"], "2024-01")

    def test_distinguishes_zero_blank_and_source_marker(self):
        zero = land.read_count(xlrd.sheet.Cell(xlrd.XL_CELL_NUMBER, 0.0), xlrd)
        blank = land.read_count(xlrd.sheet.Cell(xlrd.XL_CELL_EMPTY, ""), xlrd)
        marker = land.read_count(xlrd.sheet.Cell(xlrd.XL_CELL_TEXT, "…"), xlrd)
        counts, markers = map(tuple, zip(zero, blank, marker, strict=True))
        table = land.area_table(2025, "01101", [land.SourceRow("札幌市中央区", counts, markers)],
                                ("2025-01", "2025-02", "2025-03"))
        first, second, third = table.rows
        self.assertEqual(first["transactionCount"], 0)
        self.assertNotIn("missingReason", first)
        self.assertIsNone(second["transactionCount"])
        self.assertEqual(second["missingReason"], "sourceBlank")
        self.assertIsNone(third["transactionCount"])
        self.assertEqual((third["missingReason"], third["sourceMarker"]), ("sourceMarker", "…"))
        for invalid in (-1.0, 1.5):
            with self.assertRaisesRegex(ValueError, "nonnegative whole count"):
                land.read_count(xlrd.sheet.Cell(xlrd.XL_CELL_NUMBER, invalid), xlrd)

    def test_month_summary_commits_to_source_values_and_labels(self):
        target = "2005-04"
        digest = sha256()
        reported, total = 0, 0
        for code in self.current["areas"]:
            area = self.area(code)
            row = next((row for row in area["rows"] if row["month"] == target), None)
            if row is None:
                continue
            if "sourceRows" not in row:
                row.setdefault("sourceAreaName", area["areaName"])
            digest.update(land.json_bytes({"areaCode": code, **row}))
            if row["transactionCount"] is not None:
                reported += 1
                total += row["transactionCount"]
        self.assertEqual(self.current["months"][0], {
            "month": target, "sha256": digest.hexdigest(), "reportedAreas": reported, "totalCount": total,
        })

    def test_thin_prefecture_catalogs_cover_every_area(self):
        entries = {}
        self.assertEqual(set(self.current["catalogs"]), land.PREFECTURES)
        for code, info in self.current["catalogs"].items():
            payload = (land.PUBLISHED / info["path"]).read_bytes()
            self.assertLess(len(payload), 512 * 1024)
            self.assertEqual(sha256(payload).hexdigest(), info["sha256"])
            catalog = json.loads(payload)
            self.assertEqual(catalog["prefectureCode"], code)
            self.assertEqual(catalog["source"], land.SOURCE)
            self.assertEqual(catalog["version"], info["version"])
            self.assertEqual(catalog["version"], self.site_version(catalog))
            self.assertTrue(all(area["prefectureCode"] == code for area in catalog["areas"].values()))
            entries.update(catalog["areas"])
        self.assertEqual(entries, self.current["areas"])

    def test_source_reader_rejects_wrong_year_and_corrupt_excel(self):
        original = land.edition_payload(land.RAW, self.editions[2005])
        with self.assertRaisesRegex(ValueError, "month columns"):
            land.read_workbook(original, 2006)
        with self.assertRaisesRegex(ValueError, "invalid MLIT municipal workbook"):
            land.read_workbook(land.WORKBOOK_MAGIC + b"broken", 2005)
        self.assertEqual(land.municipality_code(1101.0), "01101")
        self.assertEqual(land.municipality_code("０１１０１"), "01101")
        with self.assertRaisesRegex(ValueError, "Expected a municipality"):
            land.municipality_code("01000")

    def test_archives_previous_edition_and_checks_raw_inventory(self):
        with TemporaryDirectory() as directory:
            raw = Path(directory) / "raw"
            copytree(land.RAW, raw)
            first = self.editions[2005]
            original = land.edition_payload(raw, first)
            updated = original + bytes(512)
            edition = land.source_edition(2005, first["url"], updated)
            (raw / edition["file"]).write_bytes(updated)
            with self.assertRaisesRegex(ValueError, "workbooks differ from the raw manifest"):
                land.build_release(raw)
            manifest = {
                **self.manifest, "editions": [edition, *self.manifest["editions"][1:]],
                "history": [*self.manifest["history"], first],
            }
            (raw / "manifest.json").write_bytes(land.json_bytes(manifest))
            self.assertEqual(land.read_manifest(raw), manifest)
            changed = json.loads(land.build_release(raw)["current.json"])
            self.assertEqual(changed["sources"][0]["sha256"], edition["sha256"])
            self.assertEqual(changed["archivedSources"][-1]["sha256"], first["sha256"])
            self.assertEqual(changed["months"], self.current["months"])
            self.assertEqual(changed["areas"], self.current["areas"])
            (raw / first["file"]).write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
            with self.assertRaisesRegex(ValueError, "SHA-256 differs"):
                land.build_release(raw)


if __name__ == "__main__":
    unittest.main()
