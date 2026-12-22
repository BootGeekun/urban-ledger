from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from development_drafts.context_lines import format_lines, format_trends
from development_drafts.demography import inspect_area
from development_drafts.near_demand import inspect_signal


AREA = {"areaCode": "13102", "area": "東京都中央区"}


def table(kind, periods, *series):
    station = kind == "station_passengers"
    return {
        **AREA, "kind": kind, "periods": periods, "unit": "人/日" if station else "人",
        "periodKind": "fiscal_year" if station else "year",
        "series": [{"label": label, "values": values} for label, values in series],
    }


def station(values, periods=None):
    return table("station_passengers", periods or ["2019", "2023", "2024"], ("築地駅（東京地下鉄・2号線日比谷線）", values))


class ContextLineTests(unittest.TestCase):
    def test_population_and_households_can_move_in_opposite_directions(self):
        registry = {**AREA, "period": "2024-01-01/2025-01-01",
                    "population": {"before": 2015, "after": 1999, "delta": -16},
                    "households": {"before": 1010, "after": 1011, "delta": 1},
                    "movement": {"year": 2024, "naturalChange": -20, "socialChange": 4, "netMigration": 10}}
        line = format_lines(registry, None, None)["registry"]
        for part in ("東京都中央区全体", "住民基本台帳", "2024年1月1日", "2025年1月1日",
                     "16人減", "1世帯増", "自然減20人", "社会増4人"):
            self.assertIn(part, line)
        registry.update(movement=None, households={"before": 0, "after": 0, "delta": 0})
        line = format_lines(registry, None, None)["registry"]
        self.assertIn("増減なし", line)
        self.assertNotIn("自然", line)
        registry["period"] = "2023-01-01/2025-01-01"
        self.assertEqual(format_lines(registry, None, None), {})

    def test_fiscal_year_and_baseline_can_point_in_different_directions(self):
        for values, previous, baseline in (
            ([71205, 58868, 59492], "増え", "下回"),
            ([8296, 10637, 12418], "増え", "上回"),
            ([300, 500, 400], "減", "上回"),
            ([400, 200, 400], "増え", "同じ"),
            ([400, 300, 300], "同じ", "下回"),
        ):
            with self.subTest(values=values):
                line = format_lines(None, station(values), None)["activity"]
                for part in ("築地駅", "2019年度", "2023年度", "2024年度", "1日平均", "延べ", "国土数値情報",
                             previous, baseline, *(f"{v:,}人" for v in values)):
                    self.assertIn(part, line)

    def test_long_station_identity_stays_intact(self):
        data = station([71205, 58868, 59492])
        label = "長" * 23 + "駅（試験鉄道事業者・試験鉄道事業者の路線）"
        data["series"][0]["label"] = label
        line = format_lines(None, data, None)["activity"]
        self.assertLessEqual(len(line), 130)
        for part in (label, "2019年度", "2023年度", "2024年度", "国土数値情報", "人"):
            self.assertIn(part, line)

    def test_missing_station_counts_are_never_backfilled(self):
        for values in ([1, 2, None], [1, 0, 2], [1, False, 2], [1, None, 2]):
            self.assertEqual(format_lines(None, station(values), None), {})
        self.assertEqual(format_lines(None, station([1, 2, 3], ["2019", "2022", "2024"]), None), {})
        line = format_lines(None, station([None, 2, 3]), None)["activity"]
        self.assertNotIn("2019", line)
        self.assertIn("増え", line)

    def test_rates_compare_consecutive_years_not_the_increase_in_passenger_numbers(self):
        data = station([71205, 53151, 58868, 59492], ["2019", "2022", "2023", "2024"])
        saved = deepcopy(data)
        result = format_trends(data)["activity"]
        self.assertEqual(data, saved)
        for part in ("2023年度は10.8%増", "2024年度は1.1%増", "前年度比", "2019年度比で16.4%減"):
            self.assertIn(part, result)
        for values in ([0, 200, 300], [True, 200, 300], [100, None, 300], [100, 200, 0]):
            self.assertEqual(format_trends(station(values, ["2020", "2021", "2022"])), {})
        self.assertEqual(format_trends(station([5, 10, 20])), {})  # missing intervening years
        tiny = format_trends(station([5000, 5001, 5001], ["2021", "2022", "2023"]))["activity"]
        self.assertIn("0.1%未満の増", tiny)
        self.assertIn("2023年度は増減なし", tiny)
        self.assertNotIn("0.0%増", tiny)

    def test_migration_keeps_the_sign_of_each_year_and_uses_the_named_series(self):
        data = table("domestic_migration", ["2023", "2024", "2025"], ("20代", [-348, -648, -747]),
                     ("全年齢", [1269, 609, 504]))
        result = format_trends(data)["activity"]
        self.assertIn("20代", result)
        for year, count in ((2023, 348), (2024, 648), (2025, 747)):
            self.assertIn(f"{year}年は{count}人の転出超過", result)
        data["series"][0]["values"] = [30, 0, -20]
        result = format_trends(data)["activity"]
        self.assertIn("30人の転入超過", result)
        self.assertIn("差し引き0人", result)
        data["series"][1]["values"][0] = None
        self.assertEqual(format_trends(data), {})

    def test_census_separates_current_day_night_gap_and_change_over_five_years(self):
        census = table("daytime", ["2015", "2020"], ("常住人口", [300, 360]), ("昼間人口", [500, 400]))
        trend = format_trends(census)["activity"]
        for part in ("昼間人口は100人減", "常住人口は60人増", "40人", "上回"):
            self.assertIn(part, trend)
        self.assertEqual(format_trends(station([2, 3, 4]), dict(census, areaCode="40133")), {})
        for values in ([None, 400], [-5, 400], [100, None]):
            census["series"][1]["values"] = values
            self.assertEqual(format_trends(census), {})
        census["series"][1]["values"] = [600, 360]
        self.assertIn("差は0人", format_trends(census)["activity"])
        census["periods"] = ["2010", "2020"]
        self.assertEqual(format_trends(census), {})

    def test_latest_migration_levels_are_not_annual_changes(self):
        data = table("domestic_migration", ["2024", "2025"],
                     ("全年齢（年齢不詳を含む）", [609, 504]), ("20代（20〜24歳と25〜29歳）", [-648, -747]))
        line = format_lines(None, data, None)["activity"]
        for part in ("2025年", "国内移動", "504人の転入超過", "747人の転出超過", "住民基本台帳人口移動報告"):
            self.assertIn(part, line)
        self.assertNotIn("105人", line)
        data["series"][0]["values"][-1] = 0
        self.assertIn("差し引き0人", format_lines(None, data, None)["activity"])
        data["series"][1]["values"][-1] = None
        self.assertEqual(format_lines(None, data, None), {})

    def test_daytime_uses_one_census_and_the_selected_area(self):
        census = table("daytime", ["2015", "2020"], ("昼間人口", [500, 400]), ("常住人口", [300, 600]))
        line = format_lines(None, None, census)["daytime"]
        for part in ("2020年", "国勢調査", "昼間人口", "400人", "常住人口", "600人", "下回", "通勤・通学", "買い物"):
            self.assertIn(part, line)
        self.assertEqual(format_lines(None, census, census), {"activity": line})
        self.assertEqual(set(format_lines(None, station([1, 2, 3]), dict(census, areaCode="40133"))), {"activity"})
        census["series"][0]["values"][-1] = None
        self.assertFalse(format_lines(None, None, census))

    def test_unexpected_units_or_non_increasing_years_are_not_relabelled(self):
        series = station([3, 4, 5])
        for update in ({"unit": "人"}, {"periodKind": "year"},
                       {"periods": ["2025", "2023", "2024"]}, {"periods": ["2023", "2024"]}):
            self.assertEqual(format_lines(None, series | update, None), {})
        self.assertEqual(format_lines(None, None, None), {})

    def test_three_short_source_lines_from_published_data(self):
        code = "40133"
        signal = {"kind": "station_passengers", "stationCode": "009044", "station": "渡辺通",
                  "operator": "福岡市", "line": "3号線(七隈線)"}
        inputs = (inspect_area(ROOT, code), inspect_signal(ROOT, code, signal), inspect_signal(ROOT, code, {"kind": "daytime"}))
        saved = deepcopy(inputs)
        lines = format_lines(*inputs)
        self.assertEqual(inputs, saved)
        self.assertEqual(set(lines), {"registry", "activity", "daytime"})
        self.assertIn("渡辺通駅", lines["activity"])
        for text in lines.values():
            self.assertTrue(text.endswith("。"))
            self.assertLessEqual(len(text), 130)


if __name__ == "__main__":
    unittest.main()
