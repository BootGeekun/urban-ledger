from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import kinki_reins as kinki


LABEL = "試験地域"
AREAS = [("kr-example", LABEL)]
ISSUE = "2030-04"
MEMBER = "xl/worksheets/sheet1.xml"
REGION = "○試験地域（架空市・"
CONTINUATION = " 模擬町） "


def worksheet(heading=REGION, continuation=CONTINUATION):
    values = {
        "B1": heading,
        "B3": "年/月", "C3": "件数", "E3": "㎡単価", "H3": "価格", "K3": "専有面積",
        "C4": "（件）", "E4": "（万円）", "G4": "前月比（％）", "H4": "（万円）",
    }
    if continuation is not None:
        values["D2"] = continuation
    for row, month in enumerate(("29/03", "04", "05", "06", "07", "08", "09", "10", "11", "12", "30/01", "02", "03"), 5):
        values.update({f"B{row}": month, f"C{row}": "2", f"E{row}": "31.25", f"G{row}": "0.04", f"H{row}": "2200"})

    xml = ElementTree.Element(kinki.XLSX_NS + "worksheet")
    for index, ref in enumerate(values):
        cell = ElementTree.SubElement(xml, kinki.XLSX_NS + "c", {"r": ref, "t": "s"})
        ElementTree.SubElement(cell, kinki.XLSX_NS + "v").text = str(index)
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr(MEMBER, ElementTree.tostring(xml))
    with ZipFile(buffer) as archive:
        return kinki.read_cells(archive, MEMBER, list(values.values()))


class KinkiReinsBlockCoverageTest(unittest.TestCase):
    def setUp(self):
        fingerprint = sha256("試験地域(架空市・模擬町)".encode()).hexdigest()
        scope = patch.dict(kinki.BLOCK_HEADING_SHA256, {LABEL: fingerprint})
        self.addCleanup(scope.stop)
        scope.start()

    def test_joined_heading_preserves_the_observation_shape(self):
        rows = list(kinki.table_rows(worksheet(), AREAS, ISSUE, "condo", "contract", block=True))
        self.assertEqual(len(rows), 13)
        self.assertEqual(rows[0], {
            "month": "2029-03", "areaCode": "kr-example", "areaName": LABEL,
            "propertyType": "condo", "stage": "contract", "count": 2,
            "priceManYen": 2200, "unitManYenM2": 31.25, "publishedUnitChangePct": 4.0,
        })
        self.assertEqual(rows[-1]["month"], "2030-03")

    def test_one_line_heading_has_the_same_coverage(self):
        cells = worksheet("○ 試験地域 （架空市・模擬町）", None)
        rows = list(kinki.table_rows(cells, AREAS, ISSUE, "condo", "contract", block=True))
        self.assertEqual(len(rows), 13)

    def test_changed_or_missing_members_require_review(self):
        for heading, continuation in (
            (REGION, "転入町）"), (REGION, None), (f"○{LABEL}", None),
            ("○試験地域（架空町・", CONTINUATION), (REGION, "模擬町・別町）"),
        ):
            with self.subTest(heading=heading, continuation=continuation):
                with self.assertRaisesRegex(ValueError, "2030-04.*試験地域"):
                    list(kinki.table_rows(worksheet(heading, continuation), AREAS, ISSUE, "condo", "contract", block=True))

    def test_unannotated_heading_must_stay_unannotated(self):
        rows = list(kinki.table_rows(worksheet("○試験市", None), [("kr-city", "試験市")], ISSUE,
                                     "condo", "contract", block=True))
        self.assertEqual(len(rows), 13)
        with self.assertRaisesRegex(ValueError, "2030-04.*試験市"):
            list(kinki.table_rows(worksheet("○試験市（架空市・模擬町）", None), [("kr-city", "試験市")], ISSUE,
                                  "condo", "contract", block=True))


if __name__ == "__main__":
    unittest.main()
