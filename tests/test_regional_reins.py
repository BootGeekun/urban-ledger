"""Public regional market releases, attribution, missing values and update safeguards."""
from contextlib import chdir
import json
from pathlib import Path
import ssl
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_regional_reins as publish
import regional_reins_pdf as pdf
from source_registry import REGIONAL_REINS, SOURCES
from source_update_errors import ManualReview, RetrySource
from statistics_update_policy import check_statistics, git, ManualReview as PolicyReview
import update_regional_reins as update


class Reports(unittest.TestCase):
    def test_archive_origins_and_month_matching(self):
        west = pdf.WEST_PREFIX + "uploads/2025/01/ken202601-1.pdf"
        body = f'<a href="{west}">2026年1月</a>'.encode()
        self.assertEqual(pdf.west_links(body), {"2026-01": west})
        for bad in (body.replace(b"202601", b"202602"), body + body,
                    body.replace(b".or.jp/", b".or.jp.other/"), body.replace(b".pdf", b".pdf?a=3")):
            with self.assertRaises(ValueError):
                pdf.west_links(bad)
        first = b'<a href="/library/2026.html">new</a><a href="/library/2025.html">old</a>'
        second = b'<a href="/pdf/trend/mw/MW_202611data.pdf">MW</a>'
        self.assertEqual(pdf.east_year(first), pdf.EAST_INDEX + "2026.html")
        with self.assertRaises(RetrySource):
            pdf.east_latest(first, lambda _: second)
        both = pdf.east_latest(first, lambda _: second + second.replace(b"MW_", b"ZMW_"))
        self.assertEqual(set(both), {"MW:2026-11", "ZMW:2026-11"})
        with self.assertRaises(ValueError):
            pdf.east_url("ZMW:../../host")

    def test_certificate_fallback_keeps_verification(self):
        with self.assertRaises(ValueError):
            update.issuer_context(b"other")
        bad = ssl.SSLCertVerificationError()
        bad.verify_code = 62  # hostname mismatch, not missing issuer
        with patch.object(update, "request", side_effect=URLError(bad)) as get:
            with self.assertRaises(URLError):
                update.Client(publish.EAST_ID).get(pdf.EAST_INDEX)
            self.assertEqual(get.call_count, 1)
        bad.verify_code = 20
        with patch.object(update, "request", side_effect=[URLError(bad), (b"other", "")]) as get:
            with self.assertRaises(ValueError):
                update.Client(publish.EAST_ID).get(pdf.EAST_INDEX)
            self.assertEqual(get.call_args.args[0], update.ISSUER)

    def test_rolling_means_do_not_fill_missing_prices(self):
        rows = [{"month": f"2026-0{i}", "count": i, "priceManYen": i * 100,
                 "unitManYenM2": 2 * i if i > 1 else None, "ageYears": None} for i in range(1, 5)]
        result = list(pdf.rolling(rows))
        self.assertEqual([p["month"] for p in result], ["2026-03", "2026-04"])
        self.assertEqual([p["priceManYen"] for p in result], [200, 300])
        self.assertEqual([p["unitManYenM2"] for p in result], [None, 6])
        self.assertEqual(result[0]["count"], 2)

    def test_monthly_units_and_suppression(self):
        example = "46 0 32.58 0 0 2,199 0 0 67.50 0 0 12.0".split()
        self.assertEqual(pdf.values("condo", example), dict(count=46, priceManYen=2199,
                                                         unitManYenM2=32.58, ageYears=12))
        self.assertIsNone(pdf.values("condo", example, counts_only=True)["priceManYen"])
        self.assertIsNone(pdf.values("land", ["1", "-50", "--", "-"])["unitManYenM2"])
        self.assertIsNone(pdf.values("land", ["0"])["priceManYen"])
        with self.assertRaises(ValueError):
            pdf.values("condo", example[:6])
        with self.assertRaises(ValueError):
            pdf.block_rows("大阪\n件数価格\n2026年01月 0", "2026-01", "land", east=False)

    def test_duplicate_stations_not_merged(self):
        row = {"fiscalYear": 2024, "propertyType": "condo", "line": "環状線", "station": "同名"}
        result = list(publish.station_rows([row, row, {**row, "propertyType": "land"}]))
        self.assertEqual([r["station"] for r in result],
                         ["同名（2024年度・原表1/2）", "同名（2024年度・原表2/2）", "同名"])

    def test_all_attributed_and_scheduled(self):
        self.assertEqual(set(REGIONAL_REINS), set(publish.ORIGINS))
        for name in REGIONAL_REINS:
            source = SOURCES[name]
            self.assertTrue(source.scheduled)
            self.assertEqual(source.interval_hours, 720 if name == publish.ANNUAL else 157)
            self.assertIn("機構", publish.metadata(name)["credit"])
        self.assertEqual(publish.metadata(publish.EAST_ID)["sourceUrl"], pdf.EAST + "/")
        self.assertIn("3か月", publish.metadata(publish.EAST_ID)["editing"])

    def test_conditional_check_and_stale_recheck(self):
        doc = "2026-01"
        url = pdf.WEST_PREFIX + "uploads/2026/02/ken202601.pdf"
        entry = {"id": doc, "url": url, "etag": '"abc"', "sha256": publish.digest(b"old")}
        class Client:
            def listing(self, index):
                return f'<a href="{url}">2026年1月</a>'.encode()
            def get(self, address, *, etag):
                return None if etag == '"abc"' else (b"new", '"def"')
        plan, _ = update.observe(publish.WEST, [entry], client=Client())
        self.assertFalse(plan["changed"])
        with patch.object(update, "retained", return_value=[{**entry, "etag": ""}]):
            with self.assertRaises(RetrySource):
                update.prepare(None, None, plan, source=publish.WEST, client=Client())
        with patch.object(Client, "get", return_value=None):
            with self.assertRaises(ManualReview):
                update.observe(publish.WEST, [{**entry, "etag": ""}], client=Client())

    def test_annual_suppression_and_malformed_dates(self):
        row = publish.normalize_row(dict(station="鳳", line="阪和線", propertyType="condo",
                                         fiscalYear=2017, count=1))
        publish.validate_row(publish.ANNUAL, row)
        self.assertEqual(row[1], "JR阪和線")
        for col, invalid in ((6, -1), (7, 123), (5, "2017-01"), (8, float("nan")), (0, "../other")):
            bad = row.copy()
            bad[col] = invalid
            with self.assertRaises(ValueError):
                publish.validate_row(publish.ANNUAL, bad)


