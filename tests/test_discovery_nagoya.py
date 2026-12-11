from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import discovery_nagoya as nagoya


def page(heading, body):
    return f'<article id="content"><div id="voice"><h1>{heading}</h1>{body}</div></article>'.encode()


def current(rows):
    return page(
        "環境アセスメント実施事業一覧（手続中）",
        f'<h2>手続中の事業一覧</h2><ul class="captionlink clearfix">{rows}</ul>',
    )


def listing(anchor, children=""):
    return f'<li><span class="captionlinktitle">{anchor}</span>{children}</li>'


def finished(rows):
    label = '<a href="old/index.html">平成25年4月以降に手続を終了した事業一覧</a>'
    group = listing(label, f"<ul>{rows}</ul>")
    return page(
        "環境アセスメント実施事業一覧（手続終了）",
        f'<h2>手続を終了した事業一覧</h2><ul class="captionlink clearfix">{group}</ul>',
    )


class EiaDiscovery(unittest.TestCase):
    def test_current_and_finished_share_project_ids_and_follow_status_links(self):
        project = listing(
            '<a href="1040451/index.html">64.（仮称）千種駅前計画</a>',
            '<ul><li><a href="1040451/1040774.html">千種駅前計画に係る手続の状況</a></li></ul>',
        )
        index_link = listing(
            '<a href="map.html">環境アセスメント実施事業の実施位置（手続中）</a>'
        )
        response = {
            nagoya._EIA_CURRENT: current(project + index_link),
            nagoya._EIA_FINISHED: finished('<li><a href="old/example.html">57.御園座タワー建設事業</a></li>'),
        }
        records = nagoya.collect("nagoya-eia", response.__getitem__)
        self.assertEqual([record["id"] for record in records], ["64", "57"])
        self.assertEqual(records[0]["title"], "（仮称）千種駅前計画")
        self.assertTrue(records[0]["trackUrl"].endswith("/1040451/1040774.html"))
        self.assertNotIn("trackUrl", records[1])

        response[nagoya._EIA_CURRENT] = current(listing('<a href="project.html">65.新事業</a>'))
        response[nagoya._EIA_FINISHED] = finished(
            '<li><a href="old/example.html">64.（仮称）千種駅前計画</a></li>'
        )
        archived = nagoya.collect("nagoya-eia", response.__getitem__)[1]
        self.assertEqual(archived["id"], records[0]["id"])
        self.assertEqual(archived["status"], "手続終了")

    def test_status_details_capture_date_ranges_and_official_documents(self):
        contents = page("千種駅前計画の手続の状況", """
            <h2>2　事業概要</h2>
            <h3>事業者</h3><p>積水ハウス株式会社</p>
            <h3>事業実施予定地</h3><p>名古屋市東区葵三丁目</p>
            <h2>3　手続の状況</h2><h3>配慮書段階</h3><h4>計画段階環境配慮書</h4>
            <ul><li>提出年月日：令和7年9月5日</li><li>縦覧期間：令和7年9月17日から10月16日まで</li></ul>
            <p>参加者：24名<br>開催日：令和7年9月22日<br>場所：会議室</p>
            <ul><li><a href="/_res/plan.pdf">配慮書 （PDF 2.2 MB）</a></li>
                <li><a href="https://example.org/duplicate.pdf">外部資料</a></li></ul>
            <h2>4　その他</h2><a href="/other.pdf">その他の資料</a>
        """)
        result = nagoya.extract_detail("nagoya-eia", nagoya._EIA_CURRENT, contents)
        self.assertEqual(result["location"], "名古屋市東区葵三丁目")
        self.assertEqual(result["stages"], ["配慮書段階"])
        self.assertEqual(
            [(event["event"], event["date"], event.get("endDate")) for event in result["events"]],
            [("提出年月日", "2025-09-05", None), ("縦覧期間", "2025-09-17", "2025-10-16"),
             ("開催日", "2025-09-22", None)],
        )
        self.assertEqual(result["documents"], [
            {"title": "配慮書", "url": "https://www.city.nagoya.jp/_res/plan.pdf"}
        ])

    def test_fails_on_malformed_eia_row(self):
        with self.assertRaisesRegex(ValueError, "project number"):
            nagoya.collect("nagoya-eia", lambda url: current(listing('<a href="x.html">案件</a>')))


class PlanningDiscovery(unittest.TestCase):
    def notices(self, current_section="<p>縦覧中の都市計画案等はありません。</p>", qualified=""):
        return page("都市計画関係 縦覧等のお知らせ", f"""
            <h2>縦覧等のお知らせについて</h2>{current_section}
            <h3>過去の縦覧等について</h3>
            <table><thead><tr><th>縦覧等内容</th><th>縦覧等期間・期日</th></tr></thead><tbody>
              <tr><td>都市計画案の縦覧（地区計画の決定／東茶屋四丁目物流拠点地区）</td>
              <td>令和8年8月26日から<br>令和8年9月9日まで</td></tr>
              <tr><td>都市計画案の縦覧（道路の変更/広井町線地下道2号線）{qualified}</td>
              <td>令和7年11月26日から12月10日まで</td></tr>
            </tbody></table>
            <p>（注）都市計画道路広井町線地下道2号線について、案を取り下げました。</p>
            <h2>関連リンク</h2><ul><li><a href="1047378.html">都市計画提案にかかる都市計画の素案の閲覧（東茶屋四丁目物流拠点地区）</a></li></ul>
        """)

    def test_notice_ids_survive_withdrawal_annotation_and_preserve_different_stages(self):
        records = nagoya.collect("nagoya-planning-notices", lambda url: self.notices(qualified="（注）"))
        self.assertEqual(len(records), 3)
        earlier = nagoya.collect("nagoya-planning-notices", lambda url: self.notices())
        self.assertEqual(records[1]["id"], earlier[1]["id"])
        self.assertEqual(records[1]["status"], "取下げ")
        self.assertEqual(records[0]["planName"], records[2]["planName"])
        self.assertNotEqual(records[0]["id"], records[2]["id"])
        self.assertEqual(records[0]["startDate"], "2026-08-26")
        self.assertTrue(records[2]["trackUrl"].endswith("/1047378.html"))

    def test_fails_closed_when_current_notice_layout_cannot_be_read(self):
        with self.assertRaisesRegex(ValueError, "current planning notice layout"):
            nagoya.collect("nagoya-planning-notices", lambda url: self.notices("<p>現在開催中</p>"))

    def test_planning_proposal_date_and_document(self):
        details = page("都市計画の素案の閲覧", """
            <h2>都市計画提案にかかる都市計画の素案の閲覧</h2>
            <h3>計画提案が行われた日</h3><p>令和8年2月27日</p>
            <h3>計画提案の対象となった土地の区域</h3><p>名古屋市港区東茶屋四丁目の一部</p>
            <h3>都市計画の素案の内容</h3><ul><li><a href="/_res/plan.pdf">計画書</a></li></ul>
            <h3>閲覧期間</h3><p>令和8年3月16日から</p>
        """)
        result = nagoya.extract_detail("nagoya-planning-notices", nagoya._PLANNING, details)
        self.assertEqual(result["proposalDate"], "2026-02-27")
        self.assertEqual(result["startDate"], "2026-03-16")
        self.assertEqual(result["documents"][0]["title"], "計画書")


if __name__ == "__main__":
    unittest.main()
