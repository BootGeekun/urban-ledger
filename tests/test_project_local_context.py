from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from insights.project_context import DAYTIME, MIGRATION, ProjectLedger
from insights.project_local_context import HOUSING, add_context_tables
from insights.project_prose import render
from insights.project_release_checks import _table as validate_public_table
from insights.projects import instant
from publish_land_prices import package_release
from publish_migration_by_age import AGES
from publish_retail_rent import write_flat


CODE = "40131"
AREA = {"areaName": "福岡市東区", "geographyType": "designated_city_ward", "parent": "40130"}
PARENT = {"areaName": "福岡市"}
NOW = instant("2026-12-18T04:16:46+09:00")


def source(year, **fields):
    return {"year": year, "source": f"https://example.org/{year}", **fields}


class ProjectLocalContextTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        with patch("insights.project_context.regions", return_value={CODE: AREA, "40130": PARENT}):
            self.ledger = ProjectLedger(self.root)

    def release(self, dataset, verification, annual, **meta):
        release, payloads = package_release({"dataset": dataset, "credit": "試験統計",
                                             "years": [r["year"] for r in verification],
                                             "yearlyVerification": verification, **meta}, {CODE: annual})
        write_flat(self.root / dataset, release, payloads)
        return release

    def tables(self, *chosen, as_of=NOW, existing=None):
        tables, gaps = list(existing or []), []
        add_context_tables(self.ledger, CODE, list(chosen), tables, gaps, as_of)
        for table in tables:
            validate_public_table(table, as_of, {})
        return {row["id"]: row for row in tables}, gaps

    def migration(self):
        def row(year, net, low, high, name="東区"):
            ages = [0] * len(AGES)
            ages[4], ages[5] = low, high
            return {"year": year, "areaName": name, "netMigration": net, "byAge": ages}

        return self.release(MIGRATION, [source(2019, parts=[
            source(2019, firstPrefix="00", lastPrefix="29", publicUpdateDate="2020-01-31"),
            source(2019, firstPrefix="30", lastPrefix="47", publicUpdateDate="2020-01-31")
            | {"source": "https://example.org/west-2019"},
        ]), source(2020, publicUpdateDate="2021-01-29"), source(2021, publicUpdateDate="2022-01-28"),
            source(2022, publicUpdateDate="2023-01-30")], [
            row(2019, 17, 4, 6), row(2020, 500, 400, 10, "別の東区"),
            row(2021, -8, -15, 4), row(2022, 18, 5, -5),
        ], unit="人", ageBands=AGES)

    def test_migration_signed_age_sum_without_geographic_fallback(self):
        release = self.migration()
        tables, gaps = self.tables("domestic_migration")
        table = tables["domestic_migration"]
        self.assertEqual(table["periods"], ["2020", "2021", "2022"])
        self.assertEqual([row["values"] for row in table["series"]], [[None, -8, 18], [None, -11, 0]])
        self.assertIn("20代で差し引き0人", table["summary"])
        self.assertEqual(gaps, [])
        self.assertEqual(self.ledger.used[MIGRATION], {"version": release["version"],
                                                       "files": {CODE: release["sha256"][CODE]}})
        self.assertEqual(render("2021年は{{v:domestic_migration:1:2021}}人。", {}, tables), "2021年は-11人。")

    def test_uses_legacy_regional_volume_and_publication_date(self):
        self.migration()
        tables, _ = self.tables("domestic_migration", as_of=instant("2022-01-01T00:00:00+09:00"))
        table = tables["domestic_migration"]
        self.assertEqual(table["periods"], ["2019", "2020"])
        self.assertEqual(table["sources"], ["https://example.org/west-2019"])

    def test_vacancy_uses_local_archive_and_preserves_zero_and_exclusion(self):
        years = [2013, 2018, 2023]
        annual = [{"year": y, "areaName": "福岡市　東区", "geographyType": "designated_city_ward",
                   "rentalVacantDwellings": count} for y, count in zip(years, [110, 120, 0], strict=True)]
        annual[0]["verification"] = {"source": "https://example.org/local-archive"}
        self.release(HOUSING, [source(y, referenceDate=f"{y}-10-01", coverageExclusions={
            "affectedAreaCodes": [CODE] if y == 2018 else [], "source": "https://example.org/exclusion",
        }) for y in years], annual, unit="戸")
        tables, gaps = self.tables("rental_vacancies")
        row = tables["rental_vacancies"]
        self.assertEqual(row["periods"], ["2013-10-01", "2018-10-01", "2023-10-01"])
        self.assertEqual(row["series"][0]["values"], [110, None, 0])
        self.assertEqual(row["sources"], ["https://example.org/local-archive", "https://example.org/exclusion",
                                          "https://example.org/2023"])
        self.assertIn("2018年", gaps[0])
        self.assertEqual(render("2023年は{{v:rental_vacancies:0:2023-10-01}}戸。", {}, tables), "2023年は0戸。")

    def test_daytime_type_check_missing_and_replacement(self):
        def row(year, kind, day, night):
            return {"year": year, "referenceDate": f"{year}-10-01", "areaName": "福岡市 東区",
                    "areaTypeCode": kind, "daytimePopulation": day, "nighttimePopulation": night}

        self.release(DAYTIME, [source(y, referenceDate=f"{y}-10-01", published=f"{y + 2}-07-22") for y in [2015, 2020]],
                     [row(2015, "1", 330, 440), row(2020, "0", 95, 100)],
                     units={"daytimePopulation": "人", "nighttimePopulation": "人"})
        tables, gaps = self.tables("daytime", existing=[{"id": "daytime", "summary": "old"}])
        table = tables["daytime"]
        self.assertEqual(table["series"], [{"label": "昼間人口", "values": [None, 95]},
                                          {"label": "常住人口", "values": [None, 100]}])
        self.assertEqual(table["sources"], ["https://example.org/2020"])
        self.assertEqual(gaps, [])
        self.assertIn("95.0人", table["summary"])

    def test_missing_rows_report_limits_and_unselected_sources_are_unread(self):
        self.assertEqual(self.tables(), ({}, []))
        self.assertEqual(self.ledger.used, {})
        for chosen in ["daytime", None, ["daytime", "daytime"], ["ds-does-not-exist"], [{}]]:
            with self.subTest(chosen=chosen), self.assertRaisesRegex(ValueError, "contextTables"):
                add_context_tables(self.ledger, CODE, chosen, [], [], NOW)
        manifest, payloads = package_release({"dataset": HOUSING, "credit": "試験統計", "unit": "戸", "years": [2023],
                                             "yearlyVerification": [source(2023, referenceDate="2023-10-01")]}, {})
        write_flat(self.root / HOUSING, manifest, payloads)
        tables, gaps = self.tables("rental_vacancies")
        self.assertEqual(tables, {})
        self.assertIn("市区全体", gaps[0])

    def test_changed_area_bytes_fail_closed(self):
        self.migration()
        area = self.root / MIGRATION / "areas" / f"{CODE}.json"
        area.write_bytes(area.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
            self.tables("domestic_migration")


if __name__ == "__main__":
    unittest.main()
