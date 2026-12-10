from hashlib import sha256
import json
import lzma
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import xlrd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from housing_starts_source import RAW, original_bytes, read_workbook, retain_workbooks
from publish_housing_starts import (
    BUILDING_TYPE_FIELDS, FIELDS, REGISTRY, UNIT_FIELDS, build_release, check_sheet, identify_area,
    read_building_type_counts, read_count, read_geographies, read_rows,
)


class HousingStarts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archived = json.loads((RAW / "manifest.json").read_bytes())
        cls.geographies = read_geographies(REGISTRY)
        cls.inputs = {entry["year"]: entry for entry in cls.archived["files"]}
        cls.cases = {
            year: read_rows(read_workbook(RAW, cls.inputs[year]), year, cls.geographies)
            for year in (2012, 2016, 2022, 2024, 2025)
        }

    def test_source_counts_and_area_scope(self):
        areas, checks = self.cases[2025]
        self.assertEqual(len(areas), 1910)
        for code, name, kind, values in (
            ("00000", "全国計", "national", (91711, 251703)),
            ("01202", "函館市", "municipality", (0, 129)),
            ("01400", "倶知安町", "municipality", (16, 141)),
            ("13100", "特別区部", "special_ward_area", (17966, 53835)),
            ("13101", "千代田区", "special_ward", (655, 251)),
            ("14100", "横浜市", "designated_city", (5283, 9122)),
            ("14103", "西区", "designated_city_ward", (413, 595)),
            ("27000", "大阪", "prefecture", (15024, 35044)),
            ("27127", "北区", "designated_city_ward", (974, 1575)),
            ("27144", "西区", "designated_city_ward", (33, 341)),
        ):
            with self.subTest(code=code):
                row = areas[code]
                self.assertEqual((row["sourceAreaName"], row["geographyType"]), (name, kind))
                self.assertEqual(tuple(row[field] for field in UNIT_FIELDS), values)
        self.assertEqual(checks["checkedTotals"], {"nationalPrefectures": list(FIELDS), "tokyoSpecialWards": list(FIELDS)})
        self.assertEqual(checks["excludedAreaCounts"]["city_subtotal"], 48)
        for code in ("02300", "01300", "13360", "13380", "01695"):
            self.assertNotIn(code, areas)

    def test_floor_area_matches_original_cells_including_zero_and_extremes(self):
        for year, code, units, area in (
            (2025, "27127", (974, 1575), (96077, 63348)),
            (2025, "14103", (413, 595), (21749, 19517)),
            (2025, "01202", (0, 129), (0, 7178)),
            (2016, "13221", (8, 87), (78, 3092)),
            (2022, "01401", (0, 1), (0, 1256)),
        ):
            with self.subTest(year=year, code=code):
                areas, _ = self.cases[year]
                self.assertEqual(tuple(areas[code][field] for field in FIELDS), units + area)

    def test_rejects_an_unrecognized_floor_area_column(self):
        with xlrd.open_workbook(file_contents=read_workbook(RAW, self.inputs[2025]), on_demand=True) as workbook:
            sheet = workbook.sheet_by_index(0)
            original = sheet.cell_value
            with patch.object(sheet, "cell_value", side_effect=lambda row, col: "誤った列" if (row, col) == (6, 10)
                              else original(row, col)):
                with self.assertRaisesRegex(ValueError, "floor area column"):
                    check_sheet(sheet, 2025)

    def test_building_type_counts_cover_all_tenures_and_use_official_aggregates(self):
        areas, checks = self.cases[2025]
        for code, expected in (
            ("00000", (740667, 322087, 70013, 348567)),
            ("01304", (4, 4, 0, 0)),
            ("01517", (13, 1, 0, 12)),
            ("07545", (72, 22, 24, 26)),
            ("27127", (2585, 36, 0, 2549)),
            ("27144", (775, 378, 23, 374)),
        ):
            with self.subTest(code=code):
                self.assertEqual(areas[code]["buildingTypeCounts"], dict(zip(BUILDING_TYPE_FIELDS, expected)))
        totals = checks["buildingTypeCounts"]
        self.assertEqual(totals["checkedTotals"], {
            "nationalPrefectures": list(BUILDING_TYPE_FIELDS), "tokyoSpecialWards": list(BUILDING_TYPE_FIELDS),
        })
        self.assertEqual(totals["fullyCheckedDesignatedCityCount"], 20)
        self.assertEqual(totals["missingCounts"], dict.fromkeys(BUILDING_TYPE_FIELDS, 0))

    def test_building_type_column_and_addition_checks_preserve_blank_and_marker(self):
        with xlrd.open_workbook(file_contents=read_workbook(RAW, self.inputs[2025]), on_demand=True) as workbook:
            sheet = workbook.sheet_by_index(0)
            original = sheet.cell_value
            with patch.object(sheet, "cell_value", side_effect=lambda row, col: "別の建て方" if (row, col) == (5, 7)
                              else original(row, col)):
                with self.assertRaisesRegex(ValueError, "building type unit columns"):
                    check_sheet(sheet, 2025)
        cells = {
            3: xlrd.sheet.Cell(xlrd.XL_CELL_NUMBER, 1.0),
            5: xlrd.sheet.Cell(xlrd.XL_CELL_EMPTY, ""),
            7: xlrd.sheet.Cell(xlrd.XL_CELL_TEXT, "－"),
            9: xlrd.sheet.Cell(xlrd.XL_CELL_NUMBER, 0.0),
        }
        sheet = SimpleNamespace(name="fixture", cell=lambda row, col: cells[col])
        self.assertEqual(read_building_type_counts(sheet, 8, 2025, "01517", xlrd), {
            "totalUnits": 1, "detachedUnits": None, "rowHouseUnits": None, "apartmentUnits": 0,
            "sourceMarkers": {"rowHouseUnits": "－"},
        })
        cells[5] = cells[7] = cells[9]
        with self.assertRaisesRegex(ValueError, "building type counts do not reconcile"):
            read_building_type_counts(sheet, 8, 2025, "01517", xlrd)

    def test_preserves_historical_codes_and_same_name_wards(self):
        areas_2012, _ = self.cases[2012]
        areas_2024, _ = self.cases[2024]
        for code in ("03305", "11445", "12402", "43201"):
            self.assertEqual(areas_2012[code]["geographyType"], "municipality")
            self.assertNotIn(code, areas_2024)
        self.assertEqual(areas_2012["43100"]["geographyType"], "designated_city")
        self.assertEqual(areas_2012["22137"]["sourceAreaName"], "天竜区")
        self.assertNotIn("22140", areas_2012)
        self.assertNotIn("22137", areas_2024)
        self.assertEqual(areas_2024["22140"]["sourceAreaName"], "天竜区")
        self.assertEqual(identify_area("04216", "富谷市", 2016, self.geographies), "municipality")
        self.assertEqual(identify_area("40231", "那珂川市", 2018, self.geographies), "municipality")
        with self.assertRaisesRegex(ValueError, "unverified geography"):
            identify_area("04216", "富谷市", 2015, self.geographies)
        with self.assertRaisesRegex(ValueError, "unexpected historical"):
            identify_area("03305", "別の村", 2012, self.geographies)

    def test_preserves_zero_blank_and_text_markers(self):
        self.assertEqual(read_count(xlrd.sheet.Cell(xlrd.XL_CELL_NUMBER, 0.0), xlrd), (0, None))
        self.assertEqual(read_count(xlrd.sheet.Cell(xlrd.XL_CELL_EMPTY, ""), xlrd), (None, None))
        self.assertEqual(read_count(xlrd.sheet.Cell(xlrd.XL_CELL_TEXT, "..."), xlrd), (None, "..."))
        for value in (0.5, -1, float("inf")):
            with self.assertRaisesRegex(ValueError, "nonnegative whole"):
                read_count(xlrd.sheet.Cell(xlrd.XL_CELL_NUMBER, value), xlrd)

    def test_checks_source_year_and_original_checksum(self):
        entry = self.inputs[2025]
        data = read_workbook(RAW, entry)
        with self.assertRaisesRegex(ValueError, "calendar year"):
            read_rows(data, 2024, self.geographies)
        with self.assertRaisesRegex(ValueError, "original XLS size or SHA-256"):
            original_bytes(data[:-1] + bytes([data[-1] ^ 1]), entry, "revised.xls")

    def test_repacking_preserves_source_bytes(self):
        entry = self.inputs[2012]
        data = read_workbook(RAW, entry)
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            original = folder / "xls"
            original.mkdir()
            (original / "2012.xls").write_bytes(data)
            (original / "manifest.json").write_text(json.dumps({"files": [{**entry, "file": "2012.xls"}]}))
            destination = folder / "packed"
            retain_workbooks(original, destination)
            first = (destination / "2012.xls.xz").read_bytes()
            rebuilt = json.loads((destination / "manifest.json").read_bytes())["files"][0]
            self.assertEqual(read_workbook(destination, rebuilt), data)
            self.assertEqual(rebuilt["sha256"], sha256(data).hexdigest())
            self.assertEqual(lzma.decompress(first), data)
            retain_workbooks(original, destination)
            self.assertEqual((destination / "2012.xls.xz").read_bytes(), first)

    def test_source_revision_replaces_only_the_staged_year(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            original, target = folder / "xls", folder / "packed"
            original.mkdir()
            first, second = self.archived["files"][:2]
            for entry in (first, second):
                year = entry["year"]
                (original / f"{year}.xls").write_bytes(read_workbook(RAW, entry))
            (original / "manifest.json").write_text(json.dumps({
                "files": [{**entry, "file": f"{entry['year']}.xls"} for entry in (first, second)],
            }))
            retain_workbooks(original, target)
            untouched = (target / "2013.xls.xz").read_bytes()
            original_raw = (original / "2012.xls").read_bytes()
            revised = original_raw[:-1] + bytes([original_raw[-1] ^ 1])
            (original / "2012.xls").write_bytes(revised)
            (original / "manifest.json").write_text(json.dumps({
                "files": [{**first, "file": "2012.xls", "sha256": sha256(revised).hexdigest()}],
            }))
            retain_workbooks(original, target)
            updated = json.loads((target / "manifest.json").read_bytes())["files"]
            self.assertEqual(read_workbook(target, updated[0]), revised)
            self.assertEqual(updated[1], second)
            self.assertEqual((target / "2013.xls.xz").read_bytes(), untouched)

    def test_revision_changes_one_shard_and_release_identity(self):
        original = self.inputs[2012]
        dataset = {**self.archived, "files": [original]}
        areas, verification = self.cases[2012]
        code = "27127"
        revised = {**areas, code: {**areas[code], "condoForSaleFloorAreaM2": areas[code]["condoForSaleFloorAreaM2"] + 1}}
        with TemporaryDirectory() as directory:
            raw = Path(directory)
            (raw / "manifest.json").write_text(json.dumps(dataset))
            with patch("publish_housing_starts.read_workbook", return_value=b"source"), \
                    patch("publish_housing_starts.read_rows", return_value=(areas, verification)):
                previous, before = build_release(raw)
                self.assertEqual((previous, before), build_release(raw))
            dataset["files"] = [{**original, "sha256": "1" * 64}]
            (raw / "manifest.json").write_text(json.dumps(dataset))
            with patch("publish_housing_starts.read_workbook", return_value=b"corrected source"), \
                    patch("publish_housing_starts.read_rows", return_value=(revised, verification)):
                current, after = build_release(raw)
            self.assertEqual(current["unit"], "戸")
            self.assertEqual(current["floorAreaUnit"], "㎡")
            self.assertIn("床面積の合計", current["methods"]["floorArea"])
            self.assertNotEqual(previous["version"], current["version"])
            self.assertEqual(set(before), set(after))
            self.assertEqual([code for code in before if before[code] != after[code]], ["27127"])
            self.assertEqual(current["yearlyVerification"][0]["archiveSha256"], "1" * 64)
            self.assertEqual(current["sha256"][code], sha256(after[code]).hexdigest())
            self.assertEqual(current["areas"][code], f"versions/{current['version']}/{code}.json")


if __name__ == "__main__":
    unittest.main()
