import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import discovery_tokyo as discovery


class TokyoDiscoveryTest(unittest.TestCase):
    def test_eia_uses_receipt_numbers_and_procedural_status(self):
        rows = """
        <table><tr><td>受付<br>番号</td><td>事業機関</td><td>事業名称</td><td>事業地住所</td>
        <td>対象事業</td><td>実施状況</td><td>詳細</td></tr>
        <tr><td>403</td><td>民間</td><td>新空港線建設事業</td><td>大田区蒲田</td>
        <td>鉄道の建設</td><td>調査計画書</td><td><a href="403dtl.html">詳細</a></td></tr>
        <tr><td>379</td><td>民間</td><td>再開発事業（廃止届）</td><td>中野区</td>
        <td>高層建築物</td><td>手続完了</td><td><a href="379dtl.html">詳細</a></td></tr></table>"""
        active, closed = discovery.tokyo_eia_rows(rows.encode())
        self.assertEqual(active["id"], "403")
        self.assertEqual(active["status"], "調査計画書")
        self.assertEqual(active["trackUrl"], active["url"])
        self.assertNotIn("trackUrl", closed)
        with self.assertRaisesRegex(ValueError, "受付番号"):
            discovery.tokyo_eia_rows(rows.replace("403dtl.html", "401dtl.html").encode())

        detail = """
        <table><tr><th>事業名称</th><td>新空港線建設事業〔受付番号：403〕</td></tr>
        <tr><th>事業者</th><td>羽田エアポートライン株式会社</td></tr>
        <tr><th>■ 調査計画書</th><th><a href="https://www.kankyo.metro.tokyo.lg.jp//assessment/reading_guide/oshirase/403/">図書</a></th></tr>
        <tr><th>受付</th><td>受付日：R8/7/21</td><td>公示日：R8/8/7</td></tr>
        <tr><th>■ 評価書案</th></tr><tr><th>受付</th><td>受付日：</td></tr></table>"""
        facts = discovery.extract_detail(discovery.TOKYO_EIA, active["url"], detail.encode())
        self.assertEqual([step["stage"] for step in facts["procedures"]], ["調査計画書"])
        self.assertEqual(facts["documents"][0]["url"],
                         "https://www.kankyo.metro.tokyo.lg.jp/assessment/reading_guide/oshirase/403/")

    def test_council_inherits_shared_document_and_deduplicates_host_index(self):
        source = discovery.TOKYO_COUNCIL
        index = discovery.SOURCES[source]["url"]
        meeting = index + "/toshikei255"
        agenda = meeting + "/a"
        fixtures = {
            index: (f'<a href="{meeting}">第255回東京都都市計画審議会（令和８年11月17日開催）</a>'
                    f'<a href="{meeting}">第255回東京都都市計画審議会 令和8年11月17日開催</a>'),
            meeting: f'<a href="{agenda}">第255回東京都都市計画審議会議案一覧及び議案・資料</a>',
            agenda: """
            <h1>第255回東京都都市計画審議会議案一覧及び議案・資料 令和8年11月17日開催</h1>
            <table><tr><td>議事日程</td><td>議題番号</td></tr>
            <tr><td rowspan="2">日程第３</td><td>議第7741号</td><td>国立都市計画都市高速鉄道</td>
            <td>変更</td><td>東日本旅客鉄道南武線</td>
            <td rowspan="2"><a href="/documents/d/toshiseibi/gidai7741-7743">リンク</a></td></tr>
            <tr><td>議第7742号</td><td>立川都市計画都市高速鉄道</td><td>変更</td><td>東日本旅客鉄道南武線</td></tr>
            <tr><td>日程第４</td><td>議第7746号</td><td>東京都市計画地区計画</td><td>決定</td>
            <td>東池袋三・四丁目地区地区計画</td><td></td></tr></table>""",
        }
        records = discovery.collect(source, lambda url: fixtures[url].encode())
        first, second, last = records
        self.assertEqual(second["id"], "255-7742")
        self.assertEqual(first["documentUrl"], second["documentUrl"])
        self.assertEqual(last["meetingDate"], "2026-11-17")
        self.assertEqual(last["action"], "決定")
        self.assertEqual(last["status"], "都市計画審議会議案")
        self.assertNotIn("documentUrl", last)
        with self.assertRaisesRegex(ValueError, "開催情報"):
            discovery.council_rows(fixtures[agenda].encode(), agenda, 255, "2026-11-18")

    def test_yokohama_tracks_modern_toc_without_following_sibling_projects(self):
        base = discovery.SOURCES[discovery.YOKOHAMA_EIA]["url"]
        toc = base.removesuffix("index.html") + "108-mokuji/index.html"
        old = base.removesuffix("index.html") + "shidaijigyou-25.html"
        index = f"""<main><h1>横浜市内の事業</h1><a href="{toc}">108．新しい開発事業 環境影響評価⼿続</a>
        <a href="{old}">25.高速横浜環状南線 環境影響評価の手続</a></main>"""
        first, second = discovery.yokohama_rows(index.encode())
        self.assertEqual(first, {"id": "108", "title": "新しい開発事業", "url": toc, "trackUrl": toc})
        self.assertEqual(second["id"], "25")
        self.assertNotIn("trackUrl", second)
        detail = f"""<main><h1>108.新しい開発事業 環境影響評価手続</h1><a href="108_houhousyo.html">方法書</a>
        <a href="{old}">関連事業</a></main>"""
        facts = discovery.extract_detail(discovery.YOKOHAMA_EIA, toc, detail.encode())
        self.assertEqual(facts["documents"], [
            {"title": "方法書", "url": toc.removesuffix("index.html") + "108_houhousyo.html"}
        ])
        with self.assertRaisesRegex(ValueError, "案件番号"):
            discovery.yokohama_rows(index.replace("108-mokuji", "107-mokuji").encode())
