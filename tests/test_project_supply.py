import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from insights.project_supply import supply_comparisons, supply_intensity


class SampleLedger:
    def __init__(self, years=(2022, 2023, 2024, 2025)):
        self.years = list(years)
        self.catalog_rows = []
        self.area_docs = {}
        self.registry_docs = {}
        self.registry = {"years": list(range(2020, 2027)), "areas": {}, "yearlyVerification": [
            {"year": year, "source": f"https://example.org/households/{year}"} for year in range(2020, 2027)
        ]}
        self.housing = {"years": self.years, "yearlyVerification": [
            {"year": year, "source": f"https://example.org/housing/{year}"} for year in self.years
        ]}

    def catalog(self):
        return self.catalog_rows

    def manifest(self, dataset):
        return {"resident-registry": self.registry, "housing-starts": self.housing}[dataset]

    def area(self, dataset, code):
        if dataset == "resident-registry":
            return self.registry_docs.get(code)
        if dataset != "housing-starts":
            raise AssertionError(dataset)
        return self.area_docs.get(code)

    def register(self, code, name, kind, *, first=2020, last=2026):
        self.catalog_rows.append({"areaCode": code, "areaName": name, "geographyType": kind,
                                  "firstYear": first, "lastYear": last})
        self.registry["areas"][code] = True

    def publish(self, code, name, rental, *, condo=None):
        kind = next(row["geographyType"] for row in self.catalog_rows if row["areaCode"] == code)
        condo = condo or [0] * len(self.years)
        rows = [{"year": year, "sourceAreaName": name, "geographyType": kind,
                 "rentalApartmentUnits": value, "condoForSaleUnits": condo_value,
                 "buildingTypeCounts": {"apartmentUnits": 9000}}
                for year, value, condo_value in zip(self.years, rental, condo, strict=True)]
        self.area_docs[code] = {"areaCode": code, "annual": rows}
        return rows

    def publish_households(self, code, values):
        area = next(row for row in self.catalog_rows if row["areaCode"] == code)
        rows = [{"year": year, "areaName": area["areaName"], "geographyType": area["geographyType"],
                 "authorityCode": code + "1", "sourceKind": "official", "referenceDate": f"{year}-01-01",
                 "households": value} for year, value in zip(self.years, values, strict=True)]
        self.registry_docs[code] = {"areaCode": code, "annual": rows}
        return rows


