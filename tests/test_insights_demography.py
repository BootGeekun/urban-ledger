import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from insights.demography import AGES, REGISTRY, analyze
from insights.model import Analysis


CITY = {
    "areaCode": "27127", "areaName": "大阪市北区", "prefectureName": "大阪府",
    "geographyType": "designated_city_ward", "parent": "27100", "firstYear": 2024, "lastYear": 2026,
}
AGE_IDS = {"age_0_to_14", "age_15_to_64", "age_65_plus"}
MOVEMENT = {
    "year": 2025, "births": 3, "deaths": 19, "inMoves": 17, "outMoves": 10,
    "otherEntries": 1, "otherRemovals": 2, "naturalChange": -16, "socialChange": 6, "totalChange": -10,
}


def row(year, population):
    return {
        "year": year, "referenceDate": f"{year}-01-01", "areaName": CITY["areaName"],
        "prefectureName": CITY["prefectureName"], "geographyType": CITY["geographyType"],
        "authorityCode": "271276", "population": population,
    }


class LedgerFixture:
    def __init__(self):
        self.reg_before = dict(row(2025, 100), households=40, sourceKind="official")
        self.reg_after = dict(row(2026, 90), households=45, sourceKind="official", movement=dict(MOVEMENT))
        self.age_before = dict(row(2025, 100), age0To14=20, age15To64=60, age65Plus=20,
                               missingAgeBandCount=0, unallocatedPopulation=0)
        self.age_after = dict(row(2026, 90), age0To14=15, age15To64=55, age65Plus=20,
                              missingAgeBandCount=0, unallocatedPopulation=0)
        self.datasets = {
            REGISTRY: {"areaCode": CITY["areaCode"], "annual": [self.reg_before, self.reg_after]},
            AGES: {"areaCode": CITY["areaCode"], "annual": [self.age_after, self.age_before]},
        }
        self.manifests = {
            dataset: {
                "years": [2025, 2026],
                "yearlyVerification": [
                    {"year": year, "referenceDate": f"{year}-01-01", "source": f"https://example.com/{dataset}/{year}"}
                    for year in (2025, 2026)
                ],
                "source": f"https://example.com/{dataset}",
            } for dataset in self.datasets
        }

    def manifest(self, dataset):
        return self.manifests[dataset]

    def area(self, dataset, code):
        if code == CITY["areaCode"]:
            return self.datasets[dataset]

    def sources(self, dataset, *years):
        return [f"https://example.com/{dataset}/{year}" for year in years] or [self.manifest(dataset)["source"]]


