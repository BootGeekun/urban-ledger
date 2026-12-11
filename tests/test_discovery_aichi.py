from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import discovery_aichi as aichi


def index_page(rows_by_caption):
    tables = "".join(
        f'<table><caption>{caption}</caption><tbody>{rows}</tbody></table>'
        for caption, rows in rows_by_caption.items()
    )
    return f'<html><h1>事業一覧</h1>{tables}</html>'.encode()


def row(title, kind="条例対象", status="配慮書手続中", href="/site/assessment/sample-project.html"):
    name = f'<a href="{href}">{title}</a>' if href else title
    return f"<tr><th>{name}</th><td>{kind}</td><td>{status}</td></tr>"


def index_fixture():
    return index_page({
        "計画段階環境配慮書": row("試験事業") + row("別の案件", status="配慮書手続終了", href="/site/assessment/another.html"),
        "環境影響評価方法書": row("方法書事業", kind="法対象", status="方法書手続中", href="/site/assessment/method.html"),
        "環境影響評価準備書": row("準備書事業", kind="法対象", status="準備書手続中", href="/site/assessment/ready.html"),
        "環境影響評価を実施した事業": row("終了事業", kind="法対象", status="令和7年 2月 3日 評価書縦覧終了", href="/site/assessment/done.html"),
        "環境影響評価の手続中に廃止した事業": row("廃止事業", kind="法対象", status="令和6年5月14日 廃止に関する公表", href="/site/assessment/abolished.html"),
    })


def detail_fixture():
    return """<html><div id="main">
      <h1>試験事業</h1>
      <table><caption>計画の概要</caption><tbody>
        <tr><th>事業者</th><td>愛知事業者</td></tr>
        <tr><th>事業の種類</th><td>風力発電所（条例対象事業）</td></tr>
        <tr><th>事業の規模</th><td>出力 最大16,500kW</td></tr>
        <tr><th>事業実施想定区域</th><td>田原市・豊橋市沖</td></tr>
      </tbody></table>
      <h2>計画段階環境配慮書手続</h2>
      <div class="mol_textblock"><p>縦覧期間 令和7年3月1日～3月31日</p>
        <p><a href="/uploaded/attachment/562051.pdf">知事意見通知日 令和7年3月31日 [PDFファイル／1.25MB]</a></p>
      </div>
      <h3>環境影響評価審査会</h3><p>令和7年3月31日 環境影響評価審査会</p>
      <h2>このページに関する問合せ先</h2><p>問合せ先</p>
    </div></html>""".encode()


def detail_without_overview_fixture():
    # The public Kitahama page is indexed with its method-stage browse period.
    return """<html><div id="main"><h1>北浜ふ頭地先公有水面埋立て</h1>
      <h2>環境影響評価方法書手続</h2>
      <p>縦覧期間 平成25年3月26日～4月25日</p>
      <h2>このページに関する問合せ先</h2><p>問合せ先</p>
    </div></html>""".encode()