class Admission(unittest.TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(chdir(self.repo))
        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")

    def add_report(self, month, entries, *, revise=False):
        url = pdf.WEST_PREFIX + f"uploads/2026/02/ken{month.replace('-', '')}.pdf"
        rows = [["west", "西日本", "", "condo", "contract", pdf.shift(month, k), 31, 2100, 31, 18, None]
                for k in range(-12, 1)]
        if revise:
            rows[0][7] += 100
        table = publish.table_bytes(publish.WEST, month, rows)
        entry = {"id": month, "url": url, "through": month, "sha256": publish.digest(month.encode()),
                 "etag": "", "tableSha256": publish.digest(table)}
        files = publish.release_files(self.repo, publish.WEST, entries, [(entry, table)])
        publish.write_files(self.repo, files)
        git("add", "-A")
        git("commit", "-qm", "Market fixture")
        return git("rev-parse", "HEAD").decode().strip(), entries + [entry]

    def test_next_month_auto_and_correction_review(self):
        base, entries = self.add_report("2026-01", [])
        head, entries = self.add_report("2026-02", entries)
        check_statistics(publish.WEST, base, head)
        correction, _ = self.add_report("2026-03", entries, revise=True)
        with self.assertRaises(PolicyReview):
            check_statistics(publish.WEST, head, correction)

    def test_no_absent_month_or_digest_drift(self):
        _, entries = self.add_report("2026-01", [])
        with self.assertRaises(ValueError):
            self.add_report("2027-03", entries)
        with self.assertRaisesRegex(ValueError, "checksum"):
            publish.indicators(publish.WEST, entries, lambda _: b"[]")