class DemographyTests(unittest.TestCase):
    def setUp(self):
        self.ledger = LedgerFixture()

    def analyze(self):
        result = Analysis(CITY, self.ledger)
        analyze(result)
        return result

    def test_comparable_stocks_flows_and_age_shares(self):
        result = self.analyze()
        self.assertEqual(set(result.facts), {"population", "households", "household_size", "movement"} | AGE_IDS)
        self.assertEqual(result.facts["population"]["values"], {"before": 100, "after": 90, "delta": -10, "changePercent": -10.0})
        self.assertEqual(result.facts["population"]["period"], "2025-01-01/2026-01-01")
        self.assertEqual(result.facts["population"]["sources"], self.ledger.sources(REGISTRY, 2025, 2026))
        self.assertEqual(result.facts["movement"]["period"], "2025")
        self.assertEqual(result.facts["movement"]["sources"], self.ledger.sources(REGISTRY, 2026))
        self.assertEqual(result.facts["movement"]["values"]["socialChange"], 6)
        self.assertIn("記載・消除", result.facts["movement"]["text"])
        self.assertEqual(result.facts["household_size"]["values"]["delta"], -0.5)
        self.assertEqual(result.facts["age_65_plus"]["values"]["afterCount"], 20)
        self.assertEqual(result.facts["age_65_plus"]["values"]["after"], 22.2)
        self.assertEqual(set(result.signals), {
            "population_down_households_up", "household_size_down", "natural_social_opposite", "age_65_plus_share_up",
        })
        self.assertEqual(result.limitations, [])

    def test_inconsistent_stock_and_flow_block_change_claims(self):
        self.ledger.reg_after["population"] = 91
        result = self.analyze()
        self.assertFalse(result.facts)
        self.assertFalse(result.signals)
        self.assertTrue(any("年初人口の差" in line and "一致せず" in line for line in result.limitations))

    def test_movement_with_invalid_components_blocks_change_claims(self):
        self.ledger.reg_after["movement"]["otherRemovals"] = 0
        result = self.analyze()
        self.assertFalse(result.facts)
        self.assertTrue(any("人口動態の内訳" in line for line in result.limitations))

    def test_scope_change_and_year_gap_do_not_create_registry_trend(self):
        self.ledger.reg_before["areaName"] = "旧北区"
        result = self.analyze()
        self.assertFalse(result.facts)
        self.assertTrue(any("集計範囲" in line for line in result.limitations))

        self.ledger.datasets[REGISTRY]["annual"] = [self.ledger.reg_after]
        result = self.analyze()
        self.assertEqual(set(result.facts), AGE_IDS)
        self.assertNotIn("population_down_households_up", result.signals)

    def test_sources_must_identify_each_year(self):
        for dataset in (REGISTRY, AGES):
            self.ledger.manifests[dataset]["yearlyVerification"].pop()
        result = self.analyze()
        self.assertFalse(result.facts)
        self.assertTrue(all("年別出典" in line for line in result.limitations))

    def test_release_latest_year_with_missing_local_row_does_not_reuse_old_pair(self):
        self.ledger.manifests[REGISTRY]["years"].append(2027)
        self.ledger.manifests[REGISTRY]["yearlyVerification"].append({
            "year": 2027, "referenceDate": "2027-01-01", "source": "https://example.com/resident-registry/2027",
        })
        result = self.analyze()
        self.assertEqual(set(result.facts), AGE_IDS)
        self.assertTrue(any("年別出典がそろいません" in line for line in result.limitations))

    def test_unallocated_age_population_is_not_a_complete_distribution(self):
        self.ledger.age_before.update(age0To14=19, unallocatedPopulation=1)
        result = self.analyze()
        self.assertFalse(set(result.facts) & AGE_IDS)
        self.assertIn("population", result.facts)
        self.assertTrue(any("構成比の比較を保留" in line for line in result.limitations))
        self.assertEqual(result.facts["age_65_plus_count"]["values"], {
            "before": 20, "after": 20, "delta": 0, "beforeUnallocated": 1, "afterUnallocated": 0,
        })
        self.assertEqual(result.facts["age_0_to_14_count"]["values"]["delta"], -4)

    def test_absent_age_band_prevents_comparing_raw_counts(self):
        self.ledger.age_before.update(age0To14=19, unallocatedPopulation=1, missingAgeBandCount=1)
        result = self.analyze()
        self.assertFalse(any(key.startswith("age_") for key in result.facts))

    def test_age_share_rounds_the_original_difference_and_ignores_microchange(self):
        self.ledger.reg_before.update(population=10000)
        self.ledger.reg_after.update(population=10000, movement=None)
        self.ledger.age_before.update(population=10000, age0To14=2000, age15To64=5746, age65Plus=2254)
        self.ledger.age_after.update(population=10000, age0To14=2000, age15To64=5745, age65Plus=2255)
        result = self.analyze()
        age = result.facts["age_65_plus"]
        self.assertEqual((age["values"]["before"], age["values"]["after"], age["values"]["delta"]), (22.5, 22.6, 0.0))
        self.assertIn("表示桁に丸めると0.0ポイント", age["text"])
        self.assertNotIn("age_65_plus_share_up", result.signals)

    def test_household_size_rounds_the_original_difference_and_ignores_microchange(self):
        self.ledger.reg_before.update(population=10049, households=10000)
        self.ledger.reg_after.update(population=10051, households=10000, movement=None)
        result = self.analyze()
        size = result.facts["household_size"]
        self.assertEqual((size["values"]["before"], size["values"]["after"], size["values"]["delta"]), (1.0, 1.01, 0.0))
        self.assertIn("表示桁に丸めると0.00人", size["text"])
        self.assertNotIn("household_size_up", result.signals)

    def test_net_migration_and_elderly_headcount_can_run_against_the_other_indicator(self):
        self.ledger.reg_after["movement"].update(inMoves=7, otherEntries=11)
        self.ledger.age_after.update(age65Plus=19, age15To64=56)
        result = self.analyze()
        move = result.facts["movement"]
        self.assertEqual(move["values"]["netMigration"], -3)
        self.assertEqual(move["values"]["otherChange"], 9)
        self.assertIn("転入と転出の差-3人", move["text"])
        self.assertIn("その他の記載・消除の差+9人", move["text"])
        self.assertIn("net_migration_social_opposite", result.signals)
        self.assertIn("age_65_plus_count_share_opposite", result.signals)

    def test_zero_is_a_count_with_no_growth_rate_and_no_household_ratio(self):
        self.ledger.reg_before.update(population=0, households=0)
        self.ledger.reg_after.pop("movement")
        result = self.analyze()
        self.assertEqual(result.facts["population"]["values"]["before"], 0)
        self.assertIsNone(result.facts["population"]["values"]["changePercent"])
        self.assertIsNone(result.facts["households"]["values"]["changePercent"])
        self.assertNotIn("household_size", result.facts)
        self.assertNotIn("movement", result.facts)

    def test_missing_and_boolean_counts_are_not_zero_or_one(self):
        self.ledger.reg_before["population"] = None
        self.ledger.reg_before["households"] = False
        result = self.analyze()
        self.assertEqual(set(result.facts), AGE_IDS)
        self.assertNotIn("population_down_households_up", result.signals)


if __name__ == "__main__":
    unittest.main()
