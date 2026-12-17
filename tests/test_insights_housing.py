import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from insights.housing import analyze
from insights.model import Analysis


class SampleLedger:
    def __init__(self):
        self.data = {}
        self.manifests = {
            "land-rollups": {"through": "2026"},
            "housing-starts": {"years": [2024, 2025]},
            "retail-rent": {"through": "2026-10", "source": "https://example.org/retail"},
            "housing-rent": {"years": [2018, 2023], "rentBandCountsUnit": "戸",
                             "rentBands": [{"code": "00", "label": "総数"}, {"code": "01", "label": "0円"}]},
            "housing-stock": {"years": [2018, 2023]},
        }
        for dataset, manifest in self.manifests.items():
            years = manifest.get("years", range(2021, 2027) if dataset == "land-rollups" else ())
            manifest["yearlyVerification"] = [
                {"year": year, "source": f"https://example.org/{dataset}/{year}",
                 "comparison": {"method": "official_rate_and_archive_match"},
                 "surveyDate": f"{year}-10-01", "referenceDate": f"{year}-10-01"}
                for year in years
            ]

    def manifest(self, dataset):
        return self.manifests[dataset]

    def area(self, dataset, code):
        return self.data.get((dataset, code))


class HousingAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.ledger = SampleLedger()
        self.city = {"areaCode": "27127", "areaName": "大阪市北区", "parent": "27100"}

    def observations(self, dataset, annual):
        self.ledger.data[dataset, self.city["areaCode"]] = {"annual": annual}

    def monthly_rent(self, code="27100", name="大阪市"):
        months = [f"2025-{month:02d}" for month in range(10, 13)]
        months += [f"2026-{month:02d}" for month in range(1, 11)]
        row = {"areaName": name, "months": months, "values": list(range(100, 113)), "changes": []}
        self.ledger.data["retail-rent", code] = row
        return row

    def results(self):
        result = Analysis(self.city, self.ledger)
        analyze(result)
        return result

    def test_land_median_and_matched_sites_use_distinct_populations(self):
        annual = [
            {"year": year, "useCode": "000", "medianYenPerM2": 80_000 + (year - 2021) * 5_000,
             "pointCount": 5, "matchedPointCount": 3, "medianChangePct": 1.25,
             "unverifiedPreviousPointCount": 1}
            for year in range(2021, 2027)
        ]
        annual += [{"year": 2026, "useCode": "005", "medianYenPerM2": 1_000_000, "pointCount": 30}]
        self.observations("land-rollups", annual)
        result = self.results()
        self.assertEqual(result.facts["land_level"]["values"], {"medianYenPerM2": 105_000, "pointCount": 5})
        self.assertAlmostEqual(result.facts["land_price"]["values"]["percent"], 5)
        self.assertEqual(result.facts["land_sites"]["values"], {
            "percent": 1.25, "matchedPointCount": 3, "unverifiedPreviousPointCount": 1,
        })
        self.assertIn("land_sites_small_sample", result.signals)
        self.assertEqual(result.facts["land_price_5y"]["period"], "2021-01-01/2026-01-01")
        self.assertEqual(result.facts["land_price_5y"]["values"]["before"], 80_000)
        self.assertEqual(result.facts["land_price"]["sources"], [
            "https://example.org/land-rollups/2025", "https://example.org/land-rollups/2026",
        ])
        del annual[1]
        self.assertNotIn("land_price_5y", self.results().facts)
        annual[:] = [row for row in annual if row["year"] != 2026 or row["useCode"] != "000"]
        self.assertNotIn("land_level", self.results().facts)

    def test_land_comparison_requires_previous_archive_and_method(self):
        self.observations("land-rollups", [
            {"year": 2025, "useCode": "000", "medianYenPerM2": 100, "pointCount": 6},
            {"year": 2026, "useCode": "000", "medianYenPerM2": 120, "pointCount": 6,
             "matchedPointCount": 6, "medianChangePct": 19},
        ])
        annual = self.ledger.manifests["land-rollups"]["yearlyVerification"]
        del annual[-1]["comparison"]
        self.assertIn("land_price", self.results().facts)
        self.assertNotIn("land_sites", self.results().facts)
        del annual[-2]
        self.assertIn("land_level", self.results().facts)
        self.assertNotIn("land_price", self.results().facts)

    def test_housing_starts_use_apartment_fields_and_zero_denominator(self):
        before = {"year": 2024, "sourceAreaName": "北区", "geographyType": "designated_city_ward",
                  "rentalApartmentUnits": 0, "condoForSaleUnits": 10}
        after = {**before, "year": 2025, "rentalApartmentUnits": 11, "condoForSaleUnits": 0,
                 "buildingTypeCounts": {"apartmentUnits": 42}}
        self.observations("housing-starts", [before, after])
        result = self.results()
        self.assertEqual(result.facts["rental_starts"]["values"], {
            "before": 0, "after": 11, "delta": 11, "percent": None,
        })
        self.assertEqual(result.facts["condo_starts"]["values"]["percent"], -100)
        self.assertIn("rental_starts_up", result.signals)
        before["sourceAreaName"] = "別の区"
        self.assertNotIn("rental_starts", self.results().facts)
        self.assertEqual(self.results().facts["rental_starts_level"]["values"], {"count": 11})
        after["rentalApartmentUnits"] = None
        self.assertNotIn("rental_starts_level", self.results().facts)

    def test_monthly_rent_is_local_when_present_and_otherwise_names_the_parent(self):
        self.monthly_rent()
        result = self.results()
        self.assertEqual(result.facts["rent_change"]["period"], "2025-10/2026-10")
        self.assertEqual(result.facts["rent_change"]["areaCode"], "27100")
        self.assertEqual(result.facts["rent_change"]["areaName"], "大阪市")
        self.assertIn("大阪市北区の参考", result.facts["rent_change"]["text"])
        self.assertIn("rent_ancestor_scope", result.signals)
        self.monthly_rent("27127", self.city["areaName"])
        result = self.results()
        self.assertEqual(result.facts["rent_change"]["areaCode"], "27127")
        self.assertAlmostEqual(result.facts["rent_change"]["values"]["percent"], 12)
        self.assertNotIn("rent_ancestor_scope", result.signals)

        self.city = {"areaCode": "13113", "areaName": "渋谷区", "parent": "13100"}
        self.monthly_rent("13100", "特別区部")
        self.assertEqual(self.results().facts["rent_change"]["areaName"], "東京都特別区部")

    def test_retail_rent_survey_change_blocks_only_comparison_across_it(self):
        row = self.monthly_rent()
        change = {"month": "2025-10", "source": "https://example.org/changed-survey"}
        row["changes"] = [change]
        self.assertIn("rent_change", self.results().facts)
        change["month"] = "2026-01"
        result = self.results()
        self.assertIn("rent_survey_change", result.signals)
        self.assertNotIn("rent_change", result.facts)
        self.assertIn(change["source"], result.facts["rent_level"]["sources"])
        self.assertTrue(any("2026年1月" in note and "調査地区変更" in note for note in result.limitations))

    def test_retail_rent_missing_month_is_not_interpolated(self):
        row = self.monthly_rent()
        del row["months"][4]
        del row["values"][4]
        result = self.results()
        self.assertIn("rent_level", result.facts)
        self.assertNotIn("rent_change", result.facts)
        self.assertTrue(any("欠測" in note for note in result.limitations))

        row = self.monthly_rent()
        row["values"][4] = 0
        self.assertNotIn("rent_change", self.results().facts)

    def test_retail_rent_coverage_ended_and_current_month_missing(self):
        row = self.monthly_rent(name="大阪市【2026年10月調査終了】")
        result = self.results()
        self.assertIn("rent_ended", result.signals)
        self.assertNotIn("rent_change", result.facts)
        row["areaName"] = "大阪市"
        self.ledger.manifests["retail-rent"]["through"] = "2026-11"
        row["unavailableMonths"] = ["2026-11"]
        result = self.results()
        self.assertIn("rent_latest_missing", result.signals)
        self.assertEqual(result.facts["rent_level"]["period"], "2026-10")
        self.assertNotIn("rent_change", result.facts)

    def test_housing_rent_is_selective_about_size_and_publication_marker(self):
        latest = {"year": 2023, "values": {"0": {"0": 77_586, "2": 79_427}, "4": {"2": 79_575}}}
        self.observations("housing-rent", [latest])
        fact = self.results().facts["housing_rent"]
        self.assertEqual(fact["period"], "2023-10-01")
        self.assertEqual(fact["values"], {"value": 79_427})
        self.assertEqual(fact["unit"], "円/月・1住戸")
        self.assertIn("延べ面積30〜49㎡", fact["text"])
        self.assertIn("平均支払家賃の推計", fact["text"])
        for marker in ("-", None):
            latest["values"]["0"]["2"] = marker
            self.assertNotIn("housing_rent", self.results().facts)
        latest["values"]["0"]["2"] = 0
        self.assertIn("表章単位未満", self.results().facts["housing_rent"]["text"])

    def test_housing_rent_in_another_size_band_remains_separate(self):
        prior = {"year": 2018, "values": {"0": {"2": 17_000, "3": 18_000}}}
        latest = {"year": 2023, "values": {"0": {"2": "-", "3": 12_641}, "4": {"3": 30_000}},
                  "rentBandCounts": {"0": {"2": ["-", "-"], "3": [20, "-"]}, "4": {"3": [1000, 200]}}}
        self.observations("housing-rent", [prior, latest])
        result = self.results()
        self.assertNotIn("housing_rent", result.facts)
        fact = result.facts["housing_rent_50_69"]
        self.assertEqual(fact["period"], "2023-10-01")
        self.assertEqual(fact["values"], {"value": 12_641, "estimatedDwellings": 20})
        self.assertEqual(fact["sources"], ["https://example.org/housing-rent/2023"])
        self.assertIn("延べ面積50〜69㎡", fact["text"])
        self.assertIn("延べ面積30〜49㎡の平均支払家賃は、原表に数値の掲載がありません。", fact["text"])
        self.assertIn("50〜69㎡は面積条件の異なる集計です。", fact["text"])
        self.assertIn("公表推計で20戸です（家賃0円と不詳を含む総数）", fact["text"])
        self.assertIn("housing_rent_small_base", result.signals)
        self.assertTrue(any("50〜69㎡は面積条件の異なる集計です。" in note for note in result.limitations))

        latest["values"]["0"]["2"] = 0
        self.assertIn("housing_rent", self.results().facts)
        self.assertNotIn("housing_rent_50_69", self.results().facts)
        latest["values"]["0"]["2"] = None
        del latest["values"]["0"]["3"]
        self.assertNotIn("housing_rent", self.results().facts)
        self.assertNotIn("housing_rent_50_69", self.results().facts)

    def test_housing_rent_uses_the_published_total_count_and_keeps_average_coverage_distinct(self):
        totals = [100, 10]
        self.observations("housing-rent", [
            {"year": 2023, "values": {"0": {"2": 79_427}},
             "rentBandCounts": {"0": {"2": totals, "3": [500, 100]}}},
        ])
        result = self.results()
        fact = result.facts["housing_rent"]
        self.assertEqual(fact["values"]["estimatedDwellings"], 100)
        self.assertIn("家賃0円の住戸と共益費・管理費を除きます", fact["text"])
        self.assertIn("公表推計で100戸です（家賃0円と不詳を含む総数）", fact["text"])
        self.assertIn("housing_rent_small_base", result.signals)
        totals[0] = 101
        self.assertNotIn("housing_rent_small_base", self.results().signals)
        totals[0] = "-"
        self.assertNotIn("estimatedDwellings", self.results().facts["housing_rent"]["values"])
        self.assertNotIn("housing_rent_small_base", self.results().signals)

    def test_vacancy_is_share_of_all_housing_and_treats_blank_rental_counts_as_unknown(self):
        earlier = {"year": 2018, "areaName": "大阪市　北区", "geographyType": "designated_city_ward",
                   "totalDwellings": 100, "vacantDwellings": 20}
        latest = {"year": 2023, "areaName": "大阪市北区", "geographyType": "designated_city_ward",
                  "totalDwellings": 125, "vacantDwellings": 20, "rentalVacantDwellings": None,
                  "unoccupiedDwellings": 40}
        self.observations("housing-stock", [earlier, latest])
        result = self.results()
        self.assertEqual(result.facts["vacancy"]["values"], {
            "totalDwellings": 125, "vacantDwellings": 20, "percent": 16, "rentalVacantDwellings": None,
        })
        self.assertEqual(result.facts["vacancy_change"]["values"]["deltaPercentagePoints"], -4)
        self.assertIn("vacancy_down", result.signals)
        latest["vacantDwellings"] = 0
        self.assertEqual(self.results().facts["vacancy"]["values"]["percent"], 0)
        self.assertIn("表章単位未満", self.results().facts["vacancy"]["text"])
        latest["vacantDwellings"] = None
        self.assertNotIn("vacancy", self.results().facts)
        latest["vacantDwellings"] = 20
        latest["totalDwellings"] = 0
        self.assertNotIn("vacancy", self.results().facts)
        self.assertNotIn("vacancy_change", self.results().facts)

    def test_vacancy_comparison_rounds_the_change_in_the_original_count_ratios(self):
        for first_counts, second_counts, first_rate, second_rate, delta in (
            ((35_270, 7_280), (35_950, 7_420), 20.6, 20.6, 0.0),
            ((80_730, 8_580), (83_710, 8_910), 10.6, 10.6, 0.0),
            ((20_000, 200), (20_000, 210), 1.0, 1.1, 0.1),
            ((20_000, 204), (20_000, 210), 1.0, 1.1, 0.0),
            ((20_000, 210), (20_000, 204), 1.1, 1.0, 0.0),
            ((20_000, 210), (20_000, 200), 1.1, 1.0, -0.1),
        ):
            with self.subTest(first_counts=first_counts, second_counts=second_counts):
                self.observations("housing-stock", [
                    {"year": year, "areaName": "大阪市北区", "geographyType": "designated_city_ward",
                     "totalDwellings": counts[0], "vacantDwellings": counts[1]}
                    for year, counts in ((2018, first_counts), (2023, second_counts))
                ])
                result = self.results()
                self.assertEqual(result.facts["vacancy"]["values"]["percent"], second_rate)
                fact = result.facts["vacancy_change"]
                self.assertEqual(fact["values"], {"before": first_rate, "after": second_rate,
                                                  "deltaPercentagePoints": delta})
                self.assertIn(f"2018年{first_rate:.1f}%、2023年{second_rate:.1f}%", fact["text"])
                change = f"{delta:+.1f}" if delta else "0.0"
                self.assertIn(f"公表戸数比から求めた差は{change}ポイント", fact["text"])
                self.assertEqual("それぞれ小数第1位に丸めて表示" in fact["text"],
                                 round(second_rate - first_rate, 1) != delta)
                signals = [signal for signal in result.signals if signal.startswith("vacancy_")]
                direction = "up" if delta > 0 else "down" if delta < 0 else "flat"
                self.assertEqual(signals, [f"vacancy_{direction}"])

    def test_vacancy_comparison_skips_published_survey_area_exclusions(self):
        earlier = {"year": 2018, "areaName": "大阪市北区", "geographyType": "designated_city_ward",
                   "totalDwellings": 100, "vacantDwellings": 20}
        self.observations("housing-stock", [earlier, {**earlier, "year": 2023, "vacantDwellings": 5}])
        year = self.ledger.manifests["housing-stock"]["yearlyVerification"][-1]
        year["coverageExclusions"] = {"affectedAreaCodes": ["27127"], "source": "https://example.org/exclusions"}
        result = self.results()
        self.assertIn("抽出対象地区", result.facts["vacancy"]["text"])
        self.assertIn("https://example.org/exclusions", result.facts["vacancy"]["sources"])
        self.assertNotIn("vacancy_change", result.facts)


if __name__ == "__main__":
    unittest.main()
