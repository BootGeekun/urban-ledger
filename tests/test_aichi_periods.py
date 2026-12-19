"""Independent regression examples. No re-fetching or editing the retained observations."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import discovery_aichi as aichi


class AichiPeriods(unittest.TestCase):
    def test_each_abbreviated_date_uses_the_nearest_preceding_year(self):
        for text in (
            "縦覧期間 令和7年3月5日から4月4日 縦覧期間 令和8年1月6日から2月6日",
            "縦覧期間 ２０２５年３月５日～４月４日　縦覧期間 ２０２６年１月６日～２月６日",
        ):
            with self.subTest(text=text):
                self.assertEqual(aichi._events(text), [
                    {"event": "縦覧期間", "dates": ["2025-03-05", "2025-04-04"]},
                    {"event": "縦覧期間", "dates": ["2026-01-06", "2026-02-06"]},
                ])
                self.assertEqual(aichi._dates(text), ["2025-03-05", "2025-04-04", "2026-01-06", "2026-02-06"])

    def test_no_backward_inheritance_or_guessing_an_explicit_end(self):
        text = "1月5日 令和5年12月26日から令和6年1月26日 公表期間 令和6年2月1日～2月29日"
        self.assertEqual(aichi._dates(text), ["2023-12-26", "2024-01-26", "2024-02-01", "2024-02-29"])
        self.assertEqual(aichi._events("公表期間 令和8年1月6日から令和7年2月6日"),
                         [{"event": "公表期間", "dates": ["2026-01-06", "2025-02-06"]}])

    def test_legacy_periods_preserve_both_endpoints_in_the_original_order(self):
        body = """<div id="main"><h1>事業</h1><div id="main_body">
          環境影響評価方法書手続 縦覧期間 令和8年1月6日～令和7年2月6日
          公表期間 2025年3月5日から3月5日</div></div>"""
        result = aichi.extract_detail(aichi.AICHI_EIA, aichi.INDEX_URL, body.encode())
        self.assertEqual(result["procedures"][0]["events"], [
            {"event": "縦覧期間", "dates": ["2026-01-06", "2025-02-06"]},
            {"event": "公表期間", "dates": ["2025-03-05", "2025-03-05"]},
        ])

    def test_nested_stage_start_ends_the_earlier_stage_including_documents(self):
        # Representative CMS layout, not a copy of the publisher's HTML.
        body = """<div id="main"><h1>事業</h1>
          <h2>計画段階環境配慮書手続</h2>
          <div><p>縦覧期間 令和7年3月5日～4月4日 <a href="/uploaded/attachment/1.pdf">配慮書</a></p>
          <div><h2>環境影響評価方法書手続</h2>
          <p>縦覧期間 令和8年1月6日～2月6日 <a href="/uploaded/attachment/2.pdf">方法書</a></p>
          </div></div><p>住民意見提出期限 令和8年2月20日</p>
          <div><h2>関連情報</h2><p>公表期間 令和8年3月1日～3月8日</p></div></div>"""
        result = aichi.extract_detail(aichi.AICHI_EIA, aichi.INDEX_URL, body.encode())
        first, second = result["procedures"]
        self.assertEqual(first["events"], [{"event": "縦覧期間", "dates": ["2025-03-05", "2025-04-04"]}])
        self.assertEqual(second["events"], [
            {"event": "縦覧期間", "dates": ["2026-01-06", "2026-02-06"]},
            {"event": "住民意見提出期限", "dates": ["2026-02-20"]},
        ])
        self.assertEqual([d["title"] for d in first["documents"]], ["配慮書"])
        self.assertEqual([d["title"] for d in second["documents"]], ["方法書"])
        self.assertEqual(len(result["documents"]), 2)
