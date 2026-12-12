from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest
from xml.etree import ElementTree

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_migration_by_age as migration


class MigrationByAgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = migration.DATA / "raw" / migration.DATASET
        cls.index, cls.payloads = migration.build_release(cls.raw)

    def rows(self, code):
        blob = self.payloads[code]
        self.assertEqual(sha256(blob).hexdigest(), self.index["sha256"][code])
        data = json.loads(blob)
        self.assertEqual(data["areaCode"], code)
        return {r["year"]: r for r in data["annual"]}

    def test_coverage_and_sources(self):
        self.assertEqual(len(self.payloads), 1968)
        self.assertNotIn("00001", self.payloads)
        self.assertNotIn("00002", self.payloads)
        self.assertEqual(self.index["ageBands"][4:6], ["20〜24歳", "25〜29歳"])
        self.assertEqual(self.index["ageBands"][-1], "90歳以上")
        verify = self.index["yearlyVerification"]
        self.assertEqual([entry["areaCount"] for entry in verify], [1965] * 6 + [1961] * 2)
        self.assertEqual([entry["nonzeroResidualCount"] for entry in verify], [50, 54, 32, 39, 48, 26, 46, 15])
        self.assertEqual(verify[0]["parts"][1]["statisticalTableId"], "000031790269")
        self.assertEqual([(p["firstPrefix"], p["lastPrefix"]) for p in verify[0]["parts"]],
                         [("00", "12"), ("13", "29"), ("30", "47")])
        self.assertEqual(verify[1]["parts"][2]["statisticalTableId"], "000031905561")
        self.assertEqual(verify[-1]["statisticalTableId"], "000040428750")
        self.assertTrue(all(r["byAge"] == [0] * 19 for r in self.rows("00000").values()))

    def test_rereads_old_and_new_tables_without_replacing_all_ages(self):
        sakai = self.rows("27144")
        self.assertEqual(list(sakai), list(range(2018, 2026)))
        for year, net, young in ((2018, -101, 14), (2019, -6, -17), (2025, 466, 279)):
            row = sakai[year]
            self.assertEqual((row["netMigration"], sum(row["byAge"][4:6])), (net, young))
        tokyo = self.rows("13100")[2020]
        self.assertEqual((tokyo["netMigration"], sum(tokyo["byAge"]), tokyo["unallocatedNet"]), (13034, 13035, -1))
        chuo = self.rows("27128")[2025]
        self.assertEqual((chuo["netMigration"], chuo["byAge"][4:6]), (-613, [1146, -65]))
        self.assertEqual([chuo[k] for k in ("age0To14", "age15To64", "age65Plus")], [-393, 8, -228])

    def test_uses_geographies_and_names_of_the_original_year(self):
        self.assertEqual(self.rows("28221")[2018]["areaName"], "篠山市")
        self.assertEqual(self.rows("28221")[2019]["areaName"], "丹波篠山市")
        self.assertEqual(self.rows("40231")[2018]["areaName"], "那珂川市")
        self.assertEqual(list(self.rows("22131")), list(range(2018, 2024)))
        self.assertEqual(list(self.rows("22138")), [2024, 2025])

    def test_refuses_an_unexpected_source_or_changed_workbook(self):
        entry = self.index["yearlyVerification"][-1]
        for change in ({"source": "wrong"}, {"archive": "../test"}, {"archiveBytes": 3}, {"archiveSha256": "0" * 64}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                migration.archive(self.raw, {**entry, **change}, 2025, 1, entry["statisticalTableId"])

    def test_rejects_incomplete_noninteger_or_misaligned_counts(self):
        for counts in ([0] * 22, [0] * 22 + [1], *([bad] + [0] * 22 for bad in (None, "-", "X", 0.5, True))):
            with self.subTest(counts=counts), self.assertRaises(ValueError):
                migration.observation(2025, "27128", "中央区", counts)
        sample = ("27128", "中央区", [0] * 23)
        with self.assertRaisesRegex(ValueError, "repeated area"):
            migration.collect_year(2025, [sample, sample])

    def test_cross_checks_ward_and_city_even_when_national_balance_is_zero(self):
        rows = {}
        for code, data in self.payloads.items():
            latest = json.loads(data)["annual"][-1]
            if latest["year"] == 2025:
                rows[code] = latest
        rows["27128"]["byAge"][4] += 1
        with self.assertRaisesRegex(ValueError, "27100"):
            migration.verify_sums(2025, rows)

    def test_rejects_formula_even_if_negative_result_is_cached(self):
        cell = ElementTree.fromstring(f'<c xmlns="{migration.XLSX_NS[1:-1]}" r="M7"><f>1-2</f><v>-1</v></c>')
        with self.assertRaisesRegex(ValueError, "formula"):
            migration.signed_cell(cell, [])
