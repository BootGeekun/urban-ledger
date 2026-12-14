from io import BytesIO
from pathlib import Path
import sys
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import kinki_station_prices as stations


YEAR = 2041
CONDO_PATH = "架空資料/Ⅰ．表23　中古マンション　沿線駅.xlsx"
LAND_PATH = "架空資料/Ⅰ．表26　土地　沿線駅.xlsx"
SHEET_NS = stations.MAIN_NS


def archive(members):
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as zipped:
        for name, data in members:
            zipped.writestr(name, data)
    return output.getvalue()


def workbook(table, rows, year=YEAR, price_header="価格\n（万円）", formula=False):
    _, number, label, tail = table
    content = {
        2: (None, f"表{number}　{label}の沿線・駅別成約状況［{year}年度］"),
        4: (None, "沿線名", "駅　名", "件数\n(件)", "㎡単価\n(万円)", price_header, *tail),
        **{index: (None, *values) for index, values in enumerate(rows, 5)},
    }
    book = ET.Element(SHEET_NS + "workbook")
    sheets = ET.SubElement(book, SHEET_NS + "sheets")
    ET.SubElement(sheets, SHEET_NS + "sheet", {
        "name": f"表{number}", stations.OFFICE_NS + "id": "rId1",
    })
    relations = ET.Element(stations.PACKAGE_NS + "Relationships")
    ET.SubElement(relations, stations.PACKAGE_NS + "Relationship", {
        "Id": "rId1",
        "Type": stations.OFFICE_NS[1:-1] + "/worksheet",
        "Target": "worksheets/sheet1.xml",
    })

    sheet = ET.Element(SHEET_NS + "worksheet")
    data = ET.SubElement(sheet, SHEET_NS + "sheetData")
    shared = ET.Element(SHEET_NS + "sst")
    for index, values in content.items():
        row = ET.SubElement(data, SHEET_NS + "row", {"r": str(index)})
        for column, value in zip("ABCDEFGHI", values):
            if value is None:
                continue
            cell = ET.SubElement(row, SHEET_NS + "c", {"r": f"{column}{index}"})
            if isinstance(value, str):
                cell.set("t", "s")
                text = ET.SubElement(shared, SHEET_NS + "si")
                ET.SubElement(text, SHEET_NS + "t").text = value
                ET.SubElement(cell, SHEET_NS + "v").text = str(len(shared) - 1)
            else:
                if formula and column == "D" and index == 5:
                    ET.SubElement(cell, SHEET_NS + "f").text = "1+1"
                ET.SubElement(cell, SHEET_NS + "v").text = str(value)
    return archive([
        ("xl/workbook.xml", ET.tostring(book)),
        ("xl/_rels/workbook.xml.rels", ET.tostring(relations)),
        ("xl/worksheets/sheet1.xml", ET.tostring(sheet)),
        ("xl/sharedStrings.xml", ET.tostring(shared)),
    ])


def reports(condo=(), extra=(), **condo_options):
    land = [("仮想線", "見本駅", 2, 12.75, 2300, 220)]
    return archive([
        (CONDO_PATH, workbook(stations.TABLES[0], condo, **condo_options)),
        (LAND_PATH, workbook(stations.TABLES[1], land)),
        *extra,
    ])


class KinkiStationPricesTest(unittest.TestCase):
    def test_preserves_distinct_and_repeated_station_rows(self):
        data = reports([
            ("架空線", "見本駅", 3, 27.5, 1700, 58.5, 21.5),
            (None, "見本駅", 1, "", None, None, ""),
            ("別の架空線", "見本駅", 2, 12, 800, 42, None),
        ])

        rows = stations.parse_archive(data, YEAR)

        self.assertEqual([(row["propertyType"], row["line"], row["station"]) for row in rows], [
            ("condo", "架空線", "見本駅"), ("condo", "架空線", "見本駅"),
            ("condo", "別の架空線", "見本駅"), ("land", "仮想線", "見本駅"),
        ])
        self.assertEqual(rows[0], {
            "fiscalYear": YEAR, "propertyType": "condo", "line": "架空線", "station": "見本駅",
            "count": 3, "priceManYen": 1700, "unitManYenM2": 27.5, "areaM2": 58.5,
            "status": "available", "ageYears": 21.5,
        })
        self.assertEqual(rows[1]["status"], "suppressed")
        self.assertIsNone(rows[1]["priceManYen"])
        self.assertIsNone(rows[1]["unitManYenM2"])
        self.assertIsNone(rows[1]["areaM2"])
        self.assertIsNone(rows[1]["ageYears"])
        self.assertEqual(rows[2]["status"], "available")
        self.assertIsNone(rows[2]["ageYears"])
        self.assertNotIn("ageYears", rows[3])

    def test_numeric_line_label_does_not_change_the_following_line(self):
        data = reports([
            ("架空線", "見本駅", 2, 31, 1600, 58),
            (0, "数値駅", 2, 16, None, 54),
            (None, "続き駅", 2, 25, 1000, 67),
        ])

        rows = stations.parse_archive(data, YEAR)

        self.assertEqual([row["line"] for row in rows[:3]], ["架空線", "0", "架空線"])
        self.assertEqual(rows[1]["status"], "missing")
        self.assertIsNone(rows[1]["priceManYen"])

    def test_rejects_unexpected_year_columns_and_formulas(self):
        sample = [("架空線", "見本駅", 2, 31, 1600, 58)]
        for options, message in [
            ({"year": YEAR - 1}, "fiscal year"),
            ({"price_header": "価格(円)"}, "columns"),
            ({"formula": True}, "formula"),
        ]:
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, message):
                stations.parse_archive(reports(sample, **options), YEAR)

    def test_rejects_ambiguous_unsafe_or_incomplete_archives(self):
        sample = [("架空線", "見本駅", 2, 31, 1600, 58)]
        for path, message in [
            ("異なるディレクトリ/" + CONDO_PATH, "duplicate"),
            ("../危険な名前", "Unsafe"),
        ]:
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, message):
                stations.parse_archive(reports(sample, extra=[(path, b"")]), YEAR)
        with self.assertRaisesRegex(ValueError, "Missing"):
            stations.parse_archive(archive([(CONDO_PATH, workbook(stations.TABLES[0], sample))]), YEAR)

    def test_rejects_published_attributes_for_suppressed_count(self):
        with self.assertRaisesRegex(ValueError, "one transaction"):
            stations.parse_archive(reports([("架空線", "見本駅", 1, 27, None, None)]), YEAR)


if __name__ == "__main__":
    unittest.main()
