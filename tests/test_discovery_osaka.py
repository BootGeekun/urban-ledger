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
# Reduced HTML fixtures from the Osaka City public listing/notice observed
# 2026-12-26, preserving the relevant content structure and labels.
PRESS_URL = "https://www.city.osaka.lg.jp/hodoshiryo/toshikeikaku/0000692534.html"
PROPOSAL_NAME = "特定街区の決定（堂島浜一丁目特定街区）"
PRESS_LISTING = f"""
<div class="mol_textblock">
<p>都市計画案の公衆縦覧及び意見書の受付を実施します。</p>
<p><a href="{PRESS_URL}">大阪市都市計画案の公衆縦覧及び意見書の受付を実施します。</a></p>
<p>都市計画案の名称</p><p>{PROPOSAL_NAME}</p></div>
"""
PRESS_NOTICE = f"""
<h1>報道発表資料　大阪都市計画案の公衆縦覧及び意見書の受付を実施します</h1>
<div id="mol_contents">
<div class="sub_h3_box"><h3>令和8年12月23日　14時発表</h3></div>
<a class="mol_anchor_name"></a>
<div class="sub_h4_box"><h4>1．都市計画案の名称</h4></div>
<div class="mol_textblock"><p>{PROPOSAL_NAME}</p></div>
<a class="mol_anchor_name"></a>
<div class="sub_h4_box"><h4>2．縦覧期間及び縦覧場所</h4></div>
<div class="mol_textblock"><ul><li>縦覧期間：令和8年12月24日（木曜日）から令和9年1月13日（水曜日）まで<br></li>
<li>縦覧場所：大阪市役所</li></ul><p>（注）令和8年12月29日から12月31日は除く。</p></div>
<a class="mol_anchor_name"></a>
<div class="sub_h4_box"><h4>3．意見書の提出期間及び提出方法</h4></div>
<div class="mol_textblock"><ul><li>提出期間：令和8年12月25日から令和9年1月14日まで</li></ul></div>
</div>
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



    def press_collect(self, active=PRESS_LISTING, notice=PRESS_NOTICE, archived=PROPOSAL_PDF, calls=None):
        current = PLANNING_HTML.replace(
            "<div><h2>都市計画案縦覧のお知らせ</h2></div>\n<div><p>現在、縦覧を行っている案件はありません。</p></div>",
            "<div><h2>都市計画案縦覧のお知らせ</h2></div>\n" + active)
        def get(url):
            if calls is not None:
                calls.append(url)
            if url == SOURCES[PLANNING]["url"]:
                return listing(PLANNING, current)
            if url == PRESS_URL:
                return notice.encode()
            if url.endswith(("/draft.pdf", "/proposals.pdf")):
                return url.rsplit("/", 1)[1].encode()
            raise AssertionError("Unexpected URL: " + url)
        with patch("discovery_osaka.pdf_text", side_effect=lambda b:
                   DRAFT_PDF if b == b"draft.pdf" else archived):
            return collect(PLANNING, get)

    def test_linked_notice_adds_one_proposal_uses_inspection_not_opinion_dates(self):
        items = self.press_collect()
        self.assertEqual(len(items), 4)
        item = next(i for i in items if i["title"] == PROPOSAL_NAME)
        self.assertEqual(item["inspectionType"], "proposal")
        self.assertEqual((item["startsOn"], item["endsOn"]), ("2026-12-24", "2027-01-13"))
        self.assertEqual(item["url"], PRESS_URL)
        self.assertNotEqual(item["id"], next(i for i in items if "二丁目" in i["title"])["id"])

    def test_linked_notice_archive_identity_remains_stable(self):
        archive = PROPOSAL_PDF + "特定街区の決定     令和8年12月24日 から\n(堂島浜一丁目特定街区) 令和9年1月13日 まで\n"
        active_id = next(i["id"] for i in self.press_collect() if i["title"] == PROPOSAL_NAME)
        archived = self.press_collect(archived=archive)
        self.assertEqual(len(archived), 4)
        item = next(i for i in archived if i["id"] == active_id)
        self.assertIn("archiveIndexUrl", item)
        self.assertIn("url", item)
        archived_only = self.press_collect(active="<div><p>現在、縦覧を行っている案件はありません。</p></div>", archived=archive)
        self.assertEqual(len(archived_only), 4)
        self.assertIn(active_id, {i["id"] for i in archived_only})

    def test_linked_notice_rejects_missing_or_conflicting_evidence(self):
        scenarios = [
            PRESS_NOTICE.replace("縦覧期間：", "提出期間："),
            PRESS_NOTICE.replace("令和9年1月13日", "令和8年12月1日"),
            PRESS_NOTICE.replace("令和9年1月13日", "令和9年1月"),
            PRESS_NOTICE.replace("令和9年1月13日", "令和9年2月30日"),
            PRESS_NOTICE.replace(PROPOSAL_NAME, "別の都市計画案"),
            PRESS_NOTICE.replace("1．都市計画案の名称", "1．関連資料"),
            PRESS_NOTICE.replace("2．縦覧期間及び縦覧場所", "2．意見書の提出期間"),
            PRESS_NOTICE.replace("縦覧場所：大阪市役所", "縦覧期間：令和8年9月1日から令和8年9月2日まで"),
            PRESS_NOTICE.replace("<h1>報道発表資料", "<h1>別案件の"),
            PRESS_NOTICE.replace("令和8年12月24日（木曜日）から", "令和8年12月24日（木曜日）（予定）から"),
        ]
        for notice in scenarios:
            with self.subTest(notice=notice[:130]), self.assertRaises(ValueError):
                self.press_collect(notice=notice)

    def test_linked_notice_does_not_fetch_unverified_links_or_ignore_ambiguity(self):
        for active in (
            PRESS_LISTING.replace(PRESS_URL, "https://example.org/hodoshiryo/toshikeikaku/0000692534.html"),
            PRESS_LISTING.replace(PRESS_URL, PRESS_URL + "?other=1"),
            PRESS_LISTING.replace(PRESS_URL, "https://www.city.osaka.lg.jp/other/0000692534.html"),
            PRESS_LISTING.replace(PROPOSAL_NAME, PROPOSAL_NAME + "</p><p>別の案"),
            PRESS_LISTING + PRESS_LISTING,
            PRESS_LISTING.replace("都市計画案の名称", "案の説明"),
            PRESS_LISTING + "<p>現在、縦覧を行っている案件はありません。</p>",
        ):
            calls = []
            with self.subTest(active=active[:110]), self.assertRaises(ValueError):
                self.press_collect(active=active, calls=calls)
            self.assertNotIn(PRESS_URL, calls)

    def test_linked_notice_rejects_additional_official_press_link_in_list(self):
        from discovery_validation import DiscoveryReason, DiscoveryValidationError
        other = "https://www.city.osaka.lg.jp/hodoshiryo/toshikeikaku/0000692535.html"
        for href in (other, other + "?document=1", "/hodoshiryo/toshikeikaku/0000692535.html"):
            calls = []
            extra = f'<div class="mol_textblock"><ul><li><a href="{href}">別の都市計画案の縦覧について</a></li></ul></div>'
            with self.subTest(href=href):
                with self.assertRaises(DiscoveryValidationError) as caught:
                    self.press_collect(active=PRESS_LISTING + extra, calls=calls)
                self.assertEqual(caught.exception.reason, DiscoveryReason.OSAKA_NOTICE_LINK)
                self.assertTrue(all(url == SOURCES[PLANNING]["url"] or url.endswith("/draft.pdf") for url in calls))

    def test_linked_notice_ignores_unrelated_navigation_links(self):
        calls = []
        extra = ('<ul><li><a href="https://www.city.osaka.lg.jp/toshikeikaku/page/0000562637.html">都市計画原案に関する公聴会</a></li>'
                 '<li><a href="https://example.org/hodoshiryo/toshikeikaku/0000692535.html">参考</a></li></ul>'
                 '<div><h3>参考資料</h3></div><div><a href="/hodoshiryo/toshikeikaku/0000692535.html">過去の報道発表</a></div>')
        items = self.press_collect(active=PRESS_LISTING + extra, calls=calls)
        self.assertEqual(items, self.press_collect())
        self.assertEqual(len(calls), 4)

    def test_notice_validation_reports_only_allowlisted_reason_codes(self):
        from discovery_validation import DiscoveryReason, DiscoveryValidationError
        from project_observation_report import safe_observation_error
        for kwargs, expected in [
            ({"active": PRESS_LISTING.replace(PRESS_URL, "https://example.org/private")}, DiscoveryReason.OSAKA_NOTICE_LINK),
            ({"notice": PRESS_NOTICE.replace(PROPOSAL_NAME, "arbitrary content")}, DiscoveryReason.OSAKA_IDENTITY),
            ({"notice": PRESS_NOTICE.replace("縦覧期間：", "提出期間：")}, DiscoveryReason.OSAKA_PERIOD),
            ({"notice": PRESS_NOTICE.replace("1．都市計画案の名称", "1．unexpected text")}, DiscoveryReason.OSAKA_NOTICE_LAYOUT),
            ({"active": PRESS_LISTING.replace("都市計画案の名称", "指示文")}, DiscoveryReason.OSAKA_NAME),
            ({"active": PRESS_LISTING + "<p>現在、縦覧を行っている案件はありません。</p>"}, DiscoveryReason.OSAKA_ACTIVE_LAYOUT),
        ]:
            with self.subTest(expected=expected), self.assertRaises(DiscoveryValidationError) as caught:
                self.press_collect(**kwargs)
            self.assertEqual(safe_observation_error(caught.exception),
                             f"Response or observation validation failed [{expected.value}]")

    def test_diagnostics_never_expose_unclassified_error_input(self):
        from discovery_validation import DiscoveryValidationError, DiscoveryReason
        from project_observation_report import safe_observation_error
        from urllib.error import HTTPError
        raw = "http://example.org/private?key=private"
        self.assertEqual(safe_observation_error(ValueError(raw)), "Response or observation validation failed")
        self.assertEqual(safe_observation_error(HTTPError(raw, 503, raw, None, None)), "HTTP Error 503")
        with self.assertRaises(TypeError):
            DiscoveryValidationError(raw)
        known = DiscoveryValidationError(DiscoveryReason.OSAKA_IDENTITY)
        known.args = (raw,)
        self.assertNotIn(raw, safe_observation_error(known))
