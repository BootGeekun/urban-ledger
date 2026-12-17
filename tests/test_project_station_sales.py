from hashlib import sha256
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from insights.project_station_sales import DATASET, REINS_INDEX, TABLE_23_REPORT_PAGES, station_comparisons
from publish_regional_reins import COLUMNS


class SampleLedger:
    def __init__(self):
        self.data = {}
        self.meta = {"from": "2018", "through": "2025", "frequency": "fiscalYear",
                     "sourceUrl": "https://example.org/annual-reports/"}

    def manifest(self, dataset):
        if dataset != DATASET:
            raise AssertionError(dataset)
        return self.meta

    def area(self, dataset, code):
        if dataset != DATASET:
            raise AssertionError(dataset)
        return self.data.get(code)

    def publish(self, line, station, rows):
        code = "line-" + sha256(line.encode()).hexdigest()[:16]
        periods = [row[3] for row in rows]
        self.data[code] = {"code": code, "name": line, "frequency": "fiscalYear", "columns": COLUMNS[2:],
                           "from": min(periods), "through": max(periods), "stations": sorted({row[0] for row in rows}),
                           "rows": rows}
        return {"line": code, "station": station}


def sale(station, year, *, count=10, price=2200.0, unit=40.0, age=20.0, floor=60.0):
    return [station, "condo", "contract", str(year), count, price, unit, age, floor]


