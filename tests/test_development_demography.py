from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from development_drafts.demography import inspect_area
from publish_land_prices import package_release
from publish_resident_registry import area_catalog
from publish_retail_rent import json_bytes


REGISTRY = Path("data/published/resident-registry")
CODE = "13102"


class DevelopmentDemographyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.directory = self.root / REGISTRY
        (self.directory / "areas").mkdir(parents=True)
        # Use the publisher's file format, with an invented pair of annual values.
        release = json.loads((ROOT / REGISTRY / "current.json").read_bytes())
        self.sources = release["yearlyVerification"][-2:]
        self.years = [item["year"] for item in self.sources]
        self.rows = [
            dict(year=y, referenceDate=f"{y}-01-01", sourceKind="official", authorityCode=CODE + "4",
                 prefectureName="東京都", areaName="中央区", geographyType="special_ward",
                 population=p, households=h, movement=None)
            for y, p, h in zip(self.years, [1000, 990], [490, 500])
        ]
        self.rows[-1]["movement"] = dict(year=self.years[0], births=8, deaths=28, naturalChange=-20,
                                         inMoves=33, outMoves=27, otherEntries=5, otherRemovals=1,
                                         socialChange=10, totalChange=-10)

    def publish(self, rows=None, **extra):
        annual = {CODE: rows or self.rows}
        catalog = area_catalog(annual)
        manifest, payloads = package_release({
            "dataset": "resident-registry", "years": self.years, "yearlyVerification": self.sources,
            "units": {"population": "人", "households": "世帯"},
            "catalog": {"path": "catalog.json", "sha256": sha256(catalog).hexdigest()}, **extra,
        }, annual)
        (self.directory / "catalog.json").write_bytes(catalog)
        (self.directory / "current.json").write_bytes(json_bytes(manifest))
        (self.directory / f"areas/{CODE}.json").write_bytes(payloads[CODE])

    def test_annual_stocks_and_prior_calendar_year_movement(self):
        self.publish()
        data = inspect_area(self.root, CODE)
        self.assertEqual(data["period"], "/".join(row["referenceDate"] for row in self.rows))
        self.assertEqual(data["population"], {"before": 1000, "after": 990, "delta": -10})
        self.assertEqual(data["households"], {"before": 490, "after": 500, "delta": 10})
        self.assertEqual(data["movement"], {"year": self.years[0], "naturalChange": -20,
                                           "socialChange": 10, "netMigration": 6})
        self.assertIn("東京都中央区全体", data["text"])
        self.assertIn("その他", data["text"])
        self.assertEqual(list(data["sources"].values()),
                         [{"url": r["source"], "sha256": r["archiveSha256"]} for r in self.sources])
        self.publish(credit="出典表記の改訂")
        self.assertEqual(inspect_area(self.root, CODE), data)

    def test_zero_counts_and_unpublished_movement(self):
        for row in self.rows:
            row.update(population=0, households=0, movement=None)
        self.publish()
        data = inspect_area(self.root, CODE)
        self.assertEqual(data["population"]["delta"], 0)
        self.assertIsNone(data["movement"])
        self.assertNotIn("社会増減", data["text"])
        self.assertNotIn("+0", data["text"])

    def test_no_fallback_or_inference_across_gaps_boundaries_or_conflicts(self):
        for update in ({"population": None}, {"households": False}, {"sourceMarker": "***"},
                       {"areaName": "旧中央区"}, {"sourceKind": "sum"}, {"authorityCode": "131016"}, {"authorityCode": "131025"},
                       {"geographyType": "municipality"}, {"referenceDate": "2020-10-01"}, {"population": 1010}):
            with self.subTest(update=update):
                self.publish([{**self.rows[0], **update}, self.rows[-1]])
                self.assertIsNone(inspect_area(self.root, CODE))
        for rows in (self.rows[1:], [*self.rows, self.rows[-1]]):
            self.publish(rows)
            self.assertIsNone(inspect_area(self.root, CODE))
        self.rows[-1]["movement"]["otherEntries"] += 1
        self.publish()
        self.assertIsNone(inspect_area(self.root, CODE))

    def test_release_integrity_and_annual_source_pins(self):
        for name in ("current.json", "catalog.json", f"areas/{CODE}.json"):
            with self.subTest(name=name):
                self.publish()
                path = self.directory / name
                path.write_bytes(json_bytes({**json.loads(path.read_bytes()), "tamper": True}))
                with self.assertRaises(ValueError):
                    inspect_area(self.root, CODE)
        sources = deepcopy(self.sources)
        for update in ({"source": "https://example.org/not-estat"}, {"archiveSha256": ""},
                       {"statisticalTableId": sources[0]["statisticalTableId"]},
                       {"archiveSource": sources[0]["archiveSource"]}, {"archiveSha256": sources[0]["archiveSha256"]}):
            self.sources[-1] = {**sources[-1], **update}
            self.publish()
            self.assertIsNone(inspect_area(self.root, CODE))

    def test_same_named_wards_are_never_aggregated_or_replaced_by_parent(self):
        for code, name in [("40133", "福岡県福岡市中央区"), ("13102", "東京都中央区"), ("04101", "宮城県仙台市青葉区")]:
            with self.subTest(code=code):
                data = inspect_area(ROOT, code)
                self.assertEqual((data["areaCode"], data["area"]), (code, name))
                official = json.loads((ROOT / REGISTRY / f"areas/{code}.json").read_bytes())["annual"][-1]
                self.assertEqual(data["population"]["after"], official["population"])
                self.assertEqual(data["households"]["after"], official["households"])
        for code in ("13100", "22137", "13000", "../x"):
            self.assertIsNone(inspect_area(ROOT, code))


if __name__ == "__main__":
    unittest.main()
