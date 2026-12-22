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


def city_detail(blocks):
    body = f'<h1>試験事業</h1><div id="mol_contents"><div><h2>手続きの実施状況</h2></div>{blocks}</div>'
    return extract_detail(CITY_EIA, "https://www.city.osaka.lg.jp/kankyo/page/0000632408.html", body.encode())


def procedure(stage, document, first_line):
    return (f'<div><h3>{stage}手続き</h3></div><div class="mol_textblock"><ul>'
            f'<li><strong>{document}</strong><br>{first_line}<br>公告：令和6年1月2日</li>'
            '<li><strong>市長意見</strong>：令和6年2月29日</li></ul></div>')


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
    def test_only_single_explicit_capacity_or_road_length_is_retained(self):
        rows = [("道路", "長さ 4.3キロメートル"), ("道路", "長さ 約4.3キロメートル"),
                ("道路", "長さ 4.3キロメートル（1期のみ）"), ("鉄道", "長さ 4.3キロメートル"),
                ("廃棄物処理施設（ごみ処理施設）", "処理能力 一日あたり600トン"),
                ("廃棄物処理施設", "処理能力 1日あたり600トンから900トン")]
        body = listing(CITY_EIA, table(CITY_HEADERS, "".join(
            f"<tr><th>{n}</th><td>試験{n}</td><td>北区</td><td>{kind}</td><td>{note}</td></tr>"
            for n, (kind, note) in enumerate(rows, 1))))
        self.assertEqual({r["id"]: r["scaleNote"] for r in collect(CITY_EIA, lambda url: body) if "scaleNote" in r},
                         {"city-1": rows[0][1], "city-5": rows[4][1]})

    def test_only_the_published_scale_column_is_read(self):
        from discovery_osaka import comparison_scale, page
        for note in ("道路の建設 4車線、延長 4.3キロメートル", "廃棄物処理施設の建設 処理能力 1日あたり600トン",
                     "道路の建設 4車線、延長 約4.3キロメートル", "道路の建設 延長4.3キロメートル、延長7キロメートル"):
            row = page(f"<table><tr><td>1</td><td>{note}</td></tr></table>".encode()).xpath("//td")
            self.assertIsNone(comparison_scale("guideline", ["番号", "事業名"], row))
            expected = None if "約" in note or note.count("延長") > 1 else note
            self.assertEqual(comparison_scale("guideline", ["番号", "事業概要"], row), expected)

    def test_city_submission_dates_keep_submission_and_sending_separate(self):
        detail = city_detail(
            procedure("配慮書", "計画段階環境配慮書", "送付：令和元年5月31日")
            + '<div><h3>方法書手続き</h3></div><a class="mol_anchor_name" name="jyokyo"></a>'
            + '<div class="mol_textblock"><ul><li><strong>環境影響評価方法書<br></strong>'
            + '送付：平成24年12月25日<br>公告：平成25年1月18日</li></ul></div>'
            + procedure("準備書", "環境影響評価準備書", "　提出：平成１１年１月８日")
            + procedure("評価書", "環境影響評価書", "大阪府へ提出：平成11年12月16日"))
        self.assertEqual(detail["submissionDates"], {
            "配慮書送付": "2019-05-31", "方法書送付": "2012-12-25",
            "準備書提出": "1999-01-08", "評価書提出": "1999-12-16",
        })

    def test_city_requires_a_matching_stage_document_and_first_dated_line(self):
        valid = procedure("準備書", "環境影響評価準備書", "提出：平成11年1月8日")
        for other in ("受理：令和6年2月5日", "公告：令和6年2月1日<br>送付：令和6年2月2日",
                      "意見書提出：令和6年1月1日", "送付：令和5年2月29日", "提出：令和6年2月",
                      "提出：令和6年1月1日予定", "送付：令和6年1月1日<em>予定</em>"):
            with self.subTest(other=other):
                self.assertNotIn("submissionDates", city_detail(procedure("評価書", "環境影響評価書", other)))
        for other in (
            valid.replace("準備書手続き", "方法書手続き"), valid.replace("準備書手続き", "準備書手続き（参考）"),
            valid.replace("</h3></div>", "</h3></div><div><h3>関連資料</h3></div>"),
            "<div><h2>別の資料</h2></div>" + valid,
        ):
            with self.subTest(other=other):
                self.assertNotIn("submissionDates", city_detail(other))

    def test_city_duplicate_dates_or_headings_withhold_just_that_stage(self):
        method = procedure("方法書", "環境影響評価方法書", "送付：平成24年12月25日")
        assessment = procedure("評価書", "環境影響評価書", "送付：平成28年11月1日")
        for duplicate in (method + method, method.replace("公告：", "提出："),
                          method + '<div class="mol_textblock">送付：平成24年12月26日</div>'):
            self.assertEqual(city_detail(duplicate + assessment)["submissionDates"], {"評価書送付": "2016-11-01"})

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
