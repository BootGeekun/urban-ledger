import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from insights.context import COLUMNS, analyze
from insights.model import Analysis


class SampleLedger:
    def __init__(self):
        self.areas = {}
        self.manifests = {}

    def area(self, dataset, code):
        return self.areas.get((dataset, code))

    def manifest(self, dataset):
        return self.manifests[dataset]

    def sources(self, dataset):
        return [f"https://example.org/{dataset}"]


def market_row(period, count, total, unit, *, stage="contract"):
    return ["", "condo", stage, period, count, total, unit, None, None]


class ContextAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.ledger = SampleLedger()

    def results(self, code, name, prefecture):
        result = Analysis(
            {"areaCode": code, "areaName": name, "prefectureName": prefecture, "parent": None},
            self.ledger,
        )
        analyze(result)
        return result

    def market(self, dataset, code, name, through, rows):
        self.ledger.areas[dataset, code] = {
            "name": name, "columns": COLUMNS, "frequency": "month", "through": through, "rows": rows,
        }
        self.ledger.manifests[dataset] = {"through": through}

    def test_nishiyodogawa_per_square_metre_and_total_price_move_in_opposite_directions(self):
        self.market("reins-kinki", "27113", "大阪市西淀川区", "2026-11", [
            market_row("2025-11", 18, 2598.0, 39.61),
            market_row("2026-11", 17, 2100.0, 39.97),
        ])
        result = self.results("27113", "大阪市西淀川区", "大阪府")
        contract = result.facts["condo_contract"]
        self.assertEqual(contract["values"]["percent"], 0.91)
        self.assertIn("18件から17件", contract["text"])
        self.assertIn("2,598万円から2,100万円", contract["text"])
        self.assertIn("逆方向", contract["text"])
        self.assertIn("condo_unit_price_total_price_opposite", result.signals)
        self.assertNotIn("condo_unit_price_up_count_down_two_months", result.signals)

    def test_osaka_kita_monthly_divergence_reports_the_second_comparison(self):
        self.market("reins-kinki", "27127", "大阪市北区", "2026-11", [
            market_row("2025-10", 71, 6760.0, 112.01),
            market_row("2025-11", 50, 7581.0, 124.21),
            market_row("2026-10", 48, 7452.0, 131.0),
            market_row("2026-11", 41, 9999.0, 158.8),
        ])
        result = self.results("27127", "大阪市北区", "大阪府")
        self.assertIn("condo_unit_price_up_count_down_two_months", result.signals)
        self.assertIn("2026年10月も前年同月比で平均㎡単価が+17.0%、成約報告件数が-32.4%",
                      result.facts["condo_contract"]["text"])

    def test_yokohama_rolling_market_shows_two_windows_and_monthly_average(self):
        self.market("reins-east", "14100", "神奈川県横浜市", "2026-11", [
            market_row("2025-11", 538.3, 4038.0, 62.32),
            market_row("2026-11", 446.7, 3881.67, 60.13),
            market_row("2025-11", 5722.0, None, None, stage="inventory"),
            market_row("2026-11", 6017.0, None, None, stage="inventory"),
        ])
        result = self.results("14100", "横浜市", "神奈川県")
        for fact in result.facts.values():
            self.assertEqual(fact["period"], "2025-11/2026-11")
            self.assertIn("2025年9〜11月と2026年9〜11月", fact["text"])
            self.assertIn("月平均", fact["text"])
        self.assertIn("538.3件から446.7件", result.facts["condo_contract"]["text"])

    def test_fukuoka_market_scope_and_sakai_below_editorial_threshold(self):
        self.market("reins-west", "40130", "福岡市", "2026-10", [
            market_row("2025-10", 259, 2962.0, 47.25),
            market_row("2026-10", 204, 2840.0, 46.54),
        ])
        west = self.results("40130", "福岡市", "福岡県")
        self.assertIn("専有面積350㎡未満", west.facts["condo_contract"]["text"])
        self.market("reins-kinki", "27144", "堺市西区", "2026-11", [
            market_row("2025-11", 7, 1533.0, 24.08),
            market_row("2026-11", 7, 2530.0, 35.66),
        ])
        sakai = self.results("27144", "堺市西区", "大阪府")
        self.assertNotIn("condo_contract", sakai.facts)
        self.assertIn("成約報告件数は順に7件、7件", sakai.limitations[0])

    def test_chiyoda_redevelopment_exposes_only_matched_area_and_changed_columns(self):
        dataset = "urban-redevelopment"
        self.ledger.manifests[dataset] = {
            "asOf": "2025-03-31", "source": "https://example.org/2025",
            "archiveSource": "https://example.org/2025.xls",
            "previousEdition": {"asOf": "2024-03-31", "source": "https://example.org/2024",
                                "archiveSource": "https://example.org/2024.xls"},
        }
        record = {"name": "神田小川町三丁目西部南地区", "areaCodes": ["13101"], "initialDecision": "R3.4.6",
                  "remarks": "R5.5.16事業決定", "previous": {"fields": {"remarks": "R5.5事業決定"}}}
        self.ledger.areas[dataset, "13101"] = {"rows": [
            record,
            {**record, "name": "富士見二丁目3番地区", "initialDecision": "R4.10.20",
             "remarks": "R6.8.8　事業決定", "previous": {"fields": {"remarks": ""}}},
            {**record, "name": "別区域との共同掲載", "areaCodes": ["13101", "13102"]},
        ]}
        project = self.results("13101", "千代田区", "東京都").facts["plan_revisions"]
        self.assertEqual(project["values"]["changedDistricts"], 2)
        self.assertIn("当初決定欄「R3.4.6」", project["text"])
        self.assertIn("「摘要」が「R5.5事業決定」から「R5.5.16事業決定」", project["text"])
        self.assertIn("「摘要」が空欄から「R6.8.8 事業決定」", project["text"])
        self.assertIn("https://example.org/2024.xls", project["sources"])
        self.assertNotIn("別区域との共同掲載", project["text"])

    def test_otori_station_is_a_two_fiscal_year_line_observation(self):
        dataset = "station-passengers"
        self.ledger.manifests[dataset] = {"through": 2024}
        station = {
            "stationName": "鳳", "line": "阪和線", "operator": "西日本旅客鉄道", "stationCode": "007773",
            "stationSource": "https://example.org/otori",
            "annual": [
                {"year": year, "passengersPerDay": count, "availabilityCode": 1, "duplicateCode": 1, "note": None}
                for year, count in [(2023, 36028), (2024, 37072)]
            ],
        }
        self.ledger.areas[dataset, "27144"] = {"stations": [station]}
        result = self.results("27144", "堺市西区", "大阪府")
        fact = result.facts["station_007773"]
        self.assertEqual(fact["unit"], "人/日")
        self.assertIn("堺市西区にある鳳駅（西日本旅客鉄道・阪和線）", fact["text"])
        self.assertIn("2023年度に36,028人、2024年度に37,072人", fact["text"])
        station["annual"].append(station["annual"][-1])
        self.assertNotIn("station_007773", self.results("27144", "堺市西区", "大阪府").facts)


if __name__ == "__main__":
    unittest.main()
