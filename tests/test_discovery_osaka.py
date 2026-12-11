from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from discovery_osaka import CITY_EIA, PLANNING, PREF_EIA, SOURCES, collect, extract_detail


def table(headers, rows, caption=None):
    label = f"<caption>{caption}</caption>" if caption else ""
    columns = "".join(f"<th>{name}</th>" for name in headers)
    return f"<table>{label}<tbody><tr>{columns}</tr>{rows}</tbody></table>"


def listing(source, main):
    content_id = "tmp_contents" if source == PREF_EIA else "mol_contents"
    return f'<h1>{SOURCES[source]["project"]}</h1><div id="{content_id}">{main}</div>'.encode()


CITY_HEADERS = ["番号", "事業名称", "事業計画地", "種類", "規模"]
PLANNING_HTML = """
<div><h2>地区計画等原案縦覧のお知らせ </h2></div>
<div><p>現在、縦覧を⾏っている案件はありません。</p></div>
<div><h3>参考</h3></div><div><a href="irrelevant.html">参考</a></div>
<div><h2>都市計画案縦覧のお知らせ</h2></div>
<div><p>現在、縦覧を行っている案件はありません。</p></div>
<div><h2>過去の地区計画等原案及び都市計画案の縦覧</h2></div>
<div><a href="./cmsfiles/contents/0000444/444122/draft.pdf">過去の地区計画等原案の縦覧</a>
<a href="./cmsfiles/contents/0000444/444122/proposals.pdf">過去の都市計画案の縦覧</a></div>
"""
DRAFT_PDF = """過去の地区計画等原案の縦覧
          件   名          縦覧期間
                     令和7年7月30日     から
柴島地区地区計画の決定
                     令和7年8月13日     まで
"""
PROPOSAL_PDF = """過去の都市計画案の縦覧
                   件   名                           縦覧期間
特定街区の決定                                        令和8年5月28日    から
（堂島浜二丁目特定街区）                                   令和8年6月11日    まで
道路の変更                                      平成23年1月28日   から
（海老江梅田線、3号大阪駅                  平成23年2月14日
                                                        まで
北2号線）
"""


