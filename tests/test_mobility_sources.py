from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from observatory.editions import validate
from observatory.mobility import designated, jurisdiction


def release(code):
    return json.loads((ROOT / "data/published" / code / "current.json").read_bytes())


class MobilityChecks(unittest.TestCase):
    def test_numeric_city_matches_and_exclusions(self):
        self.assertEqual(designated("27144"), "27140")
        self.assertEqual(designated("27127"), "27100")
        self.assertEqual(designated("13121"), "13100")
        self.assertEqual(designated("14153"), "14150")
        self.assertIsNone(designated("27201"))
        self.assertIsNone(jurisdiction("神奈川県（横浜市、川崎市、相模"))
        self.assertIsNone(jurisdiction("北海道（札幌市を除く）"))
        self.assertEqual(jurisdiction("東京都（特別区）"), "13100")
        self.assertEqual(jurisdiction("神戸市"), "28100")

    def test_police_totals_are_rebuilt_by_independent_coverage_and_prior_years_survive(self):
        code = "police-injury-crashes"
        data = release(code)
        validate(code, data)
        totals = next(r for r in data["rows"] if r["area"] == "00000")
        if totals["period"] == "2025":
            self.assertEqual((totals["injuryCrashes"], totals["priorOccurrence"]), (287023, 8776))
        ward = next(r for r in data["rows"] if r["area"] == "27144")
        ward["lat"] = 34.5
        with self.assertRaises(ValueError):
            validate(code, data)
        del ward["lat"]
        ward["injuryCrashes"] += 1
        with self.assertRaises(ValueError):
            validate(code, data)

    def test_road_units_and_geo_coverage(self):
        code = "road-traffic-survey"
        data = release(code)
        validate(code, data)
        self.assertEqual(len(data["rows"]), 69)
        skipped = deepcopy(data)
        skipped["rows"].pop()
        with self.assertRaises(ValueError):
            validate(code, skipped)
        data["rows"][0]["peakKmh"] = None
        with self.assertRaises(ValueError):
            validate(code, data)
