"""Synthetic transfers for the private collector. No market tables or network calls."""

from contextlib import redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collect_sale_market as market
import kinki_reins as kinki


def listing(*months):
    rows = []
    for issue in months:
        year, month = map(int, issue.split("-"))
        number = (year - 2013) * 12 + month
        url = f"{kinki.UPLOAD}{year}/{month:02d}/monthlyreport_no{number}.xlsx"
        rows.append(f'<tr><td>№{number} {year}年{month}月号</td><td><a href="{url}">X</a></td></tr>')
    return ("<table>" + "".join(rows) + "</table>").encode()


def row(month, value, area="27140"):
    return {"areaCode": area, "areaName": "試験市", "month": month, "propertyType": "condo",
            "stage": "new", "count": 3, "priceManYen": value, "unitManYenM2": value / 100,
            "publishedUnitChangePct": -0.2}


def parse(issue, body):
    return [row(kinki.shift(issue, offset), int(body)) for offset in range(-13, 0)]


class PrivateMarketTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.index = self.root / "kinki" / "current.json"
        self.listing = Mock(return_value=listing("2026-12"))
        self.fetch = Mock(return_value=(b"1200", '"one"'))
        self.delay = Mock()
        self.enterContext(patch.object(kinki, "parse", side_effect=parse))

    def collect(self, **options):
        return market.collect(self.root, "kinki", listing=self.listing, fetch=self.fetch,
                              delay=self.delay, **options)

    def test_conditional_download_checks_length_destination_and_etag(self):
        url = "https://example.invalid/data.pdf"
        with patch.object(market, "build_opener") as opener:
            get = opener.return_value.open
            def response(*, destination=url, length="3", etag='"new"'):
                stream = BytesIO(b"pdf")
                stream.geturl = lambda: destination
                stream.headers = {"Content-Length": length, "ETag": etag}
                stream.status = 200
                return stream
            get.return_value = response()
            self.assertEqual(market.download(url, '"old"'), (b"pdf", '"new"'))
            self.assertEqual(get.call_args.args[0].get_header("If-none-match"), '"old"')
            get.return_value = response(etag='"invalid\n"')
            self.assertEqual(market.download(url, ""), (b"pdf", ""))
            for reply in (response(destination=url + "?other"), response(length="5"),
                          response(length=str(market.LIMIT + 1))):
                get.return_value = reply
                with self.assertRaises(ValueError):
                    market.download(url, "")
            get.side_effect = HTTPError(url, 304, "Unmodified", {}, BytesIO(b""))
            self.assertIsNone(market.download(url, '"old"'))
            with self.assertRaises(HTTPError):
                market.download(url, "")

    def test_unchanged_revision_correction_and_offline_replay(self):
        result, added = self.collect()
        self.assertEqual((added, len(result["rows"])), (1, 13))
        self.assertEqual(result["rows"][-1]["month"], "2026-11")
        self.assertTrue(result["private"])
        self.assertEqual(self.index.stat().st_mode & 0o077, 0)
        self.fetch.return_value = None
        self.assertEqual(self.collect(), (result, 0))
        self.assertEqual(self.fetch.call_args.args[1], '"one"')
        self.fetch.return_value = (b"1200", '"rotated"')
        self.assertEqual(self.collect()[1], 0)
        self.fetch.return_value = (b"1100", '"corrected"')
        latest, added = self.collect()
        self.assertEqual(self.fetch.call_args.args[1], '"rotated"')
        self.assertEqual((added, len(latest["editions"]), len(latest["rows"])), (1, 2, 13))
        self.assertTrue(all(r["edition"] == 1 and r["priceManYen"] == 1100 for r in latest["rows"]))
        self.fetch.reset_mock()
        self.listing.reset_mock()
        self.assertEqual(self.collect(offline=True), (latest, 0))
        self.listing.assert_not_called()
        self.fetch.assert_not_called()

    def test_history_overlap_uses_later_report_even_if_imported_first(self):
        self.collect()
        self.listing.return_value = listing("2024-04", "2024-12", "2025-12", "2026-12")
        self.fetch.side_effect = [(b"1000", ""), (b"1110", ""), (b"1160", ""), None]
        result, added = self.collect(history=True)
        self.assertEqual((added, len(result["rows"]), result["rows"][0]["month"]), (3, 45, "2023-03"))
        overlap = next(r for r in result["rows"] if r["month"] == "2025-11")
        self.assertEqual(overlap["priceManYen"], 1200)
        self.assertEqual(self.delay.call_count, 3)
        self.assertEqual(len(list((self.root / "kinki/raw").glob("*.xlsx"))), 4)

    def test_series_gap_or_rollback_leaves_index_unchanged(self):
        self.collect()
        accepted = self.index.read_bytes()
        for month, reason in (("2028-02", "history"), ("2026-10", "older")):
            self.listing.return_value = listing(month)
            self.fetch.return_value = (b"1300", '"future"')
            with self.assertRaisesRegex(ValueError, reason):
                self.collect()
            self.assertEqual(self.index.read_bytes(), accepted)

    def test_wrong_origin_or_missing_issues_and_corrupted_archive(self):
        with self.assertRaises(ValueError):
            kinki.documents(listing("2026-12").replace(b"www.kinkireins.or.jp", b"example.org"))
        with self.assertRaises(ValueError):
            kinki.documents(listing("2026-12"), history=True)
        with self.assertRaises(ValueError):
            kinki.documents(listing("2026-12", "2026-12"))
        self.collect()
        next((self.root / "kinki/raw").glob("*.xlsx")).write_bytes(b"tampered")
        self.fetch.reset_mock()
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.collect()
        self.fetch.assert_not_called()

    def test_chubu_requires_one_cutoff_month_and_keeps_prior_data(self):
        urls = market.chubu_reins.documents()
        first = next(iter(urls))
        fetch = Mock(side_effect=lambda url, tag: (url.encode(), '"one"'))
        def parse_chubu(doc, body):
            month = "2026-11" if body == b"partial" else "2026-10"
            return [row(month, 500, doc)]
        with patch.object(market.chubu_reins, "parse", side_effect=parse_chubu):
            original, added = market.collect(self.root, "chubu", fetch=fetch, delay=self.delay)
            self.assertEqual(added, 15)
            fetch.side_effect = lambda url, tag: (b"partial", '"two"') if url == urls[first] else None
            with self.assertRaisesRegex(ValueError, "aligned"):
                market.collect(self.root, "chubu", fetch=fetch, delay=self.delay)
            self.assertEqual(market.collect(self.root, "chubu", offline=True), (original, 0))

    def test_chubu_backfill_preserves_corrected_rolling_values(self):
        historic = {"aichi-condo-2025": "https://example.invalid/archive.pdf"}
        rolling = {"aichi-condo": "https://example.invalid/latest.pdf"}
        def parse_chubu(doc, body):
            if doc in historic:
                return [row("2025-12", 400), row("2026-01", 410)]
            return [row("2026-01", 420), row("2026-02", 430)]

        with (patch.object(market.chubu_reins, "parse", side_effect=parse_chubu),
              patch.object(market.chubu_reins, "documents", side_effect=rolling.copy),
              patch.object(market.chubu_reins, "history_documents", return_value=historic)):
            fetch = Mock(side_effect=lambda url, tag: (url.encode(), '"validator"') if not tag else None)
            _, count = market.collect(self.root, "chubu", fetch=fetch, delay=self.delay)
            self.assertEqual(count, 1)
            history, count = market.collect(self.root, "chubu", fetch=fetch, delay=self.delay, history=True)
            self.assertEqual(count, 1)
            self.assertEqual([r["priceManYen"] for r in history["rows"]], [400, 420, 430])
            self.assertEqual(market.collect(self.root, "chubu", offline=True), (history, 0))

    def test_avoids_git_tree_symlinks_and_false_304(self):
        (self.root / ".git").mkdir()
        with self.assertRaises(ValueError):
            self.collect()
        (self.root / ".git").rmdir()
        self.fetch.return_value = None
        with self.assertRaisesRegex(ValueError, "304"):
            self.collect()
        self.assertFalse(self.index.exists())
        self.index.symlink_to(self.root / "anything")
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            self.collect()
        self.index.unlink()
        lock = self.index.parent / ".lock"
        lock.unlink()
        lock.symlink_to(self.root / "other")
        with self.assertRaises(OSError):
            self.collect()
        self.assertFalse((self.root / "other").exists())

    def test_summary_respects_official_percent_and_geography(self):
        result, _ = self.collect()
        stream = StringIO()
        with redirect_stdout(stream):
            market.summary(result, "27140")
        self.assertIn("-0.2%", stream.getvalue())
        self.assertIn("5件未満", stream.getvalue())
        stream = StringIO()
        with redirect_stdout(stream):
            market.summary(result, "27144")
        self.assertNotIn("試験市", stream.getvalue())
        self.assertIn("掲載なし", stream.getvalue())
