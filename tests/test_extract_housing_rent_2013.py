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
        self.rows[7][9:11] = ["総　数", "１か月当たり家賃"]
        self.rows[7][30] = "１か月当たり家賃(円)"
        self.rows[9][10:30] = [
            "0円", "1～5,000円\n未満", "5,000\n～10,000", "10,000～15,000", "15,000～20,000",
            "20,000～25,000", "25,000～30,000", "30,000～40,000", "40,000～50,000", "50,000～60,000",
            "60,000～70,000", "70,000～80,000", "80,000～90,000", "90,000～100,000", "100,000～110,000",
            "110,000～120,000", "120,000～150,000", "150,000～200,000", "200,000円\n以上", "不　詳",
        ]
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
        self.rows[20][9:14] = [1000.0, 10.0, "-", "", 0.0]
        self.rows[20][29] = 100.0
        self.rows[23][31] = 0.0
        self.rows[24][31] = ""

    def cell_value(self, row, column):
        return self.rows[row][column]

    def row_values(self, row):
        return self.rows[row]


class ExtractTable84Test(unittest.TestCase):
    def test_reads_official_means_and_counts_and_retains_geography_and_markers(self):
        [(code, annual)] = list(rent.extract_sheet(Sheet(), "27"))
        self.assertEqual(code, "27127")
        self.assertEqual((annual["year"], annual["areaName"], annual["areaTypeCode"], annual["sourceAreaIdentifier"]),
                         (2013, "北区", "0", "2712756"))
        self.assertEqual(annual["values"]["0"], {
            "0": 70246, "1": "-", "2": 77227, "3": "-", "4": "-", "5": 0, "6": None,
        })
        self.assertEqual(annual["values"]["5"], {"0": "-"})
        self.assertEqual(sum(map(len, annual["values"].values())), 36)
        self.assertEqual(annual["rentBandCounts"]["0"]["2"], [1000, 10, "-", None, 0, *([None] * 15), 100])
        self.assertEqual(annual["rentBandCounts"]["5"], {"0": [None] * 21})

    def test_rejects_misaligned_area_categories_and_the_other_measure_column(self):
        for row, column, value, pattern in [
            (18, 1, "1410356", "geographic code"),
            (20, 7, "50 ～ 69", "floor-area code"),
            (25, 31, 35.6, "average-area row"),
            (9, 31, "家賃0円を含む", "rent definition"),
            (9, 24, "90,000～100,000", "rent band count headers"),
            (20, 12, 12.5, "Unexpected rent band count"),
            (20, 12, 1010.0, "Rent band count exceeds the published total"),
            (20, 31, "x", "unexpected nonzero-rent mean"),
        ]:
            with self.subTest(row=row, column=column):
                sheet = Sheet()
                sheet.rows[row][column] = value
                with self.assertRaisesRegex(ValueError, pattern):
                    list(rent.extract_sheet(sheet, "27"))

    def test_rounding_and_unpublished_counts_are_preserved(self):
        for total, published_total in ((1000.0, 1000), ("-", "-"), ("", None)):
            with self.subTest(total=total):
                sheet = Sheet()
                sheet.rows[20][9:12] = [total, 550.0, 460.0]
                [(_, annual)] = list(rent.extract_sheet(sheet, "27"))
                self.assertEqual(annual["rentBandCounts"]["0"]["2"][:3], [published_total, 550, 460])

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