class AichiEiaIndexTest(unittest.TestCase):
    def test_collects_source_local_ids_status_and_detail_links(self):
        body = index_fixture()
        calls = []
        records = aichi.collect(aichi.AICHI_EIA, lambda url: calls.append(url) or body)
        self.assertEqual(calls, [aichi.INDEX_URL])
        self.assertEqual(len(records), 6)
        current = records[0]
        self.assertEqual(current["id"], "sample-project")
        self.assertEqual(current["title"], "試験事業")
        self.assertEqual(current["projectType"], "条例対象")
        self.assertEqual(current["status"], "配慮書手続中")
        self.assertEqual(current["trackUrl"], "https://www.pref.aichi.jp/site/assessment/sample-project.html")
        self.assertEqual(current["sourceLinks"], [current["trackUrl"]])
        self.assertEqual(records[1]["trackUrl"], "https://www.pref.aichi.jp/site/assessment/another.html")
        self.assertEqual(records[4]["statusDates"], ["2025-02-03"])
        self.assertNotIn("trackUrl", records[5])
        legacy = index_page({
            "計画段階環境配慮書": row("旧事業", href=""),
            "環境影響評価方法書": row("方法書", href=""),
            "環境影響評価準備書": row("準備書", href=""),
            "環境影響評価を実施した事業": row("完了", href=""),
            "環境影響評価の手続中に廃止した事業": row("廃止", href=""),
        })
        first_id = aichi.index_rows(legacy)[0]["id"]
        self.assertEqual(first_id, aichi.index_rows(legacy)[0]["id"])
        self.assertTrue(first_id.startswith("legacy-"))

    def test_extracts_detail_overview_timeline_dates_and_project_pdfs(self):
        result = aichi.extract_detail(
            aichi.AICHI_EIA,
            "https://www.pref.aichi.jp/site/assessment/sample-project.html",
            detail_fixture(),
        )
        self.assertEqual(result["officialTitle"], "試験事業")
        self.assertEqual(result["overview"]["事業者"], "愛知事業者")
        self.assertEqual(result["overview"]["事業実施想定区域"], "田原市・豊橋市沖")
        procedure = result["procedures"][0]
        self.assertEqual(procedure["title"], "計画段階環境配慮書手続")
        self.assertEqual(procedure["events"][0], {"event": "縦覧期間", "dates": ["2025-03-01", "2025-03-31"]})
        self.assertEqual(result["documents"], [{
            "title": "知事意見通知日",
            "url": "https://www.pref.aichi.jp/uploaded/attachment/562051.pdf",
        }])

    def test_extracts_supported_procedure_dates_when_overview_table_is_absent(self):
        result = aichi.extract_detail(
            aichi.AICHI_EIA,
            "https://www.pref.aichi.jp/site/assessment/assess-kitahama.html",
            detail_without_overview_fixture(),
        )
        self.assertNotIn("overview", result)
        self.assertEqual(result["officialTitle"], "北浜ふ頭地先公有水面埋立て")
        self.assertEqual(result["procedures"], [{
            "title": "環境影響評価方法書手続",
            "events": [{"event": "縦覧期間", "dates": ["2013-03-26", "2013-04-25"]}],
        }])

    def test_legacy_inline_stage_and_date_in_separate_table_cells(self):
        url = "https://www.pref.aichi.jp/site/assessment/assess-kitahama.html"
        body = """<div id="main"><h1>北浜ふ頭地先公有水面埋立て</h1><div id="main_body">
        <p><strong>環境影響評価方法書手続</strong></p><table><tr><th>縦覧期間</th>
        <td>平成25年3月26日～4月25日</td></tr></table></div></div>""".encode()
        actual = aichi.extract_detail(aichi.AICHI_EIA, url, body)["procedures"]
        self.assertEqual(actual[0]["events"], [{"event": "縦覧期間", "dates": ["2013-03-26", "2013-04-25"]}])
        with self.assertRaises(ValueError):
            aichi.extract_detail(aichi.AICHI_EIA, url, body.replace("縦覧期間".encode(), b"other"))

    def test_rejects_unrecognized_index_and_unofficial_project_or_document_urls(self):
        malformed = index_fixture().replace("<h1>事業一覧</h1>".encode(), "<h1>別の一覧</h1>".encode())
        with self.assertRaises(ValueError):
            aichi.index_rows(malformed)
        with self.assertRaises(ValueError):
            aichi.index_rows(index_page({
                "計画段階環境配慮書": row("案件", href="https://example.org/out.html"),
                "環境影響評価方法書": row("方法書"), "環境影響評価準備書": row("準備書"),
                "環境影響評価を実施した事業": row("終了"),
                "環境影響評価の手続中に廃止した事業": row("廃止"),
            }))
        with self.assertRaises(ValueError):
            aichi.extract_detail(aichi.AICHI_EIA, "https://example.org/project.html", detail_fixture())
        third_party_pdf = detail_fixture().replace(
            b"/uploaded/attachment/562051.pdf", b"https://example.org/document.pdf")
        detail = aichi.extract_detail(
            aichi.AICHI_EIA, "https://www.pref.aichi.jp/site/assessment/sample-project.html", third_party_pdf)
        self.assertNotIn("documents", detail)

        generic = """<html><div id="main"><h1>別ページ</h1>
          <h2>環境影響評価方法書手続</h2><p>手続について</p>
        </div></html>""".encode()
        with self.assertRaisesRegex(ValueError, "事業固有"):
            aichi.extract_detail(
                aichi.AICHI_EIA, "https://www.pref.aichi.jp/site/assessment/assess-kitahama.html", generic)

    def test_rejects_unknown_source_and_duplicate_business_ids(self):
        with self.assertRaises(ValueError):
            aichi.collect("unknown", lambda _: b"")
        duplicate = index_page({
            "計画段階環境配慮書": row("同じ", href="/site/assessment/same.html"),
            "環境影響評価方法書": row("同じ", href="/site/assessment/same.html"),
            "環境影響評価準備書": row("準備書"), "環境影響評価を実施した事業": row("終了"),
            "環境影響評価の手続中に廃止した事業": row("廃止"),
        })
        with self.assertRaisesRegex(ValueError, "重複"):
            aichi.index_rows(duplicate)


if __name__ == "__main__":
    unittest.main()
