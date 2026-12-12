from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_resident_ages as ages


class ResidentAgePublicationTest(unittest.TestCase):
    def test_missing_cells_preserve_partial_published_subtotals_and_zero(self):
        row = ("123456", "県", "市", "計", 12, 0, "***", 4) + (None,) * 10 + (3,) + ("-",) * 7
        self.assertEqual(ages.age_counts(row, "sample"), {
            "population": 12, "age0To4": 0, "age5To9": None, "age10To14": 4,
            "age0To14": 4, "age15To64": None, "age65Plus": 3,
            "unallocatedPopulation": 5, "missingAgeBandCount": 18,
        })
        self.assertEqual(ages.age_counts((*row[:5], 0, *(None,) * 20), "sample")["age0To14"], 0)
        missing = ages.age_counts((*row[:5], *(None,) * 21), "sample")
        for field in ("age0To4", "age5To9", "age10To14", "age0To14", "unallocatedPopulation"):
            self.assertIsNone(missing[field])

    def test_official_count_comes_from_total_sex_row(self):
        rows = [(None, "合計", None, sex, population) + (0,) * 21
                for sex, population in (("女", 4), ("男", 5), ("計", 10))]
        self.assertEqual(ages.total_rows(rows, 2026)["00000"], rows[-1])
        with self.assertRaisesRegex(ValueError, "duplicate sex row"):
            ages.total_rows([*rows, rows[-1]], 2026)

    def test_older_senior_band_covers_same_group_as_later_split_bands(self):
        row = (None, "合計", None, "計", 20) + (1,) * 16
        older = ages.age_counts((*row, 4), "80+ band")
        later = ages.age_counts((*row, 1, 1, 1, 1, 0), "five senior bands")
        self.assertEqual(older, later)
        self.assertEqual(older["age65Plus"], 7)
        with self.assertRaisesRegex(ValueError, "age bands exceed the official total"):
            ages.age_counts((*row, 5), "invalid 80+ band")