class ProjectSupplyTests(unittest.TestCase):
    def city(self):
        ledger = SampleLedger()
        ledger.register("14100", "みどり市", "designated_city")
        ledger.register("14101", "みどり市若葉区", "designated_city_ward")
        ledger.register("14102", "みどり市青葉区", "designated_city_ward")
        ledger.register("14103", "みどり市南区", "designated_city_ward")
        ledger.publish("14100", "みどり市", [300, 270, 200, 220], condo=[40, 30, 30, 100])
        ledger.publish("14101", "若葉区", [90, 70, 20, 60], condo=[10, 20, 5, 25])
        ledger.publish("14102", "みどり市青葉区", [110, 100, 110, 100], condo=[15, 5, 10, 25])
        ledger.publish("14103", "南区", [100, 100, 70, 60], condo=[15, 5, 15, 50])
        return ledger

    def test_ward_compares_with_sum_of_all_other_wards_and_reads_peak_and_trough(self):
        levels, growth = supply_comparisons(self.city(), "14101")
        self.assertEqual(levels["periods"], ["2022", "2023", "2024", "2025"])
        self.assertEqual(levels["unit"], "戸")
        self.assertEqual(levels["series"], [
            {"label": "みどり市若葉区", "values": [90, 70, 20, 60]},
            {"label": "みどり市のその他2区の合計", "values": [210, 200, 180, 160]},
        ])
        self.assertIn("最多は2022年の90戸、最少は2024年の20戸", levels["summary"])
        self.assertEqual(growth["unit"], "%")
        self.assertIsNone(growth["series"][0]["values"][0])
        self.assertEqual(growth["series"][0]["values"][-1], 200.0)
        self.assertAlmostEqual(growth["series"][1]["values"][-1], -100 / 9)
        self.assertIn("前年比+200.0%", growth["summary"])
        self.assertIn("前年比-11.1%", growth["summary"])
        self.assertEqual(growth["sources"], [f"https://example.org/housing/{year}" for year in range(2022, 2026)])

    def test_condo_uses_only_apartment_unit_counts_and_references_prior_year_when_needed(self):
        levels, growth = supply_comparisons(self.city(), "14101", tenure="condo", years=1)
        self.assertEqual(levels["periods"], ["2025"])
        self.assertEqual([series["values"] for series in levels["series"]], [[25], [75]])
        self.assertEqual([series["values"] for series in growth["series"]], [[400.0], [200.0]])
        self.assertEqual(growth["sources"], ["https://example.org/housing/2024", "https://example.org/housing/2025"])

    def test_unavailable_cells_are_neither_zero_nor_inferred_from_the_city_total(self):
        ledger = self.city()
        ward = ledger.area_docs["14101"]["annual"]
        sibling = ledger.area_docs["14103"]["annual"]
        ward[0]["rentalApartmentUnits"] = None
        ward[0]["sourceMarkers"] = {"rentalApartmentUnits": "X"}
        sibling[2]["rentalApartmentUnits"] = None
        sibling[2]["sourceMarkers"] = {"rentalApartmentUnits": "-"}
        del sibling[1]
        levels, growth = supply_comparisons(ledger, "14101")
        self.assertEqual([row["values"] for row in levels["series"]], [[None, 70, 20, 60], [210, None, None, 160]])
        self.assertEqual(growth["series"][1]["values"], [None, None, None, None])
        self.assertIn("その他2区の合計は2025年の前年比を確認できません", growth["summary"])

    def test_standalone_distinguishes_zero_a_small_base_and_unpublished_year(self):
        ledger = SampleLedger(years=(2020, 2021, 2022, 2024, 2025))
        ledger.register("14201", "あおば市", "municipality")
        ledger.publish("14201", "あおば市", [100, 0, 5, 2, 8])
        levels, growth = supply_comparisons(ledger, "14201")
        self.assertEqual(levels["series"], [{"label": "あおば市", "values": [100, 0, 5, None, 2, 8]}])
        self.assertEqual(growth["series"][0]["values"], [None, -100.0, None, None, None, 300.0])
        self.assertIn("前年10戸未満", growth["summary"])
        self.assertIn("数戸の差", growth["caution"])

    def test_missing_sibling_keeps_the_comparison_scope_visible(self):
        ledger = self.city()
        del ledger.area_docs["14103"]
        levels, growth = supply_comparisons(ledger, "14101")
        for table in levels, growth:
            self.assertEqual(table["series"][1], {
                "label": "みどり市のその他2区の合計", "values": [None, None, None, None],
            })
        self.assertIn("対象期間に比較できる戸数を確認できませんでした", levels["summary"])

    def test_treats_an_unverified_name_as_missing_but_accepts_a_known_kana_variant(self):
        ledger = SampleLedger()
        ledger.register("14201", "あおケ丘市", "municipality")
        rows = ledger.publish("14201", "あおヶ丘市", [5, 10, 15, 20])
        rows[2]["sourceAreaName"] = "別の市"
        levels, growth = supply_comparisons(ledger, "14201")
        self.assertEqual(levels["series"][0]["values"], [5, 10, None, 20])
        self.assertEqual(growth["series"][0]["values"], [None, 100.0, None, None])

    def test_a_new_ward_roster_does_not_bridge_reorganization(self):
        ledger = self.city()
        ledger.catalog_rows[-1]["lastYear"] = 2024
        del ledger.area_docs["14103"]["annual"][2:]
        ledger.register("14104", "みどり市中央区", "designated_city_ward", first=2024)
        del ledger.publish("14104", "中央区", [None, None, 70, 60])[:2]
        levels, growth = supply_comparisons(ledger, "14101")
        self.assertEqual([row["values"] for row in levels["series"]], [[None, None, 20, 60], [None, None, 180, 160]])
        self.assertIsNone(growth["series"][0]["values"][2])
        self.assertIsNone(growth["series"][1]["values"][2])
        self.assertIn("2024年以降", levels["method"])

    def test_special_ward_scope_uses_all_twenty_two_other_wards(self):
        ledger = SampleLedger()
        ledger.register("13100", "東京都特別区部", "special_ward_area")
        ledger.publish("13100", "特別区部", [23, 46, 69, 92])
        for number in range(1, 24):
            code, name = f"131{number:02d}", f"例{number}区"
            ledger.register(code, name, "special_ward")
            ledger.publish(code, name, [1, 2, 3, 4])
        levels, _ = supply_comparisons(ledger, "13101")
        self.assertEqual(levels["series"][1], {"label": "東京都のその他22特別区の合計", "values": [22, 44, 66, 88]})

    def test_corrupt_rows_and_inconsistent_city_totals_are_errors(self):
        for corruption in ("duplicate year", "negative count", "marker with number", "city mismatch"):
            with self.subTest(corruption=corruption):
                ledger = self.city()
                rows = ledger.area_docs["14102"]["annual"]
                if corruption == "duplicate year":
                    rows.append(rows[-1].copy())
                elif corruption == "negative count":
                    rows[-1]["rentalApartmentUnits"] = -1
                elif corruption == "marker with number":
                    rows[-1]["sourceMarkers"] = {"rentalApartmentUnits": "X"}
                else:
                    rows[-1]["rentalApartmentUnits"] += 1
                with self.assertRaises(ValueError):
                    supply_comparisons(ledger, "14101")

    def test_intensity_divides_other_ward_totals_by_the_sum_of_their_own_households(self):
        ledger = self.city()
        ledger.publish_households("14101", [1000, 1100, 1200, 1300])
        ledger.publish_households("14102", [2000, 2100, 2200, 2300])
        ledger.publish_households("14103", [3000, 3100, 3200, 3300])
        tables = supply_comparisons(ledger, "14101")
        intensity, = supply_intensity(ledger, "14101", tables)
        self.assertEqual(intensity["id"], "starts_intensity")
        self.assertEqual(intensity["periods"], tables[0]["periods"])
        self.assertEqual(intensity["unit"], "戸／千世帯")
        self.assertEqual(intensity["series"], [
            {"label": "みどり市若葉区", "values": [90.0, 63.64, 16.67, 46.15]},
            {"label": "みどり市のその他2区の合計", "values": [42.0, 38.46, 33.33, 28.57]},
        ])
        self.assertIn("160戸／5,600世帯", intensity["summary"])
        for year in self.city().years:
            self.assertIn(f"https://example.org/housing/{year}", intensity["sources"])
            self.assertIn(f"https://example.org/households/{year}", intensity["sources"])

    def test_intensity_leaves_unmatched_household_periods_blank_or_returns_no_comparison(self):
        ledger = self.city()
        ledger.publish_households("14101", [1000, 1100, 1200, 1300])
        sibling = ledger.publish_households("14102", [2000, 2100, 2200, 2300])
        tables = supply_comparisons(ledger, "14101")
        self.assertEqual(supply_intensity(ledger, "14101", tables), [])
        ledger.publish_households("14103", [3000, 3100, 3200, 3300])
        sibling[0]["referenceDate"] = "2022-10-01"
        sibling[1]["geographyType"] = "municipality"
        sibling[2]["authorityCode"] = "141033"
        intensity, = supply_intensity(ledger, "14101", tables)
        self.assertEqual(intensity["series"][1]["values"], [None, None, None, 28.57])

    def test_intensity_rejects_a_different_starts_scope(self):
        ledger = self.city()
        tables = supply_comparisons(ledger, "14101")
        with self.assertRaises(ValueError):
            supply_intensity(ledger, "14102", tables)
        tables[0]["series"][1]["values"][-1] = 161
        with self.assertRaises(ValueError):
            supply_intensity(ledger, "14101", tables)


if __name__ == "__main__":
    unittest.main()
