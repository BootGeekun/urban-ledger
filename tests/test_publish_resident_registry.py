import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_resident_registry as registry


INITIAL_ARCHIVES_SHA = "0291d1b192ae3db9f49ad16dedd440cadb90aab75bb7f7de4a4a20ca2c6703bc"
INITIAL_2024_SHA = "f76c54a5f59f1e78a53910a649d96fa24001bfd2efc5d91ecef66b4849bb246b"
INITIAL_2026_SHA = "76378bfa269f3b3c5681eeb895929f2078a25d719bf5d3428d1394831e95df17"


class ResidentRegistryPublicationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = registry.DATA / "raw" / registry.DATASET
        cls.manifest, cls.payloads, cls.catalog = registry.build_release(cls.raw)
        raw = json.loads((cls.raw / "manifest.json").read_bytes())
        cls.entries = {int(entry["reference_date"][:4]): entry for entry in raw["files"]}
        initial_shas = "".join(cls.entries[year]["sha256"] for year in range(2014, 2027))
        cls.initial_archives = hashlib.sha256(initial_shas.encode()).hexdigest() == INITIAL_ARCHIVES_SHA

    def rows(self, code):
        payload = self.payloads[code]
        self.assertEqual(hashlib.sha256(payload).hexdigest(), self.manifest["sha256"][code])
        area = json.loads(payload)
        self.assertEqual(area["areaCode"], code)
        return {row["year"]: row for row in area["annual"]}

    def test_source_totals_and_tokyo_sum_cover_nationwide_areas(self):
        self.assertEqual(self.manifest["years"], list(range(2014, max(self.entries) + 1)))
        verification = self.manifest["yearlyVerification"]
        original_years = [edition for edition in verification if edition["year"] <= 2026]
        if self.initial_archives:
            self.assertEqual(sum(edition["officialAreaCount"] for edition in original_years), 29615)
            self.assertEqual(sum(edition["unpublishedAreaCount"] for edition in original_years), 7)
        self.assertEqual(verification[-1]["referenceDate"], f"{max(self.entries)}-01-01")
        if self.entries[2026]["sha256"] != INITIAL_2026_SHA:
            return
        self.assertNotIn("retrievedAt", original_years[-1])
        samples = {
            "00000": (123767642, 61747140, "official"), "27000": (8775326, 4618574, "official"),
            "13100": (9796723, 5600989, "sum"), "27127": (143711, 91702, "official"),
            "27144": (134676, 66034, "official"), "01695": (0, 0, "official"),
        }
        for code, expected in samples.items():
            with self.subTest(code=code):
                row = self.rows(code)[2026]
                self.assertEqual((row["population"], row["households"], row["sourceKind"]), expected)
        wards = [self.rows(code)[2026] for code in registry.TOKYO_WARD_CODES]
        self.assertEqual(tuple(sum(row[key] for row in wards) for key in ("population", "households")), samples["13100"][:2])

    def test_catalog_preserves_latest_source_label_and_historical_coverage(self):
        self.assertEqual(hashlib.sha256(self.catalog).hexdigest(), self.manifest["catalog"]["sha256"])
        entries = {area["areaCode"]: area for area in json.loads(self.catalog)["areas"]}
        self.assertEqual(entries.keys(), self.payloads.keys())
        self.assertTrue({"county", "islands"}.issubset({area["geographyType"] for area in entries.values()}))
        if self.entries[2024]["sha256"] != INITIAL_2024_SHA:
            return
        self.assertEqual(entries["22137"], {
            "areaCode": "22137", "areaName": "浜松市天竜区（再編前）", "prefectureName": "静岡県",
            "geographyType": "designated_city_ward", "firstYear": 2014, "lastYear": 2024,
        })
        self.assertEqual(entries["22140"]["firstYear"], 2024)
        self.assertEqual(self.rows("22140")[2024]["areaName"], "浜松市天竜区（再編後）")
        old = self.rows("22137")[2024]
        self.assertEqual((old["population"], old["households"], old["sourceMarker"]), (None, None, "***"))
        self.assertEqual(min(self.rows("22140")), 2024)

    def test_movement_coverage_and_reported_counts(self):
        verification = self.manifest["yearlyVerification"]
        self.assertEqual([edition["movementYear"] for edition in verification], list(range(2013, max(self.entries))))
        if self.initial_archives:
            original_years = [edition for edition in verification if edition["year"] <= 2026]
            self.assertEqual(sum(edition["movementAreaCount"] for edition in original_years), 29625)
            self.assertEqual(sum(edition["unpublishedMovementAreaCount"] for edition in original_years), 3)
        if self.entries[2026]["sha256"] != INITIAL_2026_SHA:
            return
        samples = {
            "01202": ((865, 4430, -3565, 8206, 8421, 89, 64, -190, -3755), (7611, 595, 8108, 313)),
            "27144": ((833, 1665, -832, 6362, 5658, 44, 116, 632, -200), (5881, 481, 5426, 232)),
            "12234": ((86, 785, -699, 973, 934, 5, 20, 24, -675), (828, 145, 850, 84)),
            "01695": ((0, 0, 0, 0, 0, 0, 0, 0, 0), (0, 0, 0, 0)),
        }
        breakdown_keys = ("inMovesDomestic", "inMovesAbroad", "outMovesDomestic", "outMovesAbroad")
        for code, (expected, breakdown) in samples.items():
            with self.subTest(code=code):
                self.assertEqual(self.rows(code)[2026]["movement"], {
                    "year": 2025, **dict(zip(registry.MOVEMENT_COUNTS, expected)),
                    **dict(zip(breakdown_keys, breakdown)),
                })

    def test_reorganization_does_not_fill_missing_values_or_derive_flow_from_stock(self):
        if self.entries[2024]["sha256"] != INITIAL_2024_SHA:
            return
        for code in range(22131, 22138):
            row = self.rows(str(code))[2024]
            self.assertIsNone(row["population"])
            self.assertEqual(row["movement"]["year"], 2023)
        self.assertEqual(self.rows("22137")[2024]["movement"]["totalChange"], -737)
        for code in range(22138, 22141):
            row = self.rows(str(code))[2024]
            self.assertIsNotNone(row["population"])
            self.assertIsNone(row["movement"])
        tochigi = self.rows("09203")
        if self.initial_archives:
            self.assertEqual(tochigi[2015]["population"] - tochigi[2014]["population"], 17522)
            self.assertEqual(tochigi[2015]["movement"]["totalChange"], -426)

    def test_tokyo_movement_sums_ward_values(self):
        wards = [self.rows(code) for code in registry.TOKYO_WARD_CODES]
        keys = registry.MOVEMENT_COUNTS + registry.MOVE_BREAKDOWN_COUNTS
        for year, row in self.rows("13100").items():
            with self.subTest(year=year):
                self.assertEqual(row["movement"], {
                    "year": year - 1,
                    **{key: sum(ward[year]["movement"][key] for ward in wards) for key in keys},
                })

    def test_current_stock_columns_and_reported_total_are_verified_in_the_original_2026_book(self):
        entry = self.entries[2026]
        rows = registry.xlsx_rows(registry.read_source(self.raw, entry, 2026), entry)
        total = rows[registry.check_headers(rows, entry, 2026)]
        if entry["sha256"] == INITIAL_2026_SHA:
            self.assertNotEqual(total[3] + total[4], total[5])
        self.assertEqual(self.rows("00000")[2026]["population"], total[5])
        rows[4] = (*rows[4][:9], "転入者数（国内）", *rows[4][10:])
        with self.assertRaisesRegex(ValueError, "population movement columns or calendar year"):
            registry.check_headers(rows, entry, 2026)
        rows[2] = (*rows[2][:3], "2025年", *rows[2][4:])
        with self.assertRaisesRegex(ValueError, "stock or prior-year"):
            registry.check_headers(rows, entry, 2026)

    def test_movement_requires_all_counts_and_checks_original_subtotals(self):
        entry = self.entries[2026]
        rows = registry.xlsx_rows(registry.read_source(self.raw, entry, 2026), entry)
        total = rows[registry.check_headers(rows, entry, 2026)]
        for column in (7, 8, 13, 14):
            with self.subTest(column=column):
                changed = (*total[:column], total[column] + 1, *total[column + 1:])
                with self.assertRaisesRegex(ValueError, "movement totals do not reconcile"):
                    registry.movement_counts(changed, 2026, "changed domestic or abroad count")
        with self.assertRaisesRegex(ValueError, "unexpected population movement count"):
            registry.movement_counts((*total[:7], "***", *total[8:]), 2026, "partially suppressed count")

    def test_incomplete_or_corrupted_original_is_rejected(self):
        entry = json.loads((self.raw / "manifest.json").read_bytes())["files"][0]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(ValueError, "Missing source workbook.*juki2014.xls"):
                registry.read_source(root, entry, 2014)
            (root / entry["file"]).write_bytes(b"x" * entry["size_bytes"])
            with self.assertRaisesRegex(ValueError, "size or SHA-256 differs"):
                registry.read_source(root, entry, 2014)


if __name__ == "__main__":
    unittest.main()
