from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from insights.inputs import digest
from insights.project_context import ECONOMIC, PROJECTIONS, ProjectLedger
from insights.project_local_context import add_context_tables
from insights.project_prose import render
from insights.project_release_checks import _table as validate_public_table
from insights.project_tables import PROJECTION_LABELS, PROJECTION_TABLE, PROJECTION_YEARS
from insights.projects import instant
from publish_retail_rent import json_bytes


NOW = instant("2026-12-18T04:16:46+09:00")
CODE = "40131"
AREA = {"areaName": "福岡市東区", "prefectureName": "福岡県", "geographyType": "designated_city_ward", "parent": "40130"}
HAMAMATSU = {**AREA, "areaName": "浜松市中央区", "prefectureName": "静岡県", "parent": "22130"}


class ProjectGrowthContextTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        with patch("insights.project_context.regions", return_value={CODE: AREA, "22138": HAMAMATSU}):
            self.ledger = ProjectLedger(self.root)

    def publish(self, dataset, code, rows, *, shard=None, **meta):
        prefix = code[:2]
        relative = f"prefectures/{prefix}.json"
        path = self.root / dataset / relative
        path.parent.mkdir(parents=True)
        payload = json_bytes({"dataset": dataset, "schemaVersion": 1, "prefectureCode": prefix, "areas": rows,
                              **(shard or {})})
        path.write_bytes(payload)
        manifest = {"dataset": dataset, "schemaVersion": 1, "credit": "試験統計", **meta,
                    "prefectures": {prefix: {"path": relative, "sha256": sha256(payload).hexdigest(), "areaCount": len(rows)}}}
        (path.parent.parent / "current.json").write_bytes(json_bytes({**manifest, "version": digest(manifest)}))
        return path

    def projection(self, *, code=CODE, area=AREA, source="national", retired=None):
        row = {**area, "areaCode": code, "source": source, "retiredOn": retired,
               "geographyDate": "2024-01-01" if source == "hamamatsu" else "2023-12-01", "series": {
                   str(year): {"year": year, "kind": "census_base" if year == 2020 else "projection",
                               "population": year * 10, "ageGroups": {"20-29": year}}
                   for year in PROJECTION_YEARS}}
        return self.publish(PROJECTIONS, code, {code: row}, releaseYear=2023, baseYear=2020,
                            unit="人", years=PROJECTION_YEARS, publishedOn="2023-12-22",
                            sourceUrl="https://example.org/ipss", sourceFiles={
                                "national": {"url": "https://example.org/national.xlsx"},
                                "hamamatsu": {"url": "https://example.org/hamamatsu.xlsx"}})

    def economy(self):
        snapshot = {"referenceDate": "2021-06-01"}
        return self.publish(ECONOMIC, CODE, {CODE: {
            "areaName": "福岡市 東区", "areaTypeCode": "0", "establishments": 400, "employees": 700,
            "establishmentsIncludingUnknownBusiness": 500, "industries": {"I": {"establishments": 60, "employees": "X"}},
        }}, shard=snapshot, **snapshot, published="2023-06-27", markers={"X": "秘匿"}, industries={"I": "卸売業，小売業"},
            sources=[{"tableNumber": "9-1A", "source": "https://example.org/establishments"},
                     {"tableNumber": "9-1B", "source": "https://example.org/employees"}])

    def collect(self, chosen, *, code=CODE, when=NOW, industries=()):
        tables, gaps = [], []
        add_context_tables(self.ledger, code, chosen, tables, gaps, when, economic_industries=industries)
        for table in tables:
            validate_public_table(table, when, {})
        return tables, gaps

    def test_projection_rates_pair_like_groups_and_always_label_the_reference_census(self):
        self.projection()
        table, = self.collect([PROJECTION_TABLE])[0]
        table["series"][3]["values"][-1] = 1818
        refs = {PROJECTION_TABLE: table}
        self.assertEqual(render("{{forecast_pct:population_projection:総人口:2050}}%。", {}, refs),
                         "2050年推計の総人口は2020年国勢調査比で+1.5%。")
        self.assertEqual(render("{{forecast_pct:population_projection:20代人口:2050}}%。", {}, refs),
                         "2050年推計の20代人口は2020年国勢調査比で-10.0%。")
        for fragment in ("総人口:2020}}%", "20代人口:2024}}%", "総人口:2050}}人", "0:2050}}%"):
            with self.subTest(fragment=fragment), self.assertRaises(ValueError):
                render("{{forecast_pct:population_projection:" + fragment, {}, refs)
        table["series"][1]["values"][0] = 0
        with self.assertRaisesRegex(ValueError, "base"):
            render("{{forecast_pct:population_projection:20代人口:2050}}%", {}, refs)

    def test_projection_keeps_2025_and_later_in_the_estimate_series(self):
        path = self.projection()
        table, = self.collect([PROJECTION_TABLE])[0]
        self.assertEqual([series["label"] for series in table["series"]], list(PROJECTION_LABELS))
        self.assertEqual(table["series"][1]["values"][:2], [2020, None])
        self.assertEqual(table["series"][3]["values"][:2], [None, 2025])
        self.assertEqual(render("2025年の{{named:population_projection:将来推計 20代人口:2025}}人。",
                                {}, {PROJECTION_TABLE: table}), "2025年の将来推計 20代人口は2,025人。")
        with self.assertRaisesRegex(ValueError, "projection"):
            render("2025年は{{v:population_projection:3:2025}}人。", {}, {PROJECTION_TABLE: table})
        with self.assertRaisesRegex(ValueError, "Literal quantity"):
            render("2025事業所。", {}, {PROJECTION_TABLE: table})
        self.assertEqual(self.ledger.used[PROJECTIONS]["files"]["prefectures/40.json"], sha256(path.read_bytes()).hexdigest())
        with self.assertRaisesRegex(ValueError, "projection"):
            validate_public_table(table, instant("2023-12-21T23:59:59+09:00"), {})
        wrong = deepcopy(table)
        wrong["series"][3]["values"][0] = 2020
        with self.assertRaisesRegex(ValueError, "distinguish"):
            validate_public_table(wrong, NOW, {})
        wrong = {**table, "dataset": "resident-registry"}
        with self.assertRaisesRegex(ValueError, "projection"):
            validate_public_table(wrong, NOW, {})

    def test_projection_prefers_exact_hamamatsu_reference(self):
        self.projection(code="22138", area=HAMAMATSU, source="hamamatsu")
        table, = self.collect([PROJECTION_TABLE], code="22138")[0]
        self.assertIn("2024年の浜松市の3区", table["method"])
        self.assertIn("https://example.org/hamamatsu.xlsx", table["sources"])

    def test_projection_ignores_retired_codes(self):
        self.projection(retired="2024-01-01")
        tables, gaps = self.collect([PROJECTION_TABLE])
        self.assertEqual(tables, [])
        self.assertTrue(gaps)

    def test_economic_denominators_sources_and_suppressed_cell(self):
        self.economy()
        establishment, employment = self.collect(["economic_census"], industries=["I"])[0]
        self.assertEqual(establishment["series"][0]["values"], [400])
        self.assertEqual(employment["series"][0]["values"], [700])
        self.assertIn("全産業の15.0%", establishment["summary"])
        self.assertEqual(employment["series"][1]["values"], [None])
        self.assertEqual(establishment["sources"], ["https://example.org/establishments"])
        self.assertEqual(employment["sources"], ["https://example.org/employees"])
        self.assertNotIn("500", establishment["summary"])
        self.assertTrue(all(len(table["series"]) == 1 for table in self.collect(["economic_census"])[0]))

    def test_economic_prepublication_and_bad_selection(self):
        self.economy()
        tables, gaps = self.collect(["economic_census"], when=instant("2023-06-26T23:59:59+09:00"))
        self.assertEqual(tables, [])
        self.assertTrue(gaps)
        self.assertEqual(self.ledger.used[ECONOMIC]["files"], {})
        for chosen, industries in [([], ["I"]), (["economic_census"], ["I", "I"]), (["economic_census"], ["Z"])]:
            with self.subTest(chosen=chosen, industries=industries), self.assertRaisesRegex(ValueError, "economicIndustries"):
                self.collect(chosen, industries=industries)

    def test_shard_changes_fail_closed(self):
        path = self.economy()
        path.write_bytes(path.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
            self.collect(["economic_census"])
