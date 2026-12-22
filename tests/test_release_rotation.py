"""A blank fiscal year is not evidence of zero closures or cancelled projects."""

from pathlib import Path
import unittest
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from observatory.projects import filing_rows, mitsui
from observatory.inputs import Reader
from observatory.catalog import FEEDS


class FiscalYear(unittest.TestCase):
    def test_headers_within_a_table(self):
        table = [
            ["店舗の名称", "店舗の所在地", "届出日"],
            ["大店", "吹田市甲1", "令和7年7月1日"],
            ["届出日", "店舗の名称・所在地"],
            ["令和8年3月1日", "小店\n大東市乙2"],
        ]
        records = list(filing_rows(table, "https://example.org/", 2025, "new-notice"))
        self.assertEqual([r["jurisdiction"] for r in records], ["吹田市", "大東市"])
        self.assertEqual(list(filing_rows([table[0], ["", "", ""]], "empty", 2025, "new-notice")), [])
        for bad in [
            [["店舗の名称", "店舗の所在地", "開店日"], table[1]],
            [table[0] + ["届出日"], table[1]],
            [table[0], ["店", "堺市甲", "令和8年4月1日"]],
        ]:
            with self.assertRaises(ValueError):
                list(filing_rows(bad, "x", 2025, "new-notice"))
        with self.assertRaises(ValueError):
            list(filing_rows(table, "x", 2025, "below-threshold"))

    def test_new_year_without_announcements(self):
        feed = FEEDS["mitsui-project-news"]
        base = feed.index
        pages = {
            base: '<a href="2027/">今年のプレスリリース</a>',
            base + "2027/": '<a href="../2026/">2026年</a>',
            base + "2026/": '<a href="1224/">駅前地区の再開発</a>',
        }

        def read(url, limit):
            return pages[url].encode()

        period, records = mitsui(Reader(feed.roots, read), base)
        self.assertEqual(period, "2026-12-24")
        self.assertEqual([r["status"] for r in records], ["candidate"])
        pages[base + "2027/"] = '<a href="https://unapproved.invalid/corporate/news/2026/">2026年</a>'
        with self.assertRaises(ValueError):
            mitsui(Reader(feed.roots, read), base)


class DistrictLimits(unittest.TestCase):
    def test_osaka_store_totals_and_no_private_fields(self):
        import json
        from observatory.osaka_stores import check_city, check_store_row

        records = json.loads((ROOT / "data/published/osaka-city-store-trends/current.json").read_bytes())[
            "rows"
        ]
        check_city(records)
        for row in records:
            self.assertEqual(set(row), {"area", "key", "period", "name", "inventory", "years"})
            check_store_row(row)
        records[1]["years"][0][2] += 1
        with self.assertRaises(ValueError):
            check_city(records)
        records[1]["years"][0][0] = "2000-01-01"
        with self.assertRaises(ValueError):
            check_store_row(records[1])

    def test_city_base_and_attachment_terms_are_both_required(self):
        from observatory.osaka_stores import sheet_url, BASE

        index = FEEDS["osaka-city-store-trends"].index
        html = f"""<base href="{BASE}"><h1>大規模小売店舗立地法（大店立地法）</h1>
        <div class="mol_attachfileblock">
        <a href="./cmsfiles/contents/0000373/373985/to20260930.xls">届出一覧(XLS形式, 1 MB)</a>
        <ul class="mol_ccbytop"><li><a href="https://creativecommons.org/licenses/by/4.0/deed.ja">CC BY</a></li></ul></div>"""
        self.assertEqual(
            sheet_url(html.encode(), index, "届出一覧", "to")[1],
            BASE + "cmsfiles/contents/0000373/373985/to20260930.xls",
        )
        for invalid in [
            html.replace(BASE, "https://example.org/"),
            html.replace("by/4.0", "by-nc/4.0"),
            html + "<base href='/'>",
        ]:
            with self.assertRaises(ValueError):
                sheet_url(invalid.encode(), index, "届出一覧", "to")
