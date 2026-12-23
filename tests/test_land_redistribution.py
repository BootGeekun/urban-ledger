from email.message import Message
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_land_prices_update import OfficialPage
from land_redistribution import NoRedirect, check_terms
from land_sources import L01, L02, entry
from source_update_errors import ManualReview, RetrySource


BASE = "https://nlftp.mlit.go.jp/ksj/"
CC = "https://creativecommons.org/licenses/by/4.0/"
OLD = BASE + "other/agreement_02.html"


def candidate(series="L01", year=2026):
    key = f"{series}-{year % 100:02d}"
    url = BASE + f"gml/data/{series}/{key}/{key}_GML.zip"
    if series == "L01":
        return entry(series, dict(year=year, valuation_date=f"{year}-01-01", source_url=url,
                                  file=key + "_GML.zip", sha256="f" * 64, size_bytes=99), L01)
    return entry(series, dict(year=year, asOf=f"{year}-07-01", archiveSource=url,
                              file=key + "_GML-" + "f" * 12 + ".zip", archiveSha256="f" * 64,
                              archiveBytes=99), L02)


def terms(series="L01"):
    date = "2019年（平成31年）" if series == "L01" else "2018年（平成30年）"
    return (f'<tr><th>このデータの使用許諾条件</th><td><a href="/ksj/other/agreement_01.html">'
            f'{date}以降：オープンデータ（CC_BY_4.0）<br>上記以外：商用可</a></td></tr>')


def listing(item):
    year = item["date"][:4]
    directory, name = item["official"].removeprefix("https://nlftp.mlit.go.jp").rsplit("/", 1)
    return (f'<tr><td>全国</td><td>世界測地系</td><td>{year}年</td><td>1MB</td><td>{name}</td>'
            f"""<td><a onclick="DownLd('1MB','{name}','{directory}//{name}',this)">file_download star</a></td>"""
            '<td></td></tr>')


class Redistribution(unittest.TestCase):
    def test_current_terms_apply_to_legacy_boundary_and_next_edition(self):
        for series, year, expected in (("L01", 2007, OLD), ("L01", 2018, OLD), ("L01", 2019, CC),
                                       ("L02", 2017, OLD), ("L02", 2018, CC),
                                       ("L01", 2027, CC), ("L02", 2027, CC)):
            with self.subTest(series=series, year=year):
                item = candidate(series, year)
                fetch = Mock(return_value=OfficialPage(terms(series) + listing(item)))
                url = BASE + f"gml/datalist/KsjTmplt-{series}-2027.html"
                self.assertEqual(check_terms(item, 2027, fetch=fetch), (url, expected))
                fetch.assert_called_once_with(url)

    def test_ambiguous_or_more_restrictive_conditions_stop_the_upload(self):
        clause = terms()
        for html in ("", clause * 2, terms("L02"), clause.replace("商用可", "非商用"),
                     clause.replace("CC_BY_4.0", "CC_BY_4.0 一部制限"),
                     clause.replace("商用可", "商用可（再配布不可）"),
                     clause.replace("agreement_01", "agreement_02"), clause.replace("/ksj/", "https://example.org/")):
            with self.subTest(html=html), self.assertRaises(ManualReview):
                check_terms(candidate(), 2026, fetch=lambda _: OfficialPage(html + listing(candidate())))

    def test_year_filename_and_link_must_agree_in_one_national_row(self):
        row = listing(candidate())
        wrong = listing(candidate("L01", 2025))
        for html in ("", row * 2, wrong, row.replace("全国", "東京都"), row.replace("2026年", "2025年"),
                     row.replace("L01-26_GML", "L01-26_13_GML", 1), row.replace("//L01-26", "//L01-25"),
                     row + wrong.replace("L01-25/", "L01-26/").replace("//L01-25", "//L01-26"),
                     row.replace("<td></td>", "<td>再配布禁止</td>")):
            with self.subTest(html=html), self.assertRaises(ManualReview):
                check_terms(candidate(), 2026, fetch=lambda _: OfficialPage(terms() + html))

    def test_wrong_source_or_catalogue_rejected_before_fetch(self):
        fetch = Mock()
        for item, year in ((candidate(), 2025), (dict(candidate(), date="2026-07-01"), 2026),
                           (dict(candidate(), official="https://example.org/file.zip"), 2026)):
            with self.assertRaises(ValueError):
                check_terms(item, year, fetch=fetch)
        fetch.assert_not_called()

    @patch("land_redistribution.build_opener")
    def test_fetch_refuses_redirects_and_truncation(self, opener):
        response = opener.return_value.open.return_value.__enter__.return_value
        response.headers = Message()
        response.headers["Content-Type"] = "text/html"
        response.status = 200
        response.geturl.return_value = "https://example.org/different-page"
        with self.assertRaises(ManualReview):
            check_terms(candidate(), 2026)
        self.assertIsInstance(opener.call_args.args[0], NoRedirect)
        response.geturl.return_value = BASE + "gml/datalist/KsjTmplt-L01-2026.html"
        response.read.return_value = (terms() + listing(candidate())).encode()
        response.headers["Content-Length"] = str(len(response.read.return_value) + 1)
        with self.assertRaises(ManualReview):
            check_terms(candidate(), 2026)
        with self.assertRaises(RetrySource):
            check_terms(candidate(), 2026, fetch=Mock(side_effect=TimeoutError()))
