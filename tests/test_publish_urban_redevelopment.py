from collections import Counter
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_urban_redevelopment as redevelopment
from publish_retail_rent import verify_flat, write_flat


class UrbanRedevelopment(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index, cls.payloads = redevelopment.build_release(redevelopment.RAW)
        cls.national = json.loads(cls.payloads["00000"])["rows"]

    def test_regeneration_verifies_the_complete_publication(self):
        verify_flat(redevelopment.PUBLISHED, self.index, self.payloads)
        with TemporaryDirectory() as temp:
            target = Path(temp)
            write_flat(target, self.index, self.payloads)
            second_index, second_payloads = redevelopment.build_release(redevelopment.RAW)
            verify_flat(target, second_index, second_payloads)
        self.assertEqual(self.index["archiveSha256"], "a78bf762e1d3250ec478b092c003806b821b714dba58304da8155236206a1d77")
        self.assertEqual(self.index["counts"], {
            "districtCount": 1146, "sourceCityCount": 303,
            "publishedAreaCount": 302, "jointDistrictCount": 1,
        })
        self.assertEqual([row["sourceRow"] for row in self.national], list(range(65, 1211)))
        for code, payload in self.payloads.items():
            self.assertEqual(self.index["areas"][code], f"versions/{self.index['version']}/{code}.json")
            self.assertEqual(self.index["sha256"][code], sha256(payload).hexdigest())

    def test_prefecture_counts_distinguish_absent_source_rows(self):
        totals = self.index["prefectureCounts"]
        self.assertEqual(len(totals), 47)
        self.assertEqual(sum(row["districtCount"] for row in totals.values()), 1146)
        self.assertEqual(sum(row["cityCount"] for row in totals.values()), 303)
        self.assertEqual({code for code, row in totals.items() if row["sourceRow"] is None}, {"31000", "39000"})
        self.assertEqual(totals["31000"], {"name": "鳥取県", "cityCount": 0, "districtCount": 0, "sourceRow": None})
        self.assertEqual(totals["13000"], {"name": "東京都", "cityCount": 39, "districtCount": 283, "sourceRow": 31})

    def test_local_shards_project_every_national_row_to_its_official_areas(self):
        by_row = {row["sourceRow"]: row for row in self.national}
        observed = Counter()
        for code, payload in self.payloads.items():
            if code == "00000":
                continue
            local = json.loads(payload)
            self.assertEqual(local["areaCode"], code)
            for row in local["rows"]:
                self.assertIn(code, row["areaCodes"])
                self.assertEqual(row, by_row[row["sourceRow"]])
                observed[row["sourceRow"], code] += 1
        self.assertEqual(observed, Counter((number, code) for number, row in by_row.items() for code in row["areaCodes"]))
        self.assertEqual(by_row[583]["areaCodes"], ["13108", "13123"])
        self.assertEqual(by_row[583]["name"], "亀戸・大島・小松川地区")
        self.assertEqual(by_row[583]["sourceCity"], "江東区・江戸川区")
        self.assertEqual([row["areaCodes"] for row in self.national if row["name"] == "中町"], [["06204"], ["14206"]])
        self.assertEqual(json.loads(self.payloads["01631"])["areaName"], "河東郡音更町")
        self.assertIn("01100", self.payloads)
        self.assertNotIn("01101", self.payloads)

    def test_published_text_preserves_the_original_cell_values(self):
        _, original = redevelopment.read_edition(redevelopment.RAW)
        for row in self.national:
            values = original[row["sourceRow"] - 1]
            for field, (column, _) in redevelopment.COLUMNS.items():
                self.assertEqual(row[field], values[column] if values[column] is not None else "")
        by_row = {row["sourceRow"]: row for row in self.national}
        self.assertEqual((by_row[154]["name"], by_row[154]["type"], by_row[154]["completionOrPlanned"]), ("0", "0", ""))
        self.assertEqual(by_row[1205]["completionOrPlanned"], "R２年.８.31 ")
        self.assertEqual(by_row[1205]["remarks"], "南工区完了 H24.4\n北工区完了 H30.9")

    def test_rejects_changed_source_bytes(self):
        manifest = (redevelopment.RAW / "manifest.json").read_bytes()
        name = json.loads(manifest)["file"]
        original = (redevelopment.RAW / name).read_bytes()
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "manifest.json").write_bytes(manifest)
            (folder / name).write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                redevelopment.read_edition(folder)

    def test_accepts_a_reviewed_correction_with_different_source_counts_and_prefecture_rows(self):
        entry, original_rows = redevelopment.read_edition(redevelopment.RAW)
        blank = [None] * entry["worksheet_max_column"]
        rows = [list(row) for row in original_rows[:18]]
        rows[5][3], rows[5][6] = 2, 3
        for row in rows[7:17]:
            row[3], row[6] = 0, 0
        rows[7][3], rows[7][6] = 1, 2
        rows[13][3], rows[13][6] = 1, 1
        hokkaido = list(original_rows[18])
        hokkaido[3], hokkaido[6] = 1, 2
        tottori = blank.copy()
        tottori[0], tottori[1], tottori[3], tottori[6] = "鳥取県", "計", 1, 1
        rows.extend([hokkaido, tottori, blank])
        rows.extend(list(row) for row in original_rows[64:66])
        project = list(original_rows[64])
        project[0:3] = ["鳥取県", "鳥取", "鳥取市"]
        project[5] = "検証用地区"
        rows.append(project)

        # Use a small synthetic worksheet at the XLS parser boundary. Real workbook parsing is tested above.
        fixture = b"synthetic corrected worksheet"
        revised = {**entry, "correctedOn": "2026-12-01", "file": "districts-corrected-2026-12-01.xls",
                   "archiveBytes": len(fixture), "archiveSha256": sha256(fixture).hexdigest(),
                   "worksheet_max_row": len(rows), "archiveSource": redevelopment.MLIT + "content/000000001.xls"}
        del revised["previousAsOf"]
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            previous = (redevelopment.RAW / "manifest.json").read_bytes()
            archived = (redevelopment.RAW / entry["file"]).read_bytes()
            (folder / entry["file"]).write_bytes(archived)
            (folder / revised["file"]).write_bytes(fixture)
            manifest = folder / "manifest.json"
            manifest.write_bytes(previous)
            self.assertEqual(redevelopment.read_edition(folder)[0], entry)

            manifest.write_text(json.dumps(revised))
            with patch.object(redevelopment, "xls_rows", return_value=rows) as parse_xls:
                result, shards = redevelopment.build_release(folder)
                parse_xls.assert_called_once_with(fixture, revised)
            self.assertEqual(result["correctedOn"], revised["correctedOn"])
            self.assertEqual(result["counts"], {
                "districtCount": 3, "sourceCityCount": 2, "publishedAreaCount": 2, "jointDistrictCount": 0,
            })
            self.assertEqual(result["prefectureCounts"]["31000"]["sourceRow"], 20)
            self.assertIn("31201", shards)
            self.assertEqual((folder / entry["file"]).read_bytes(), archived)

            with patch.object(redevelopment, "xls_rows", return_value=rows[:-1]):
                with self.assertRaisesRegex(ValueError, "national totals"):
                    redevelopment.build_release(folder)
            rows[2][17] = "7.3.30現在"
            with patch.object(redevelopment, "xls_rows", return_value=rows):
                with self.assertRaisesRegex(ValueError, "reference date"):
                    redevelopment.build_release(folder)

    def test_rejects_an_unmatched_geography_duplicate_and_inconsistent_subtotals(self):
        entry, original = redevelopment.read_edition(redevelopment.RAW)
        for changes, error in (
            ([(64, 2, "札幌市中央区")], "Unmatched"),
            ([(65, column, value) for column, value in enumerate(original[64]) if column != 3], "Duplicate"),
            ([(18, 6, original[18][6] - 1), (19, 6, original[19][6] + 1)], "official subtotal"),
        ):
            rows = [list(row) for row in original]
            for row, column, value in changes:
                rows[row][column] = value
            with self.subTest(error=error), patch.object(redevelopment, "read_edition", return_value=(entry, rows)):
                with self.assertRaisesRegex(ValueError, error):
                    redevelopment.build_release(redevelopment.RAW)

    def test_previous_original_metadata_and_only_changed_old_cells_are_published(self):
        comparison = self.index["comparison"]
        self.assertEqual((comparison["eligibleDistrictCount"], comparison["changedDistrictCount"],
                          comparison["changedAreaCount"]), (1119, 47, 28))
        previous = self.index["previousEdition"]
        self.assertEqual(previous["asOf"], "2024-03-31")
        self.assertEqual(previous["correctedOn"], "2026-08-13")
        self.assertEqual(previous["archiveSha256"], "19924edc35fd18b032b7ba3d05083ef7b0b5037f3ef1093cd63ca1e0e0a3811a")
        self.assertEqual(previous["archiveBytes"], 454144)
        _, older = redevelopment.read_edition(redevelopment.RAW.parent / previous["asOf"], previous["asOf"])
        self.assertEqual(sum("previous" in row for row in self.national), 47)
        for row in self.national:
            change = row.get("previous")
            if not change:
                continue
            original_cells = older[change["sourceRow"] - 1]
            for field, value in change["fields"].items():
                self.assertIn(field, redevelopment.DIFFERENCE_FIELDS)
                self.assertEqual(value, original_cells[redevelopment.COLUMNS[field][0]])
                self.assertNotEqual(value, row[field])
        sapporo = json.loads(self.payloads["01100"])["rows"]
        odori = next(row for row in sapporo if row["name"] == "大通西４南地区")
        self.assertEqual(odori["previous"], {"sourceRow": 79, "fields": {"completionOrPlanned": "R11.3.31"}})
        self.assertEqual(odori["completionOrPlanned"], "R12.3.31")
        self.assertEqual(odori["sourceRow"], 67)

    def test_comparison_requires_exact_unique_candidates_and_clear_historical_identity(self):
        old = dict(sourceRow=65, sourcePrefecture="札幌用県", sourceCity="検証市", name="第1地区",
                   areaCodes=["01100"], type="第1種", initialDecision="R4.3.31",
                   lastChange="", completionOrPlanned="R7.3予定", remarks="原文\n補記")
        updated = dict(old, sourceRow=66, lastChange="R5.8.1", remarks="")
        as_of = date(2024, 3, 31)
        candidates = [
            ([], updated),
            ([old], dict(updated, name="第１地区")),
            ([old, dict(old, name="第１地区")], updated),
            ([old], dict(updated, areaCodes=["01100", "04100"])),
            ([old], dict(updated, type="第2種")),
            ([dict(old, initialDecision="")], dict(updated, initialDecision="")),
            ([dict(old, initialDecision="H31.5.1")], dict(updated, initialDecision="H31.5.1")),
            ([dict(old, initialDecision="R6.4.1")], dict(updated, initialDecision="R6.4.1")),
        ]
        for previous, current in candidates:
            comparison = redevelopment.attach_previous_differences(previous, [current], as_of)
            self.assertEqual(comparison["eligibleDistrictCount"], 0)
            self.assertNotIn("previous", current)
        comparison = redevelopment.attach_previous_differences([old], [updated], as_of)
        self.assertEqual(comparison["changedDistrictCount"], 1)
        self.assertEqual(updated["previous"], {"sourceRow": 65, "fields": {"lastChange": "", "remarks": "原文\n補記"}})
