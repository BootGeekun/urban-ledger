"""Station collector tests using synthetic HTML and archives."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collect_kinki_stations as stations


def page_url(year):
    return f"{stations.INDEX_URL}{year}/"


def zip_url(year):
    return f"{stations.UPLOAD}2026/09/report-{year}-Excel-files.zip"


def index_html(*years):
    return "".join(
        f'<a href="{page_url(year)}"><span>{year}年度</span>年刊市況レポート</a>'
        for year in years
    ).encode()


def report_html(url):
    return f'<a href="{url}">【統計データのExcelファイル（.xls）をダウンロードする】</a>'.encode()


def parse(body, year):
    if body == b"invalid":
        raise ValueError("Invalid synthetic archive")
    price = int(body.rsplit(b":", 1)[1])
    row = {
        "fiscalYear": year, "propertyType": "condo", "line": "合成本線",
        "station": "合成駅", "count": 2, "priceManYen": price,
        "unitManYenM2": price / 100, "areaM2": 100, "status": "available",
    }
    return [
        row,
        {**row, "count": 3, "ageYears": 12.5},
        {**row, "line": "架空線"},
    ]


class StationCollectorTests(unittest.TestCase):
    def setUp(self):
        self.store = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.store / stations.DATASET
        self.path = self.root / "current.json"
        self.years = (2017, 2016)
        self.archives = {zip_url(y): (f"{y}:100".encode(), '"initial"') for y in self.years}
        self.listing = Mock(side_effect=self.list_html)
        self.fetch = Mock(side_effect=lambda url, etag: self.archives[url])
        self.delay = Mock()
        self.enterContext(patch.object(stations, "parse_archive", side_effect=parse))

    def list_html(self, url):
        if url == stations.INDEX_URL:
            return index_html(*self.years)
        year = int(url.split("/")[-2])
        return report_html(zip_url(year))

    def collect(self, **options):
        return stations.collect(self.store, listing=self.listing, fetch=self.fetch,
                                delay=self.delay, **options)

    def test_latest_history_and_exact_station_filter_keep_source_duplicates(self):
        result, added = self.collect()
        self.assertEqual((added, [row["fiscalYear"] for row in result["rows"]]), (1, [2017] * 3))
        self.fetch.assert_called_once_with(zip_url(2017), "")
        self.assertEqual(self.delay.call_count, 2)

        self.archives[zip_url(2017)] = None
        result, added = self.collect(history=True)
        self.assertEqual((added, [row["fiscalYear"] for row in result["rows"]]), (1, [2016] * 3 + [2017] * 3))
        self.assertEqual([row["edition"] for row in result["rows"]], [1] * 3 + [0] * 3)
        self.assertEqual([row["count"] for row in result["rows"][:3]], [2, 3, 2])
        output = StringIO()
        with redirect_stdout(output):
            stations.summary(result, "合成駅", "合成本線")
            stations.summary(result, "合成", "合成本線")
        self.assertEqual(output.getvalue().count("\t合成本線\t合成駅\t"), 4)
        self.assertNotIn("\t架空線\t", output.getvalue())
        self.assertIn("一致する掲載がありません。", output.getvalue())
        self.assertIn("平均築年数(年)", output.getvalue())
        self.assertIn("複数行があります", output.getvalue())
        self.assertIn("\t12.50\t公表", output.getvalue())
        self.assertIn("\t—\t公表", output.getvalue())

    def test_display_uses_source_precision_and_preserves_zero(self):
        self.assertEqual(stations.display(0, "0.01"), "0.00")
        self.assertEqual(stations.display(None, "0.01"), "—")
        self.assertEqual(stations.display(1020.5, "1"), "1021")
        self.assertEqual(stations.display(12.345, "0.01"), "12.35")

    def test_reverted_correction_does_not_replace_current_edition(self):
        self.collect()
        self.archives[zip_url(2017)] = (b"2017:120", '"updated"')
        self.collect()
        current = self.path.read_bytes()
        self.archives[zip_url(2017)] = (b"2017:100", '"reverted"')
        with self.assertRaisesRegex(ValueError, "過去の版"):
            self.collect()
        self.assertEqual(self.path.read_bytes(), current)

    def test_relocated_identical_report_does_not_add_an_edition(self):
        self.collect()
        new_url = zip_url(2017).replace("files.zip", "files-2.zip")
        self.archives[new_url] = (b"2017:100", '"initial"')
        self.listing.side_effect = [index_html(2017), report_html(new_url)]
        result, added = self.collect()
        self.fetch.assert_called_with(new_url, "")
        self.assertEqual((len(result["editions"]), added), (1, 0))
        self.assertEqual(result["editions"][0]["url"], new_url)
        self.assertEqual(self.collect(offline=True), (result, 0))

    def test_correction_retains_original_and_offline_revalidates(self):
        initial, _ = self.collect()
        old_digest = initial["editions"][0]["sha256"]
        self.archives[zip_url(2017)] = (b"2017:120", '"correction"')
        result, added = self.collect()
        self.assertEqual((added, len(result["editions"])), (1, 2))
        self.assertEqual([row["priceManYen"] for row in result["rows"]], [120] * 3)
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        old_path = self.root / "raw" / (old_digest + ".zip")
        self.assertEqual(old_path.read_bytes(), b"2017:100")
        self.assertEqual(old_path.stat().st_mode & 0o077, 0)

        self.fetch.reset_mock()
        self.listing.reset_mock()
        self.delay.reset_mock()
        self.assertEqual(self.collect(offline=True), (result, 0))
        old_path.write_bytes(b"corrupted")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.collect(offline=True)
        self.fetch.assert_not_called()
        self.listing.assert_not_called()
        self.delay.assert_not_called()

    def test_failed_history_leaves_index_and_raw_unchanged(self):
        self.collect()
        initial = self.path.read_bytes()
        self.archives[zip_url(2017)] = (b"invalid", "")
        with self.assertRaisesRegex(ValueError, "Invalid synthetic archive"):
            self.collect(history=True)
        self.assertEqual(self.path.read_bytes(), initial)
        self.assertEqual(len(list((self.root / "raw").glob("*.zip"))), 1)

    def test_refuses_nonofficial_and_ambiguous_links_before_zip_request(self):
        valid = zip_url(2017)
        for html in (
            report_html(valid.replace("www.kinkireins.or.jp", "example.org")),
            report_html(valid + "?download=1"),
            report_html(zip_url(2016)),
            report_html(valid) * 2,
        ):
            with self.subTest(html=html):
                self.listing.side_effect = [index_html(2017), html]
                with self.assertRaisesRegex(ValueError, "公式Excel"):
                    self.collect()
        self.fetch.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_refuses_git_and_detects_index_tampering(self):
        (self.store / ".git").write_text("worktree metadata")
        with self.assertRaisesRegex(ValueError, "Git"):
            self.collect()
        self.listing.assert_not_called()
        (self.store / ".git").unlink()
        result, _ = self.collect()
        result["rows"][0]["priceManYen"] = 123
        self.path.write_text(json.dumps(result))
        with self.assertRaisesRegex(ValueError, "一致しません"):
            self.collect(offline=True)


if __name__ == "__main__":
    unittest.main()
