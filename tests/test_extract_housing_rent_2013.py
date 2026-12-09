from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import extract_housing_rent_2013 as rent


class Sheet:
    name = "B203"
    ncols = 32
    nrows = 59

    def __init__(self):
        self.rows = [[""] * self.ncols for _ in range(self.nrows)]
        self.rows[3][8:10] = ["第84表　", rent.TABLE_TITLE]
        self.rows[7][30] = "１か月当たり家賃(円)"
        self.rows[9][31] = "家賃0円を\n含まない"
        self.rows[17][7] = "127   北　　区"
        labels = [
            ("民 営 借 家 (専用住宅) 総 数", "52-Q"), ("一 戸 建", "7-A"), ("長 屋 建", "7-B"),
            ("共 同 住 宅 (木 造)", "7-C1"), ("共 同 住 宅 (非 木 造)", "7-C2"), ("その他", "Others"),
        ]
        floor_labels = ["29 ㎡ 以下", "30 ～ 49㎡", "50 ～ 69", "70 ～ 99", "100 ～ 149", "150㎡ 以上"]
        floors = list(zip(floor_labels, ["and under", "", "", "", "", "and over"]))
        for group, pair in enumerate(labels):
            start = 1 + group * 8
            rows = [pair] if group == 5 else [pair, *floors, ("１住宅当たり 延べ面積(㎡)", "AV-2")]
            for offset, (name, short_name) in enumerate(rows):
                number = start + offset
                row = self.rows[17 + number]
                row[0], row[1], row[5], row[7], row[8], row[31] = "203", "2712756    ", float(number), name, short_name, "-"
        self.rows[18][30:32] = [69821.0, 70246.0]
        self.rows[20][30:32] = [76750.0, 77227.0]
        self.rows[23][31] = 0.0
        self.rows[24][31] = ""

    def cell_value(self, row, column):
        return self.rows[row][column]

    def row_values(self, row):
        return self.rows[row]


class ExtractTable84Test(unittest.TestCase):
    def test_reads_only_official_means_and_retains_geography_and_markers(self):
        [(code, annual)] = list(rent.extract_sheet(Sheet(), "27"))
        self.assertEqual(code, "27127")
        self.assertEqual((annual["year"], annual["areaName"], annual["areaTypeCode"], annual["sourceAreaIdentifier"]),
                         (2013, "北区", "0", "2712756"))
        self.assertEqual(annual["values"]["0"], {
            "0": 70246, "1": "-", "2": 77227, "3": "-", "4": "-", "5": 0, "6": None,
        })
        self.assertEqual(annual["values"]["5"], {"0": "-"})
        self.assertEqual(sum(map(len, annual["values"].values())), 36)

    def test_rejects_misaligned_area_categories_and_the_other_measure_column(self):
        for row, column, value, pattern in [
            (18, 1, "1410356", "geographic code"),
            (20, 7, "50 ～ 69", "floor-area code"),
            (25, 31, 35.6, "average-area row"),
            (9, 31, "家賃0円を含む", "rent definition"),
            (20, 31, "x", "unexpected nonzero-rent mean"),
        ]:
            with self.subTest(row=row, column=column):
                sheet = Sheet()
                sheet.rows[row][column] = value
                with self.assertRaisesRegex(ValueError, pattern):
                    list(rent.extract_sheet(sheet, "27"))

    def test_archive_hash_is_checked_before_workbook_parsing(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            name = "table-84-27-000028113354.xls"
            entry = {
                "prefectureCode": "27", "statInfId": "000028113354", "archive": name,
                "archiveSource": rent.DOWNLOAD + "?statInfId=000028113354&fileKind=0",
                "archiveBytes": 5, "archiveSha256": "0" * 64,
            }
            with self.assertRaisesRegex(ValueError, f"Missing source workbook.*{name}"):
                rent.read_archive(path, entry)
            (path / name).write_bytes(b"wrong")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                rent.read_archive(path, entry)


if __name__ == "__main__":
    unittest.main()
