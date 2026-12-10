from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_residential_condo_price_index as prices


INITIAL_ARCHIVE = "residential-2026-04-c9e579bcb91a.xlsx"


class CondoPriceIndex(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.release = prices.build_release(prices.RAW)
        cls.archive = (prices.RAW / INITIAL_ARCHIVE).read_bytes()
        cls.series = {series["code"]: series for series in prices.read_workbook(cls.archive)}

    def test_real_publication_preserves_the_original_index_and_samples(self):
        self.assertEqual(prices.PUBLISHED.read_bytes(), prices.json_bytes(self.release))
        self.assertEqual(self.release["baseYear"], 2010)
        self.assertEqual(len(self.series), 16)
        rows = [row for series in self.series.values() for row in series["rows"]]
        self.assertEqual(len(rows), 3508)
        self.assertTrue(all(row["index"] > 0 and row["sampleCount"] > 0 for row in rows))
        self.assertEqual(sum(bool(row.get("referenceOnly")) for row in rows), 43)
        self.assertEqual(self.series["1"]["rows"][-1], {"month": "2026-04", "index": 237.14, "sampleCount": 1887})
        self.assertEqual(self.series["2-4"]["rows"][0],
                         {"month": "2008-04", "index": 97.26, "sampleCount": 16, "referenceOnly": True})
        self.assertEqual(self.series["4-1"]["rows"][0], {"month": "2007-04", "index": 99.96, "sampleCount": 822})
        self.assertIn("東京都不動産鑑定士協会", self.series["4-1"]["sourceNote"])
        version = self.release["version"]
        unsigned = {k: v for k, v in self.release.items() if k != "version"}
        self.assertEqual(version, sha256(prices.json_bytes(unsigned)).hexdigest())

    def test_official_geography_has_nine_disjoint_blocks_and_explicit_overlaps(self):
        blocks = [series["prefectureCodes"] for code, series in self.series.items() if code.startswith("2-")]
        self.assertEqual(sorted(code for prefectures in blocks for code in prefectures), self.series["1"]["prefectureCodes"])
        self.assertEqual(self.series["3-1"]["prefectureCodes"], ["11", "12", "13", "14"])
        self.assertEqual(self.series["3-2"]["prefectureCodes"], ["21", "23", "24"])
        self.assertEqual(self.series["3-3"]["prefectureCodes"], ["26", "27", "28"])
        for code, name in (("15", "2-2"), ("20", "2-5"), ("19", "2-3")):
            self.assertIn(code, self.series[name]["prefectureCodes"])

    def test_blank_sample_zero_and_whole_index_are_distinct(self):
        self.assertIsNone(prices.number(None, count=True))
        self.assertEqual(prices.number("0", count=True), 0)
        self.assertIs(type(prices.number("134.0")), int)
        for value, count in (("-1", True), ("0", False), ("5.3", True)):
            with self.subTest(value=value, count=count), self.assertRaises(ValueError):
                prices.number(value, count=count)

    def test_fetch_monitor_only_accepts_the_unique_residential_link_in_the_latest_section(self):
        archive = self.release["archiveSource"]
        row = f"<tr><td>不動産価格指数（住宅）</td><td><a href='{archive}'>Excel</a></td></tr>"
        page = f"<h3>最新データ</h3><table>{row}</table><h3>更新情報</h3>{row}"
        self.assertEqual(prices.locate_archive(page.encode()), archive)
        for invalid in (page.replace(row, ""), page.replace("<table>", "<table>" + row),
                        page.replace(archive, "https://example.com/001473668.xlsx")):
            with self.subTest(html=invalid), self.assertRaises(ValueError):
                prices.locate_archive(invalid.encode())

    def test_a_same_url_historical_revision_changes_the_hash_and_reports_the_changed_row(self):
        changed = BytesIO()
        with ZipFile(BytesIO(self.archive)) as source, ZipFile(changed, "w", ZIP_DEFLATED) as output:
            for name in source.namelist():
                data = source.read(name)
                if name == "xl/worksheets/sheet18.xml":
                    before = b'<c r="K10" s="23"><v>102.01</v></c>'
                    self.assertIn(before, data)
                    data = data.replace(before, before.replace(b"102.01", b"102.02"), 1)
                output.writestr(name, data)
        url = "https://www.mlit.go.jp/totikensangyo/content/001473668.xlsx"
        accepted = {"archiveSource": url, "archiveSha256": sha256(self.archive).hexdigest(),
                    "through": "2026-04", "series": list(self.series.values())}
        self.assertEqual(prices.audit_release(accepted, url, self.archive)["status"], "unchanged")
        report = prices.audit_release(accepted, url, changed.getvalue())
        self.assertEqual(report["status"], "review")
        self.assertTrue(report["archiveChanged"])
        self.assertFalse(report["locatorChanged"])
        self.assertEqual(report["observedThrough"], accepted["through"])
        self.assertEqual((report["revisedRows"], report["addedRows"], report["removedRows"]), (1, 0, 0))

    def test_source_hash_is_checked_before_publishing(self):
        with TemporaryDirectory() as directory:
            target = Path(directory)
            entry = json.loads((prices.RAW / "manifest.json").read_bytes())
            (target / "manifest.json").write_bytes(prices.json_bytes(entry))
            archive = (prices.RAW / entry["file"]).read_bytes()
            (target / entry["file"]).write_bytes(b"x" + archive[1:])
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                prices.build_release(target)
