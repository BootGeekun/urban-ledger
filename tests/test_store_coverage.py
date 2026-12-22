"""Review a missing store page instead of treating it as an empty annual list."""

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from observatory.catalog import FEEDS
from observatory.inputs import Reader
from observatory.projects import sakai_stores, stores


def collect(pages, source="sakai-store-filings"):
    feed = FEEDS[source]
    reader = Reader(feed.roots, lambda url, size: pages[url].encode())
    parser = sakai_stores if source == "sakai-store-filings" else stores
    return parser(reader, feed.index)


def sakai_pages():
    index = FEEDS["sakai-store-filings"].index
    pages = {index: ""}
    for slug, title in (
        ("shinsetsu", "新設の届出（法第5条第1項関係）について"),
        ("haishi", "廃止の届出（法第6条第5項関係）について"),
    ):
        link = index.replace("index.html", slug + "/index.html")
        pages[index] += f'<a href="{link}">{title}</a>'
        pages[link] = ""
        for year in (7, 8):
            url = link.replace("index.html", f"r{year}_{slug}/index.html")
            heading = f"令和{year}年度 {title}"
            pages[link] += f'<a href="{url}">{heading}</a>'
            pages[url] = f"<h1>{heading}</h1>"
            if slug == "haishi":
                pages[url] += "<p>今年度の届出はございません。</p>"
            else:
                pages[url] += (
                    "<table><tr><th>店舗名称（所在地）</th><th>届出日</th><th>新設日</th></tr>"
                    f"<tr><td>店舗（南区）</td><td>令和{year}年5月1日</td>"
                    f"<td>令和{year}年12月1日</td></tr></table>"
                )
    return pages


class Notices(unittest.TestCase):
    def test_sakai_requires_both_pages_for_both_fiscal_years(self):
        self.assertEqual(len(collect(sakai_pages())[1]), 2)
        for year in (7, 8):
            for slug in ("shinsetsu", "haishi"):
                pages = sakai_pages()
                url = next(u for u in pages if u.endswith(f"/{slug}/index.html"))
                pages[url] = pages[url].replace(f"r{year}_{slug}", "moved")
                with self.subTest(year=year, page=slug), self.assertRaises(ValueError):
                    collect(pages)

    def test_sakai_no_filings_needs_the_correct_page_and_visible_confirmation(self):
        pages = sakai_pages()
        url = next(u for u in pages if u.endswith("/r8_haishi/index.html"))
        page = pages[url]
        for invalid in (
            page.replace("令和8年度", "令和7年度"),
            page.replace("第6条第5項", "第6条第2項"),
            page.replace("<p>", "<!--").replace("</p>", "-->"),
            page.replace("今年度の届出はございません。", ""),
        ):
            pages[url] = invalid
            with self.subTest(body=invalid), self.assertRaises(ValueError):
                collect(pages)

    def test_a_new_folder_layout_must_not_silently_reuse_the_two_older_years(self):
        pages = sakai_pages()
        url = next(u for u in pages if u.endswith("/shinsetsu/index.html"))
        pages[url] += '<a href="new.html">令和9年度 新設の届出（法第5条第1項関係）について</a>'
        with self.assertRaises(ValueError):
            collect(pages)

    def test_prefecture_new_and_changed_have_similar_columns_but_distinct_articles(self):
        source = "osaka-retail-filings"
        index = FEEDS[source].index
        pages = {index: ""}
        for year in (7, 8):
            for law, title in (
                ("5-1", "新設（5条1項関係）"),
                ("6-2", "変更（6条2項関係）"),
                ("6-5", "廃止（6条5項関係）"),
            ):
                url = index.replace("index.html", f"{year:02}-{law}.html")
                pages[index] += f'<a href="{url}">令和{year}年度</a>'
                pages[url] = (
                    f"<h1>令和{year}年度 {title} 届出状況</h1>"
                    "<table><tr><th>店舗の名称・所在地</th><th>届出日</th>"
                )
                if law == "6-5":
                    pages[url] += "<th>基準面積以下となる日</th></tr><tr><td></td></tr></table>"
                else:
                    pages[url] += (
                        "</tr><tr><td>店舗<br>大東市乙</td>" f"<td>令和{year}年5月1日</td></tr></table>"
                    )
        self.assertEqual(len(collect(pages, source)[1]), 4)
        url = index.replace("index.html", "08-5-1.html")
        for changes in (
            {index: pages[index].replace("08-5-1", "missing")},
            {index: pages[index] + '<a href="new.html">令和9年度 新設（5条1項関係）届出状況</a>'},
            {url: pages[url.replace("5-1", "6-2")]},
            {url: pages[url].split("</tr>")[0] + "</tr></table>"},
        ):
            with self.subTest(page=next(iter(changes))), self.assertRaises(ValueError):
                collect({**pages, **changes}, source)