class ProjectStationSalesTests(unittest.TestCase):
    def test_reports_exact_station_rows_and_comparable_fiscal_years(self):
        ledger = SampleLedger()
        main_rows = [sale("若葉", year, count=count, unit=price) for year, count, price in (
            (2022, 48, 50), (2023, 51, 60), (2024, 54, 75), (2025, 72, 78),
        )]
        main_rows[-1][5] = 4812.50
        main_rows[-1][7] = 10.75
        main_rows[-1][8] = 67.25
        main_rows += [sale("若葉中央", 2025, count=800, unit=800),
                      ["若葉", "land", "contract", "2025", 50, 100, 20, None, 103]]
        main = ledger.publish("例鉄本線", "若葉", main_rows)
        peer = ledger.publish("みどり環状線", "若葉", [sale("若葉", 2024, unit=60), sale("若葉", 2025, unit=80)])

        price, age, total, floor = station_comparisons(ledger, [main, peer], years=4)
        self.assertEqual([row["id"] for row in (price, age, total, floor)],
                         ["station_price", "station_age", "station_total", "station_floor"])
        self.assertEqual(price["periodKind"], "fiscal_year")
        self.assertEqual(price["periods"], ["2022", "2023", "2024", "2025"])
        self.assertEqual(price["series"], [
            {"label": "若葉（例鉄本線）", "values": [50, 60, 75, 78], "counts": [48, 51, 54, 72]},
            {"label": "若葉（みどり環状線）", "values": [None, None, 60, 80], "counts": [None, None, 10, 10]},
        ])
        self.assertIn("前年比+4.0%", price["summary"])
        self.assertIn("上昇率は2024年度の+25.0%から縮小", price["summary"])
        self.assertIn("2022年度の50.00万円/㎡（48件）と比べて+56.0%", price["summary"])
        self.assertIn("2.00万円/㎡上回りました", price["summary"])
        self.assertEqual(age["series"][0]["values"][-1], 10.75)
        self.assertEqual(total["series"][0]["values"][-1], 4812.50)
        self.assertIn("原表の価格欄", total["method"])
        self.assertEqual(floor["unit"], "㎡")
        self.assertEqual(floor["series"][0]["values"][-1], 67.25)
        self.assertEqual(floor["series"][0]["counts"][-1], 72)
        self.assertEqual(price["sources"], ["https://example.org/annual-reports/"])

    def test_does_not_fill_prices_with_missing_low_sample_or_ambiguous_rows(self):
        ledger = SampleLedger()
        main = ledger.publish("例鉄本線", "若葉", [
            sale("若葉", 2021, count=15),
            sale("若葉", 2022, count=9, unit=95),
            sale("若葉（2023年度・原表1/2）", 2023, count=20, unit=200),
            sale("若葉（2023年度・原表2/2）", 2023, count=30, unit=300),
            ["若葉", "condo", "contract", "2024", 1, None, None, None, None],
            sale("若葉", 2025, count=24, unit=48),
        ])
        price, age, total, floor = station_comparisons(ledger, [main], years=5)
        self.assertEqual(price["series"][0]["values"], [40, None, None, None, 48])
        self.assertEqual(price["series"][0]["counts"], [15, 9, None, 1, 24])
        self.assertEqual(total["series"][0]["values"], [2200, None, None, None, 2200])
        self.assertEqual(age["series"][0]["values"], [20, 20, None, None, 20])
        self.assertEqual(floor["series"][0]["values"], [60, 60, None, None, 60])
        self.assertNotIn("前年比", price["summary"])
        self.assertNotIn("と比べて", price["summary"])

    def test_does_not_infer_total_price_or_use_a_nearby_name(self):
        ledger = SampleLedger()
        main = ledger.publish("例鉄本線", "若葉", [sale("若葉", 2025, price=None, age=None, floor=None),
                                               sale("若葉中央", 2025)])
        price, = station_comparisons(ledger, [main, {**main, "station": "若葉東"}])
        self.assertEqual(price["id"], "station_price")
        self.assertIn("指定された比較駅", price["caution"])
        self.assertEqual(station_comparisons(ledger, [{**main, "station": "若葉駅"}]), [])

    def test_does_not_connect_old_line_key_or_substitute_a_secondary_station(self):
        ledger = SampleLedger()
        main = ledger.publish("例鉄本線", "若葉", [sale("若葉", 2023, count=25, unit=75)])
        latest = ledger.publish("例鉄新本線", "若葉", [sale("若葉", 2024, unit=200), sale("若葉", 2025, unit=220)])
        price, *_ = station_comparisons(ledger, [main], years=3)
        self.assertEqual(price["series"][0]["values"], [75, None, None])
        self.assertIn("掲載できる直近は2023年度", price["summary"])
        self.assertEqual(station_comparisons(ledger, [main, latest], years=2), [])

    def test_keeps_counts_when_latest_price_is_withheld(self):
        ledger = SampleLedger()
        main = ledger.publish("例鉄本線", "若葉", [sale("若葉", 2025, count=4, price=3200, unit=40)])
        price, age, floor = station_comparisons(ledger, [main], years=1)
        self.assertEqual(price["series"][0]["values"], [None])
        self.assertEqual(price["series"][0]["counts"], [4])
        self.assertIn("2025年度の成約が4件", price["summary"])
        self.assertEqual(age["series"][0]["values"], [20])
        self.assertIn("成約が少ない年度", age["caution"])
        self.assertEqual(floor["series"][0]["values"], [60])
        self.assertEqual(floor["series"][0]["counts"], [4])
        self.assertIn("平均専有面積が変わりやすく", floor["caution"])

    def test_links_the_verified_table_year_for_the_official_release(self):
        ledger = SampleLedger()
        ledger.meta["sourceUrl"] = REINS_INDEX
        main = ledger.publish("例鉄本線", "若葉", [sale("若葉", 2025)])
        for table in station_comparisons(ledger, [main], years=1):
            self.assertEqual(table["sources"], [TABLE_23_REPORT_PAGES[2025], REINS_INDEX])

    def test_bad_year_duplicate_and_suppression_conflict_raise(self):
        for problem in ("year", "duplicate", "suppression"):
            with self.subTest(problem=problem):
                ledger = SampleLedger()
                rows = [sale("若葉", 2024), sale("若葉", 2025)]
                main = ledger.publish("例鉄本線", "若葉", rows)
                if problem == "year":
                    rows[1][3] = "2025.5"
                elif problem == "duplicate":
                    rows.append(rows[1].copy())
                else:
                    rows[1][4] = 1
                with self.assertRaises(ValueError):
                    station_comparisons(ledger, [main])


if __name__ == "__main__":
    unittest.main()
