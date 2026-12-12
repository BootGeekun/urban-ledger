import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify_census_consistency as census


class CensusConsistencyTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.boundary = "census-boundary-totals"
        self.small = "census-small-areas"
        self.tenure = "census-rental-tenure"
        self.boundary_manifest = {
            "table": "1-1", "boundaryAsOf": census.AS_OF, "referenceDates": ["2020-10-01", census.AS_OF],
            "rowFields": ["sourceLevel", "population2020", "population2025", "households2020", "households2025"],
            "areas": {"15000": "unused"},
        }
        self.small_manifest = {"tableNumber": "1-2", "asOf": census.AS_OF, "year": 2025, "areas": {"15202": "unused"}}
        self.ward = {"townCode": "-", "level": 1, "population": 316, "households": 200}
        self.write_manifest(self.boundary, self.boundary_manifest)
        self.write_manifest(self.small, self.small_manifest)
        self.write_manifest(self.tenure, {
            **self.small_manifest, "tableNumber": "7-1", "edition": "不詳補完値", "rowFields": census.TENURE_FIELDS,
        })
        self.write_area(self.boundary, "15000", {
            "15000": ["a", 600, 800, 450, 500],
            "15100": ["1", 200, 400, 120, 150],
            "15202": ["2", 250, 316, 110, 200],
        })
        self.write_area(self.small, "15202", [self.ward, {**self.ward, "level": 2, "townCode": "2110", "households": 4}])
        self.write_area(self.tenure, "15202", [
            self.tenure_row("-", 1, 120, 30),
            self.tenure_row("2110", 2, 103, 31, "合算地域あり", includes="2100"),
            self.tenure_row("2100", 2, "X", "X", "秘匿地域", target="2110"),
        ])

    def write_json(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def write_manifest(self, dataset, manifest):
        self.write_json(self.root / dataset / "current.json", {"dataset": dataset, "schemaVersion": 1, **manifest})

    def write_area(self, dataset, code, rows):
        self.write_json(self.root / dataset / "areas" / f"{code}.json", {
            "areaCode": code, "asOf": census.AS_OF, "rows": rows,
        })

    @staticmethod
    def tenure_row(code, level, housed, renters, flag="", target="", includes=""):
        return [code, level, "-", "-", housed, renters, flag, target, includes]

    def test_compares_only_same_region_current_totals_and_leaves_merged_counts_separate(self):
        self.assertEqual(census.verify(self.root), (1, 1))

    def test_detects_population_and_household_differences(self):
        for field in ("population", "households"):
            with self.subTest(field=field):
                self.write_area(self.small, "15202", [{**self.ward, field: self.ward[field] + 1}])
                with self.assertRaisesRegex(ValueError, f"15202: {field} differs"):
                    census.verify(self.root)

    def test_rejects_wrong_boundary_and_missing_comparable_area(self):
        self.write_manifest(self.boundary, {**self.boundary_manifest, "boundaryAsOf": "2020-10-01"})
        with self.assertRaisesRegex(ValueError, "reference date and boundaries"):
            census.verify(self.root)
        self.write_manifest(self.boundary, self.boundary_manifest)
        self.write_manifest(self.small, {**self.small_manifest, "areas": {}})
        with self.assertRaisesRegex(ValueError, "Table 1-2 missing.*15202"):
            census.verify(self.root)

    def test_ratio_eligibility_excludes_merge_affected_parents_and_unavailable_inputs(self):
        rows = [
            self.tenure_row("0010", 3, 80, 10),
            self.tenure_row("001001", 4, 30, 10, "合算地域あり", includes="002001"),
            self.tenure_row("0020", 3, 50, 20),
            self.tenure_row("002001", 4, "X", "X", "秘匿地域", target="001001"),
            self.tenure_row("0030", 2, "X", "X"),
            self.tenure_row("0040", 2, 5, "-"),
            self.tenure_row("0050", 2, 0, 0),
            self.tenure_row("0060", 2, 5, 0),
        ]
        self.assertEqual(census.verify_tenure_area({"areaCode": "15202", "rows": rows}), 1)

    def test_rejects_broken_merge_links_and_impossible_numeric_ratio(self):
        invalid = [
            (self.tenure_row("2100", 2, "X", "X", "秘匿地域", target="2110"), "not reciprocal"),
            (self.tenure_row("2110", 2, 10, 11), "private renter households exceed"),
        ]
        for row, message in invalid:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                census.verify_tenure_area({"areaCode": "15202", "rows": [row]})
