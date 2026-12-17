from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from insights.project_passengers import CONTEXT, DATASET, passenger_comparisons


CITY = "13201"
YEARS = [2020, 2021, 2022, 2023, 2024]


def observation(year, count, note=None, reason=None, duplicate=1, availability=1):
    return {"year": year, "passengersPerDay": count, "note": note, "missingReason": reason,
            "duplicateCode": duplicate, "availabilityCode": availability}


def request(code, name="架空空港", operator="架空鉄道"):
    return {"stationCode": code, "station": name, "operator": operator}


class StationLedger:
    def __init__(self, root):
        self.root = root
        self.directory = {
            "years": YEARS.copy(), "through": 2024, "unit": "人/日", "archiveSha256": "a" * 64,
            "source": "https://example.com/source", "archiveSource": "https://example.com/archive",
            "credit": "資料提供元", "shards": {},
        }
        self.context = {**self.directory, "radiusM": 1000}
        self.local = {"areaCode": CITY, "profiles": {}}
        self.shards = {}

    def add(self, code, label, operator, line, *annual):
        profile = {"stationName": label, "operator": operator, "line": line, "groupCode": code,
                   "annual": list(annual)}
        self.shards.setdefault(code[:4], {})[code] = {**profile, "stationCode": code}
        self.local["profiles"][code] = profile
        self.save(code[:4])

    def save(self, prefix):
        path = f"shards/{prefix}.json"
        output = self.root / DATASET / path
        output.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps(self.shards[prefix], ensure_ascii=False).encode()
        output.write_bytes(body)
        self.directory["shards"][prefix] = {"path": path, "sha256": sha256(body).hexdigest()}

    def manifest(self, dataset):
        return {DATASET: self.directory, CONTEXT: self.context}[dataset]

    def area(self, dataset, code):
        if (dataset, code) != (CONTEXT, CITY):
            raise AssertionError((dataset, code))
        return self.local


class PassengerComparisonTests(unittest.TestCase):
    def setUp(self):
        self.ledger = StationLedger(Path(self.enterContext(TemporaryDirectory())))
        self.ledger.add("000101", "架空空港", "架空鉄道", "空港線",
                        *(observation(year, 1_000 + year) for year in YEARS))
        self.ledger.add("000102", "架空空港", "架空地下鉄", "新空港線",
                        *(observation(year, 2_000 + year) for year in YEARS))
        self.ledger.add("000201", "架空空港第2ビル", "架空鉄道", "空港線",
                        *(observation(year, 3_000 + year) for year in YEARS))

    def compare(self, *stations, **kwargs):
        return passenger_comparisons(self.ledger, CITY, list(stations), **kwargs)

    def test_keeps_operators_separate_and_requires_exact_station_code_name_and_operator(self):
        table, = self.compare(request("000101"), request("000102", operator="架空地下鉄"), years=3)
        self.assertEqual((table["id"], table["unit"], table["periodKind"], table["periods"]),
                         ("passengers", "人/日", "fiscal_year", ["2022", "2023", "2024"]))
        self.assertEqual(table["series"], [
            {"label": "架空空港駅（架空鉄道・空港線）", "values": [3022, 3023, 3024]},
            {"label": "架空空港駅（架空地下鉄・新空港線）", "values": [4022, 4023, 4024]},
        ])
        self.assertEqual(table["sources"], ["https://example.com/source", "https://example.com/archive"])
        self.assertIn("直線1,000m", table["method"])
        self.assertIn("3,024人/日", table["summary"])
        self.assertIn("沿線人口", table["caution"])
        self.assertEqual(self.compare(request("000201")), [])
        self.assertEqual(self.compare(request("000101", operator="架空地下鉄")), [])
        self.assertEqual(self.compare(request("000999")), [])

    def test_excludes_combined_estimated_duplicate_unpublished_and_unverified_zero(self):
        self.ledger.add("000101", "架空空港", "架空鉄道", "空港線",
                        observation(2020, None, reason="not_public", availability=3),
                        observation(2021, 1_500, "別事業者との合算値"), observation(2022, 1_600, "推計値"),
                        observation(2023, None, reason="other_line", duplicate=2), observation(2024, 0))
        self.assertEqual(self.compare(request("000101")), [])

        self.ledger.add("000101", "架空空港", "架空鉄道", "空港線",
                        observation(2020, None, reason="no_data", availability=2), observation(2021, 1_200),
                        observation(2022, 1_600, "推計値"), observation(2023, 1_800),
                        observation(2024, None, reason="not_public", availability=3))
        table, = self.compare(request("000101"))
        self.assertEqual(table["series"][0]["values"], [None, 1200, None, 1800, None])
        self.assertIn("2023年度に1,800人/日", table["summary"])

    def test_directory_cannot_add_a_station_outside_the_local_selection(self):
        del self.ledger.local["profiles"]["000201"]
        self.assertEqual(self.compare(request("000201", name="架空空港第2ビル")), [])
        self.ledger.local = None
        self.assertEqual(self.compare(request("000101")), [])

    def test_checksum_identity_and_release_mismatch_raise(self):
        profile = self.ledger.local["profiles"]["000101"]
        self.ledger.local["profiles"]["000101"] = {**profile, "line": "別路線"}
        with self.assertRaisesRegex(ValueError, "profiles disagree"):
            self.compare(request("000101"))
        self.ledger.local["profiles"]["000101"] = profile
        self.ledger.context["archiveSha256"] = "b" * 64
        with self.assertRaisesRegex(ValueError, "different S12 releases"):
            self.compare(request("000101"))
        self.ledger.context["archiveSha256"] = "a" * 64
        self.ledger.directory["shards"]["0001"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
            self.compare(request("000101"))

    def test_corrupt_observations_fail_instead_of_disappearing(self):
        for replacement in (observation(2023, 101), observation(2024, True),
                            observation(2024, 100, reason="other_line", duplicate=2),
                            observation(2024, None)):
            with self.subTest(replacement=replacement):
                self.ledger.add("000101", "架空空港", "架空鉄道", "空港線",
                                *(observation(year, 1_000) for year in YEARS[:-1]), replacement)
                with self.assertRaises(ValueError):
                    self.compare(request("000101"))

    def test_rejects_malformed_requests(self):
        for stations in ([], [{"station": "架空空港", "operator": "架空鉄道"}], [request("../000")],
                         [request("000101"), request("000101")]):
            with self.subTest(stations=stations), self.assertRaises(ValueError):
                self.compare(*stations)
        with self.assertRaises(ValueError):
            self.compare(request("000101"), years=True)


if __name__ == "__main__":
    unittest.main()