class OsakaDiscoveryTest(unittest.TestCase):
    def test_city_register_and_project_specific_document_links(self):
        body = listing(CITY_EIA, table(CITY_HEADERS,
            '<tr><th>５８</th><td><a href="/kankyo/page/0000632408.html#detail">試験事業</a></td>'
            '<td>北区</td><td>大規模建築物</td><td>200メートル</td></tr>'))
        [item] = collect(CITY_EIA, lambda url: body)
        self.assertEqual(item["id"], "city-58")
        self.assertEqual(item["location"], "北区")
        self.assertTrue(item["trackUrl"].endswith("/0000632408.html"))
        detail = extract_detail(CITY_EIA, item["trackUrl"], """
            <h1>試験事業</h1><div id="mol_contents">
            <a href="./cmsfiles/contents/0000632/632408/method.pdf">方法書（PDF形式, 200KB）</a>
            <a href="./cmsfiles/contents/0000632/632408/method.pdf#same">方法書</a>
            <a href="./cmsfiles/contents/0000632/632409/unrelated.pdf">別案件</a>
            <a href="https://example.org/kankyo/cmsfiles/contents/0000632/632408/unsafe.pdf">外部資料</a>
            </div>""".encode())
        self.assertEqual(detail, {
            "title": "試験事業",
            "documents": [{
                "url": "https://www.city.osaka.lg.jp/kankyo/cmsfiles/contents/0000632/632408/method.pdf",
                "title": "方法書",
            }],
        })

    def test_city_requires_a_checked_table_and_rejects_duplicate_project_numbers(self):
        empty = table(CITY_HEADERS, '<tr><td colspan="5">対象事業はありません。</td></tr>')
        self.assertEqual(collect(CITY_EIA, lambda url: listing(CITY_EIA, empty)), [])
        row = "<tr><th>1</th><td>試験案件</td><td>北区</td><td>鉄道</td><td>2km</td></tr>"
        for broken in (b"\xff", b"<h1>503</h1>", listing(CITY_EIA, table(CITY_HEADERS, "")),
                       listing(CITY_EIA, table(CITY_HEADERS, row * 2))):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                collect(CITY_EIA, lambda url: broken)

    def test_prefecture_namespaces_numbers_and_keeps_month_precision(self):
        ordinance = table(["番号", "事業名", "事業者", "事業の種類", "方法書 受理", "準備書 受理",
                           "評価書 受理", "備考", "事後調査"], """
            <tr><th>1</th><td><a href="/o120070/kankyohozen/assess/a.html">試験案件</a></td>
            <td>事業者名</td><td>開発行為</td><td>平成19年<br>7月23日</td>
            <td colspan="4">準備書提出時点から 堺市アセス条例に引き継がれました(※)</td></tr>""", "条例対象事業の表")
        law = table(["番号", "事業名", "配慮書受理", "方法書受理", "準備書受理", "評価書受理"],
                    "<tr><th>1</th><td>別案件</td><td>-</td><td>令和元年5月7日</td><td></td><td></td></tr>", "法律対象事業の表")
        guide = table(["番号", "事業名", "評価書受理"], "<tr><th>1</th><td>旧案件</td><td>平成11 1月</td></tr>", "要綱対象事業（本則）の表")
        guide_plan = table(["番号", "事業名", "大阪府都市計画 地方審議会"],
                           '<tr><td colspan="3">該当なし</td></tr>', "要綱対象事業（都市計画）の表")
        results = collect(PREF_EIA, lambda url: listing(PREF_EIA, ordinance + law + guide + guide_plan))
        self.assertEqual([item["id"] for item in results], ["guideline-1", "law-1", "ordinance-1"])
        self.assertEqual(results[0]["stageDates"], {"評価書受理": "1999-01"})
        self.assertEqual(results[1]["stageDates"], {"方法書受理": "2019-05-07"})
        self.assertEqual(results[2]["stageDates"], {"方法書受理": "2007-07-23"})

    def test_planning_reads_both_pdfs_and_matches_current_archive_identity(self):
        current = PLANNING_HTML.replace(
            "<div><p>現在、縦覧を行っている案件はありません。</p></div>",
            '<div><table><tr><td><a href="/toshikeikaku/page/0000690000.html">特定街区の決定（堂島浜二丁目特定街区）</a></td>'
            "<td>令和8年5月28日から令和8年6月11日まで</td></tr></table></div>",
        )

        def get(url):
            if url == SOURCES[PLANNING]["url"]:
                return listing(PLANNING, current)
            return url.rsplit("/", 1)[1].encode()

        with patch("discovery_osaka.pdf_text", side_effect=lambda body:
                   DRAFT_PDF if body == b"draft.pdf" else PROPOSAL_PDF):
            items = collect(PLANNING, get)
        self.assertEqual(len(items), 3)
        planning = next(item for item in items if "堂島浜" in item["title"])
        self.assertEqual(planning["startsOn"], "2026-05-28")
        self.assertTrue(planning["url"].endswith("/0000690000.html"))
        self.assertTrue(planning["archiveIndexUrl"].endswith("/444122/proposals.pdf"))
        old = next(item for item in items if item["startsOn"] == "2011-01-28")
        self.assertIn("大阪駅北2号線", old["title"])

    def test_planning_rejects_unexplained_empty_current_and_broken_pdf(self):
        broken = PLANNING_HTML.replace("現在、縦覧を行っている案件はありません。", "")
        with patch("discovery_osaka.pdf_text", return_value=DRAFT_PDF), self.assertRaises(ValueError):
            collect(PLANNING, lambda url: listing(PLANNING, broken))
        with patch("discovery_osaka.pdf_text", return_value=DRAFT_PDF.replace("まで", "")), self.assertRaises(ValueError):
            collect(PLANNING, lambda url: listing(PLANNING, PLANNING_HTML))
