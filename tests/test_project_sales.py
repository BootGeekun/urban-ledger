from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from insights.project_sales import sales_comparisons, summarize_sales


CODE = "01101"
DISTRICT = "試験町"
PEER = "試験町東"
AREA = "試験市試験区"


def record(year, quarter, district=DISTRICT, **fields):
    return {
        "MunicipalityCode": CODE,
        "PriceCategory": "成約価格情報",
        "Type": "中古マンション等",
        "Period": f"{year}年第{quarter}四半期",
        "DistrictName": district,
        "Area": "50",
        "TradePrice": "30000000",
        **fields,
    }


def samples(year, quarters=(1, 2, 3, 4), *, district_count=5):
    local = [record(year, quarter) for quarter in quarters for _ in range(district_count)]
    peers = [record(year, quarter, PEER, MunicipalityCode=CODE[1:], Area="1,000", TradePrice="900000000")
             for quarter in quarters for _ in range(5)]
    return local + peers


class ProjectSalesTest(unittest.TestCase):
    def test_groups_by_exact_district_and_reports_all_valid_sizes(self):
        rows = samples(2025)
        rows += [
            record(2025, 1, Area="20", TradePrice="40000000"),
            record(2025, 1, TradePrice="14181857", Area="0"),
            record(2025, 1, TradePrice="30,000,000"),
            record(2025, 1, Area="2,000㎡以上"),
            record(2025, 1, Area="10,00"),
            record(2025, 1, Area=True),
            record(2025, 1, district=""),
            record(2025, 1, district="　"),
            record(2025, 1, district=None),
            record(2025, 1, Type="宅地(土地と建物)"),
        ]
        result = summarize_sales(rows, CODE, "2025", DISTRICT)
        self.assertEqual(result["year"], 2025)
        self.assertEqual(result["annual"]["district"], {"count": 21, "median": 60.0, "quarters": [1, 2, 3, 4]})
        self.assertEqual(result["annual"]["peers"], {"count": 20, "median": 90.0, "quarters": [1, 2, 3, 4]})
        self.assertEqual(result["half"]["district"], {"count": 11, "median": 60.0, "quarters": [1, 2]})
        self.assertNotIn("14181857", json.dumps(result))

    def test_calculates_median_of_unit_prices_not_ratio_of_totals(self):
        rows = [record(2025, quarter, Area=area, TradePrice=price)
                for quarter in (1, 2) for area, price in ((10, 20_000_000), (50, 50_000_000),
                                                          (200, 10_000_000), (80, 30_000_000),
                                                          (80, 40_000_000), (10, 100_000_000))]
        result = summarize_sales(rows, CODE, 2025, DISTRICT)
        self.assertEqual(result["half"]["district"]["median"], 75.0)
        self.assertIsNone(result["annual"]["district"]["median"])

    def test_requires_minimum_and_usable_observations_each_quarter_for_each_group(self):
        rows = samples(2025, district_count=2)
        rows = [dict(row, Area="") if row["DistrictName"] == PEER and row["Period"].endswith("4四半期") else row
                for row in rows]
        rows += [record(2025, 4, PEER, Type="宅地(土地)")] * 20
        result = summarize_sales(rows, CODE, 2025, DISTRICT)
        self.assertEqual(result["annual"]["district"], {"count": 8, "median": None, "quarters": [1, 2, 3, 4]})
        self.assertEqual(result["annual"]["peers"], {"count": 15, "median": None, "quarters": [1, 2, 3]})
        self.assertEqual(result["half"]["peers"], {"count": 10, "median": 90.0, "quarters": [1, 2]})
        self.assertEqual(sales_comparisons([result], CODE, AREA, DISTRICT), [])

    def test_rejects_mismatched_scope_category_and_malformed_rows(self):
        for fields in (
            {"MunicipalityCode": "01102"}, {"MunicipalityCode": 1101},
            {"PriceCategory": "不動産取引価格情報"}, {"Period": "2024年第1四半期"},
            {"Period": "2025年第5四半期"}, {"Period": "2025年第1四半期\n"},
            {"Type": "不動産価格指数"}, {"Type": []}, {"DistrictName": []},
            {"Type": "宅地(土地と建物)", "Period": "2024年第1四半期"},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                summarize_sales(samples(2025) + [record(2025, 1, **fields)], CODE, 2025, DISTRICT)
        for rows, code, year, district in (([None], CODE, 2025, DISTRICT), ({}, CODE, 2025, DISTRICT),
                                            ([], "1101", 2025, DISTRICT), ([], CODE, 2020, DISTRICT),
                                            ([], CODE, 2025, " ")):
            with self.subTest(rows=rows, code=code, year=year, district=district), self.assertRaises(ValueError):
                summarize_sales(rows, code, year, district)

    def test_compares_calendar_years_and_first_halves_separately(self):
        years = [summarize_sales(samples(year), CODE, year, DISTRICT) for year in (2022, 2023, 2025)]
        initial = samples(2026, quarters=(1, 2))
        later = [record(2026, quarter, TradePrice="250000") for quarter in (3, 4)] * 20
        source = years + [summarize_sales(initial + later, CODE, 2026, DISTRICT)]
        annual, half = sales_comparisons(source[::-1], CODE, AREA, DISTRICT)
        self.assertEqual((annual["id"], half["id"]), ("sales_annual", "sales_half"))
        self.assertEqual(annual["periodKind"], "year")
        self.assertEqual(annual["periods"], ["2022", "2023", "2024", "2025"])
        self.assertEqual(annual["series"][0]["values"], [60.0, 60.0, None, 60.0])
        self.assertEqual(annual["series"][0]["counts"], [20, 20, None, 20])
        self.assertEqual(half["periodKind"], "date")
        self.assertEqual(half["periods"], ["2025-06-30", "2026-06-30"])
        self.assertEqual(half["series"][0]["values"], [60.0, 60.0])
        self.assertEqual(half["series"][0]["counts"], [10, 10])
        self.assertEqual(half["series"][1]["label"], f"{AREA}内のその他の地区")
        self.assertEqual(half["dataset"], "mlit-xit001")
        self.assertIn("1〜6月", half["method"])

    def test_end_year_moves_both_windows_and_preserves_precision(self):
        source = [summarize_sales(samples(year), CODE, year, DISTRICT) for year in range(2024, 2029)]
        source[-1] = summarize_sales([
            dict(row, Area="33") if row["DistrictName"] == DISTRICT else row for row in samples(2028)
        ], CODE, 2028, DISTRICT)
        annual, half = sales_comparisons(source, CODE, AREA, DISTRICT, end_year=2028)
        self.assertEqual(annual["periods"], ["2024", "2025", "2026", "2027"])
        self.assertEqual(annual["series"][0]["values"], [60.0, 60.0, 60.0, 60.0])
        self.assertEqual(half["periods"], ["2027-06-30", "2028-06-30"])
        self.assertEqual(half["series"][0]["values"], [60.0, 90.909091])
        self.assertEqual(sales_comparisons(source, CODE, AREA, DISTRICT), [annual, half])
        past_annual, past_half = sales_comparisons(source, CODE, AREA, DISTRICT, end_year=2026)
        self.assertEqual(past_annual["periods"], ["2022", "2023", "2024", "2025"])
        self.assertEqual(past_half["periods"], ["2025-06-30", "2026-06-30"])

    def test_half_year_does_not_substitute_a_missing_quarter_or_year(self):
        previous = summarize_sales(samples(2026), CODE, 2026, DISTRICT)
        current = summarize_sales(samples(2027, quarters=(1, 3, 4)), CODE, 2027, DISTRICT)
        later = summarize_sales(samples(2028), CODE, 2028, DISTRICT)
        for years in ([previous, current, later], [previous, later]):
            with self.subTest(years=[year["year"] for year in years]):
                _, half = sales_comparisons(years, CODE, AREA, DISTRICT, end_year=2027)
                self.assertEqual(half["periods"], ["2026-06-30", "2027-06-30"])
                self.assertEqual(half["series"][0]["values"], [60.0, None])
                self.assertEqual(half["series"][1]["values"], [90.0, None])
                self.assertIn("2027年の上半期は、両区分の比較に必要な事例を確認できなかった。", half["summary"])

    def test_rejects_out_of_range_or_invalid_end_year(self):
        for end_year in (2025, 10000, True, "2026年度"):
            with self.subTest(end_year=end_year), self.assertRaises(ValueError):
                sales_comparisons([], CODE, AREA, DISTRICT, end_year=end_year)
        self.assertEqual(sales_comparisons([], CODE, AREA, DISTRICT, end_year=9999), [])

    def test_rejects_summary_corruption_and_duplicates(self):
        source = summarize_sales(samples(2025), CODE, 2025, DISTRICT)
        for path, value in (
            (("annual", "district", "median"), float("nan")),
            (("annual", "district", "quarters"), [1, 2, 3, 3]),
            (("annual", "district", "count"), 9),
            (("half", "peers", "count"), 19),
        ):
            altered = deepcopy(source)
            altered[path[0]][path[1]][path[2]] = value
            with self.subTest(path=path, value=value), self.assertRaises(ValueError):
                sales_comparisons([altered], CODE, AREA, DISTRICT)
        with self.assertRaises(ValueError):
            sales_comparisons([source, source], CODE, AREA, DISTRICT)
        with self.assertRaises(ValueError):
            sales_comparisons([source], CODE, AREA, PEER)


if __name__ == "__main__":
    unittest.main()
