from datetime import date, timedelta
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from development_drafts.near_demand import inspect_signal
from publish_land_prices import package_area_release, package_release
from publish_retail_rent import json_bytes


PUBLISHED = Path("data/published")
WATANABE = {"kind": "station_passengers", "stationCode": "009044", "station": "渡辺通",
            "operator": "福岡市", "line": "3号線(七隈線)"}
TSUKIJI = {"kind": "station_passengers", "stationCode": "003860", "station": "築地",
           "operator": "東京地下鉄", "line": "2号線日比谷線"}
MIGRATION = {"kind": "domestic_migration", "asOf": "2026-12-20"}


class DevelopmentNearDemandTests(unittest.TestCase):
    def local_copy(self, *files):
        root = Path(self.enterContext(TemporaryDirectory()))
        for name in ("resident-registry/current.json", "resident-registry/catalog.json", *files):
            path = root / PUBLISHED / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / PUBLISHED / name, path)
        return root

    def test_two_wards_use_their_own_fiscal_year_station_series(self):
        for code, area, selector in [("40133", "福岡県福岡市中央区", WATANABE), ("13102", "東京都中央区", TSUKIJI)]:
            with self.subTest(code=code):
                data = inspect_signal(ROOT, code, selector)
                self.assertEqual(data, json.loads(json.dumps(data, allow_nan=False)))
                self.assertEqual((data["areaCode"], data["area"]), (code, area))
                self.assertEqual((data["periodKind"], data["unit"]), ("fiscal_year", "人/日"))
                self.assertEqual(data["version"], data["versions"]["station-directory"])
                self.assertEqual(data["sources"][1], data["sourcePins"]["S12"]["url"])
                self.assertRegex(data["sourcePins"]["S12"]["sha256"], "^[a-f0-9]{64}$")
                path = ROOT / PUBLISHED / "land-station-context/areas" / f"{code}.json"
                rows = json.loads(path.read_bytes())["profiles"][selector["stationCode"]]["annual"]
                latest = rows[-2:]
                periods = [str(row["year"]) for row in latest]
                self.assertEqual(data["periods"][-2:], periods)
                if all(row["passengersPerDay"] and not row["note"] for row in latest):
                    a, b = (row["passengersPerDay"] for row in latest)
                    self.assertEqual(data["series"][0]["values"][-2:], [a, b])
                    self.assertEqual(data["change"], {"from": periods[0], "to": periods[1], "delta": [b - a]})
                else:
                    self.assertIsNone(data["change"])
                self.assertIn("出入口", data["caution"])

    def test_wrong_station_ward_line_operator_or_name_does_not_fall_back(self):
        for code, change in [("13102", {}), ("40133", {"operator": "別の事業者"}),
                             ("40133", {"station": "別駅"}), ("40133", {"line": "別路線"}),
                             ("40133", {"stationCode": TSUKIJI["stationCode"]})]:
            with self.subTest(code=code, change=change):
                self.assertIsNone(inspect_signal(ROOT, code, {**WATANABE, **change}))
        for code in ("40133", "../x", "13100"):
            self.assertIsNone(inspect_signal(ROOT, code, TSUKIJI))

    def test_boardings_alone_are_not_a_drop_in_total_passenger_traffic(self):
        station = {"kind": "station_passengers", "stationCode": "001169", "station": "勾当台公園",
                   "operator": "仙台市", "line": "南北線"}
        table = inspect_signal(ROOT, "04101", station)
        counts = dict(zip(table["periods"], table["series"][0]["values"], strict=True))
        self.assertEqual(counts["2023"], 32856)
        self.assertIsNone(counts["2024"])
        if table["periods"][-1] == "2024":
            self.assertIsNone(table["change"])
            self.assertIn("2023年度", table["summary"])

    def test_station_directory_entry_requires_local_points_on_the_same_release(self):
        root = self.local_copy("station-passengers/current.json", "station-directory/current.json",
                               "station-directory/shards/0090.json")
        local = PUBLISHED / "land-station-context"
        (root / local / "areas").mkdir(parents=True)
        area = json.loads((ROOT / local / "areas/40133.json").read_bytes())
        meta = json.loads((ROOT / local / "current.json").read_bytes())
        for field in ("version", "areas", "sha256"):
            del meta[field]
        area["points"] = {}
        for pin, expected in [(meta["archiveSha256"], "reference point"), ("a" * 64, "releases disagree")]:
            with self.subTest(pin=pin):
                manifest, body = package_area_release({**meta, "archiveSha256": pin}, {"40133": area})
                (root / local / "current.json").write_bytes(json_bytes(manifest))
                (root / local / "areas/40133.json").write_bytes(body["40133"])
                with self.assertRaisesRegex(ValueError, expected):
                    inspect_signal(root, "40133", WATANABE)

    def test_calendar_year_net_flows_and_changes_are_separate(self):
        data = inspect_signal(ROOT, "04101", MIGRATION)
        self.assertEqual((data["area"], data["unit"], data["periodKind"]), ("宮城県仙台市青葉区", "人", "year"))
        self.assertEqual(data["periods"], ["2023", "2024", "2025"])
        self.assertEqual(data["series"][0]["values"], [1269, 609, 504])
        self.assertEqual(data["series"][1]["values"], [-348, -648, -747])
        self.assertEqual(data["change"], {"from": "2024", "to": "2025", "delta": [-105, -99]})
        self.assertIn("国内", data["method"])
        self.assertIn("社会増減", data["caution"])
        self.assertEqual(list(data["sourcePins"]), data["periods"])
        self.assertEqual([r["url"] for r in data["sourcePins"].values()], data["sources"])
        self.assertIn("stat_infid=000040428750", data["sourcePins"]["2025"]["url"])

    def test_census_pair_keeps_its_five_year_interval_and_geography(self):
        table = inspect_signal(ROOT, "13102", {"kind": "daytime", "asOf": "2026-12-20"})
        self.assertEqual(table["series"], [{"label": "昼間人口", "values": [608603, 633390]},
                                          {"label": "常住人口", "values": [141183, 169179]}])
        self.assertEqual(table["change"], {"from": "2015", "to": "2020", "delta": [24787, 27996]})
        self.assertIn("通勤・通学", table["method"])
        self.assertIn("観光", table["caution"])
        self.assertEqual(table["area"], "東京都中央区")

    def test_release_dates_are_inclusive_and_not_observation_dates(self):
        release = json.loads((ROOT / PUBLISHED / "station-passengers/current.json").read_bytes())
        before = date.fromisoformat(release["releasedOn"]) - timedelta(days=1)
        self.assertIsNone(inspect_signal(ROOT, "40133", {**WATANABE, "asOf": before.isoformat()}))
        old = inspect_signal(ROOT, "04101", {**MIGRATION, "asOf": "2026-04-22"})
        self.assertEqual(old["periods"][-1], "2024")
        self.assertNotIn("2025", old["sourcePins"])
        new = inspect_signal(ROOT, "04101", {**MIGRATION, "asOf": "2026-04-23"})
        self.assertEqual(new["periods"][-1], "2025")
        census = inspect_signal(ROOT, "04101", {"kind": "daytime", "asOf": "2022-07-21"})
        self.assertEqual(census["periods"], ["2015"])
        self.assertIsNone(census["change"])

    def test_unknown_partial_and_extra_selectors_are_rejected(self):
        for selector in (None, {}, {"kind": "rent"}, {"kind": "daytime", "station": "渡辺通"},
                         {**MIGRATION, "asOf": "20260423"}, {**MIGRATION, "asOf": None},
                         {**WATANABE, "stationCode": "../x"}, {**WATANABE, "line": " "},
                         {k: v for k, v in TSUKIJI.items() if k != "operator"}):
            with self.subTest(selector=selector), self.assertRaises(ValueError):
                inspect_signal(ROOT, "40133", selector)

    def test_missing_years_are_not_bridged_and_changed_citations_fail(self):
        root = self.local_copy()
        local = PUBLISHED / "migration-by-age"
        (root / local / "areas").mkdir(parents=True)
        meta = json.loads((ROOT / local / "current.json").read_bytes())
        rows = json.loads((ROOT / local / "areas/04101.json").read_bytes())["annual"]
        for field in ("version", "areas", "sha256"):
            del meta[field]

        def publish():
            manifest, body = package_release(meta, {"04101": [r for r in rows if r["year"] != 2024]})
            (root / local / "current.json").write_bytes(json_bytes(manifest))
            (root / local / "areas/04101.json").write_bytes(body["04101"])

        publish()
        result = inspect_signal(root, "04101", MIGRATION)
        self.assertIsNone(result["change"])
        self.assertEqual(result["series"][1]["values"], [-348, None, -747])
        self.assertNotIn("2024", result["sourcePins"])
        (root / local / "areas/04101.json").write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
            inspect_signal(root, "04101", MIGRATION)
        next(row for row in meta["yearlyVerification"] if row["year"] == 2025)["source"] = "https://example.org"
        publish()
        with self.assertRaisesRegex(ValueError, "statistical source"):
            inspect_signal(root, "04101", MIGRATION)


if __name__ == "__main__":
    unittest.main()
