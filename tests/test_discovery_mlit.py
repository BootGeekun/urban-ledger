from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import discovery_mlit as discovery


def page(rows, title="認定民間都市再生事業計画一覧（令和８年12月２日現在）"):
    return f"""<html><h3>{title}</h3><table><tbody>
      <tr><td>認定<br>番号</td><td>認定民間都市再生事業の名称</td><td>ビル名・愛称等</td>
      <td>都市再生緊急整備地域</td><td>認定日</td></tr>{rows}
    </tbody></table></html>""".encode()


class MlitUrbanCertificationTest(unittest.TestCase):
    def test_collects_stable_number_dates_alias_location_and_document(self):
        body = page("""
          <tr><td>20</td><td><a href="/common/000119283.pdf">東京スクエアガーデン</a></td>
            <td>東京スクエアガーデン</td><td>東京都中央区<br>（東京都心・臨海地域）</td>
            <td><font>平成24年6月29日</font><br>令和7年6月30日変更</td></tr>
          <tr><td>21</td><td><a href="/report/press/toshi05_hh_000385.html">みなとみらい５２街区開発事業</a></td>
            <td>52街区プロジェクト</td><td>神奈川県横浜市</td><td>令和8年12月2日</td></tr>
        """)
        record = discovery.collect(discovery.SOURCE, lambda url: body)[0]
        self.assertEqual(record["id"], "20")
        self.assertEqual(record["title"], "東京スクエアガーデン")
        self.assertEqual(record["region"], "東京都中央区 （東京都心・臨海地域）")
        self.assertEqual(record["areaCodes"], ["13000"])
        self.assertEqual(record["certifiedOn"], "2012-06-29")
        self.assertEqual(record["changedOn"], ["2025-06-30"])
        self.assertNotIn("aliases", record)
        self.assertEqual(record["documents"], [{
            "title": "東京スクエアガーデン", "url": "https://www.mlit.go.jp/common/000119283.pdf",
        }])
        second = discovery.collect(discovery.SOURCE, lambda url: body)[1]
        self.assertEqual(second["aliases"], ["52街区プロジェクト"])
        self.assertEqual(second["sourceLinks"], [
            "https://www.mlit.go.jp/report/press/toshi05_hh_000385.html",
        ])
        self.assertNotIn("documents", second)

    def test_actual_index_is_readable_and_has_unique_stable_ids(self):
        from urllib.request import urlopen

        with urlopen(discovery.INDEX_URL, timeout=30) as response:
            body = response.read()
        records = discovery.rows(body)
        ids = [record["id"] for record in records]
        self.assertGreater(len(records), 100)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(record["title"] and record["region"] for record in records))

    def test_rejects_changed_structure_duplicate_ids_bad_dates_and_unofficial_links(self):
        row = lambda n, date, link="/common/1.pdf": (
            f'<tr><td>{n}</td><td><a href="{link}">事業</a></td><td>別名</td>'
            f'<td>大阪府大阪市</td><td>{date}</td></tr>'
        )
        bad_pages = (
            page(row("1", "令和8年2月30日")),
            page(row("1", "令和8年1月1日", "https://example.org/file.pdf")),
            page(row("1", "令和8年1月1日") + row("1", "令和8年1月2日")),
            page(row("1", "令和8年1月1日"), title="別の一覧"),
            page(""),
        )
        for body in bad_pages:
            with self.subTest(body=body), self.assertRaises(ValueError):
                discovery.rows(body)

    def test_rejects_unknown_source(self):
        with self.assertRaises(ValueError):
            discovery.collect("unknown", lambda _: b"")


if __name__ == "__main__":
    unittest.main()
