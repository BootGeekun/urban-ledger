from io import BytesIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from reins_listing import ARCHIVE, PDF_LIMIT, SOURCE, NoRedirect, fetch, latest_month, report_links, report_url


MONTHLY = "reins-monthly"
ACTIVITY = "reins-activity"
CONTRACT = "指定流通機構の成約物件動向について"
ACTIVITY_TITLE = "指定流通機構の活用状況について"


def anchor(url, label):
    return f'<p><a href="{url}">{label}</a></p>'


class Response(BytesIO):
    def __init__(self, url, body, **headers):
        super().__init__(body)
        self.url = url
        self.status = 200
        self.headers = headers

    def geturl(self):
        return self.url


class ReinsListingTest(unittest.TestCase):
    def test_current_reports_are_identified_independently(self):
        monthly_url = report_url(MONTHLY, "2026-11")
        activity_url = report_url(ACTIVITY, "2026-10")
        annual_url = activity_url.replace("katsuyo2610", "katsuyo_2025")
        body = (
            anchor(monthly_url, f"{CONTRACT}（令和８年<span>１１</span>月） ")
            + anchor(activity_url, f"{ACTIVITY_TITLE}（令和8年10月）")
            + anchor(annual_url, f"{ACTIVITY_TITLE}（2025年度分）")
            + anchor(annual_url, f"{ACTIVITY_TITLE}（2025年分）")
        ).encode()

        def read(url):
            self.assertEqual(url, SOURCE)
            return body

        self.assertEqual(latest_month(MONTHLY, fetch=read), "2026-11")
        self.assertEqual(latest_month(ACTIVITY, fetch=read), "2026-10")

    def test_rejects_unverified_or_ambiguous_latest_issue(self):
        url = report_url(MONTHLY, "2026-11")
        link = anchor(url, f"{CONTRACT}（令和8年11月）")
        for body in (
            link + link,
            anchor(url, f"{CONTRACT}（令和8年10月）"),
            anchor(url, f"{ACTIVITY_TITLE}（令和8年11月）"),
            anchor(url + "?download=1", f"{CONTRACT}（令和8年11月）"),
            anchor(url.replace("www.retpc.jp", "www.retpc.jp.example"), f"{CONTRACT}（令和8年11月）"),
            f"<!--{link}-->",
        ):
            with self.subTest(body=body), self.assertRaises(ValueError):
                latest_month(MONTHLY, fetch=lambda _: body.encode())

    def test_older_title_and_era_transition(self):
        url = report_url(MONTHLY, "2019-05")
        title = "指定流通機構の物件動向について"
        body = anchor(url, f"{title}（令和元年5月）").encode()
        self.assertEqual(latest_month(MONTHLY, fetch=lambda _: body), "2019-05")
        body = anchor(url, f"{title}（平成31年5月）").encode()
        with self.assertRaises(ValueError):
            latest_month(MONTHLY, fetch=lambda _: body)

    def test_archives_are_read_once_per_year_and_latest_needs_no_archive(self):
        months = ("2019-04", "2026-09", "2019-05", "2026-10")
        expected = {month: report_url(ACTIVITY, month) for month in months}
        pages = {
            f"{ARCHIVE}2019/": (
                anchor(expected["2019-04"], "平成31年4月")
                + anchor(expected["2019-05"], "令和元年5月")
                + anchor(report_url(MONTHLY, "2019-05"), "令和元年5月")
            ).encode(),
            f"{ARCHIVE}2026/": anchor(expected["2026-09"], "令和8年9月").encode(),
        }

        def read(url):
            return pages.pop(url)

        self.assertEqual(report_links(ACTIVITY, months, "2026-10", fetch=read), expected)
        self.assertEqual(pages, {})
        self.assertEqual(report_links(ACTIVITY, ["2026-10"], "2026-10", fetch=read), {
            "2026-10": expected["2026-10"],
        })

    def test_requested_older_month_must_be_listed_under_its_own_date(self):
        url = report_url(ACTIVITY, "2026-09")
        for body in (
            "",
            anchor(url, "令和8年8月"),
            anchor(url, "令和8年9月") + anchor(url, "令和8年8月"),
            anchor(report_url(MONTHLY, "2026-09"), "令和8年9月"),
        ):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "2026-09"):
                report_links(ACTIVITY, ["2026-09"], "2026-10", fetch=lambda _: body.encode())
        with self.assertRaisesRegex(ValueError, "newer"):
            report_links(ACTIVITY, ["2026-11"], "2026-10", fetch=self.fail)

    def test_fetch_rejects_off_guide_urls_before_opening_a_connection(self):
        urls = (
            SOURCE.replace("https:", "http:"),
            SOURCE.replace("www.retpc.jp", "www.retpc.jp.example"),
            SOURCE + "?download=1",
            report_url(MONTHLY, "2018-01").replace("bukken1801", "bukken1712"),
            report_url(MONTHLY, "2026-11").replace("bukken2611", "katsuyo2611"),
        )
        with patch("reins_listing.build_opener") as opener:
            for url in urls:
                with self.subTest(url=url), self.assertRaises(ValueError):
                    fetch(url)
            opener.assert_not_called()

    @patch("reins_listing.build_opener")
    def test_fetch_enforces_pdf_signature_size_timeout_and_no_redirect(self, build_opener):
        url = report_url(ACTIVITY, "2026-10")
        transport = build_opener.return_value.open
        body = b"%PDF-1.4\n"
        transport.return_value = Response(url, body, **{"Content-Length": str(len(body))})
        self.assertEqual(fetch(url), body)
        request, = transport.call_args.args
        self.assertEqual(request.full_url, url)
        self.assertGreater(transport.call_args.kwargs["timeout"], 0)
        handler, = build_opener.call_args.args
        self.assertIsInstance(handler, NoRedirect)
        self.assertIsNone(handler.redirect_request(request, None, 302, "Found", {}, SOURCE))

        for response in (
            Response(url, b"<!doctype html>"),
            Response(url, body, **{"Content-Length": str(PDF_LIMIT + 1)}),
            Response(url, body, **{"Content-Encoding": "gzip"}),
            Response(SOURCE, body),
        ):
            with self.subTest(response=response), self.assertRaises(ValueError):
                transport.return_value = response
                fetch(url)


if __name__ == "__main__":
    unittest.main()
