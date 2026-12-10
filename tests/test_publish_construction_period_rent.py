from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import publish_construction_period_rent as rent
from publish_retail_rent import verify_flat


class ConstructionPeriodRentPublication(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest, cls.payloads = rent.build_release(rent.RAW)

    def test_publish_exact_geographies_with_both_survey_years(self):
        self.assertEqual(len(self.payloads), 69)
        self.assertEqual(set(self.payloads), rent.AREAS)
        self.assertNotIn("27144", self.payloads)
        self.assertNotIn("27127", self.payloads)
        self.assertNotIn("13101", self.payloads)
        for code, data in self.payloads.items():
            shard = json.loads(data)
            self.assertEqual(shard["areaCode"], code)
            self.assertEqual([row["year"] for row in shard["annual"]], [2018, 2023])
            self.assertEqual([len(row["periods"]) for row in shard["annual"]], [10, 10])
            self.assertEqual(sha256(data).hexdigest(), self.manifest["sha256"][code])
        self.assertEqual(json.loads(self.payloads["13100"])["annual"][0]["geographyType"], "special_ward_area")
        verify_flat(rent.DATA / "published" / rent.DATASET, self.manifest, self.payloads)

    def test_sakai_values_and_equal_ranges_use_original_cells(self):
        annual = json.loads(self.payloads["27140"])["annual"]
        for year, total, old_band, column, first_row in ((2018, 3218, 2668, "M", 474), (2023, 3486, 2536, "H", 472)):
            row = next(item for item in annual if item["year"] == year)
            self.assertEqual(row["overall"], {"yenPerMonthPerTatami": total, "sourceCell": f"{column}{first_row}"})
            self.assertIn({"periodCode": "04", "yenPerMonthPerTatami": old_band, "sourceCell": f"{column}{first_row + 3}"},
                          row["periods"])
        first, second = self.manifest["yearlyVerification"]
        self.assertEqual((first["tableNumber"], second["tableNumber"]), ("108-2", "107-2"))
        self.assertEqual((first["statInfId"], second["statInfId"]), ("000031865869", "000040210035"))
        common = {"1950年以前", "1951～1970年", "1971～1980年", "1981～1990年",
                  "2001～2005年", "2006～2010年", "2011～2015年"}
        for edition in (first, second):
            self.assertEqual({row["comparisonKey"] for row in edition["periods"] if "comparisonKey" in row}, common)
        self.assertIn({"periodCode": "11", "label": "2016～2018年9月"}, first["periods"])
        self.assertIn({"periodCode": "11", "label": "2021～2023年9月"}, second["periods"])

    def test_structures_extend_to_2013_without_adding_a_combined_value(self):
        self.assertEqual(self.manifest["years"], [2018, 2023])
        metadata = self.manifest["structureVerification"]
        self.assertEqual([row["year"] for row in metadata], [2013, 2018, 2023])
        self.assertFalse(any("archiveSource" in row for row in metadata))
        for code, expected in {
            "27140": ((2500, 3527, 2342, 2780), (2505, 3445, 2504, 2759), (2717, 3669, 2325, 2653)),
            "14100": ((4145, 4973, 3708, 4086), (3944, 4620, 3327, 3888), (4590, 5040, 3623, 4023)),
        }.items():
            actual = json.loads(self.payloads[code])["structureAnnual"]
            for index, edition in enumerate(actual):
                choices = metadata[index]["periods"]
                band = next(period for period in choices if period.get("comparisonKey") == "1971～1980年")
                period = next(value for value in edition["periods"] if value["periodCode"] == band["periodCode"])
                values = tuple(row[key]["yenPerMonthPerTatami"] for row in (edition["overall"], period)
                               for key in ("wooden", "nonWooden"))
                self.assertEqual(values, expected[index])
                self.assertEqual(set(edition["overall"]), {"wooden", "nonWooden"})
                self.assertEqual("verification" in edition, edition["year"] == 2013)
        variants = [set(row["comparisonKey"] for row in entry["periods"] if "comparisonKey" in row)
                    for entry in metadata]
        self.assertEqual(set.intersection(*variants),
                         {"1950年以前", "1971～1980年", "1981～1990年", "2001～2005年", "2006～2010年"})
        self.assertIn("1991～1995年", variants[0] & variants[1])
        self.assertNotIn("1991～2000年", variants[2])

    def test_2013_shard_uses_exact_archive_and_marks_missing_rents(self):
        national = json.loads(self.payloads["00000"])["structureAnnual"][0]
        sendai = json.loads(self.payloads["04100"])["structureAnnual"][0]
        sakai = json.loads(self.payloads["27140"])["structureAnnual"][0]
        self.assertEqual((national["verification"]["tableNumber"], national["verification"]["statInfId"]),
                         ("101", "000028504565"))
        self.assertEqual(national["periods"][3]["wooden"], {"sourceCell": "O108", "yenPerMonthPerTatami": 2158})
        self.assertEqual((sakai["verification"]["tableNumber"], sakai["verification"]["statInfId"]),
                         ("85", "000028111156"))
        self.assertEqual(sakai["periods"][3]["nonWooden"], {"sourceCell": "P120", "yenPerMonthPerTatami": 2780})
        self.assertEqual(sendai["verification"]["statInfId"], "000027243750")
        self.assertEqual(sendai["periods"][0]["nonWooden"],
                         {"sourceCell": "P79", "yenPerMonthPerTatami": None, "sourceSymbol": "-"})
        for data in self.payloads.values():
            series = json.loads(data)["structureAnnual"]
            self.assertEqual([edition["year"] for edition in series], [2013, 2018, 2023])
            self.assertTrue(all(len(edition["periods"]) == 10 for edition in series))

    def test_modified_2013_archive_is_rejected(self):
        with TemporaryDirectory() as temp:
            raw = Path(temp) / "raw"
            shutil.copytree(rent.RAW, raw)
            manifest = json.loads((raw / "2013/manifest.json").read_bytes())
            archive = raw / "2013" / manifest["archives"][0]["archive"]
            original = archive.read_bytes()
            archive.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
            with self.assertRaisesRegex(ValueError, "2013 source SHA-256 differs"):
                rent.build_release(raw)

    def test_zero_blank_and_source_marker_are_distinct(self):
        self.assertEqual(rent.observation(0, "H10"), {"sourceCell": "H10", "yenPerMonthPerTatami": 0})
        self.assertEqual(rent.observation(None, "H10"), {"sourceCell": "H10", "yenPerMonthPerTatami": None})
        self.assertEqual(rent.observation("-", "H10"), {"sourceCell": "H10", "yenPerMonthPerTatami": None, "sourceSymbol": "-"})

    def test_modified_workbook_and_wrong_title_with_updated_hash_are_rejected(self):
        with TemporaryDirectory() as temp:
            raw = Path(temp) / "raw"
            shutil.copytree(rent.RAW, raw)
            manifest_path = raw / "manifest.json"
            manifest = json.loads(manifest_path.read_bytes())
            entry = manifest["archives"][0]
            archive = raw / entry["archive"]
            prior = archive.read_bytes()
            archive.write_bytes(prior[:-1] + bytes([prior[-1] ^ 1]))
            with self.assertRaisesRegex(ValueError, "SHA-256 differs"):
                rent.build_release(raw)
            archive.write_bytes(prior)

            replacement = Path(temp) / "substitute.xlsx"
            with ZipFile(archive) as original, ZipFile(replacement, "w") as changed:
                for member in original.infolist():
                    data = original.read(member)
                    if member.filename == "xl/sharedStrings.xml":
                        title = entry["tableTitle"].encode()
                        self.assertIn(title, data)
                        data = data.replace(title, (entry["tableTitle"] + "（共益費・管理費含む）").encode())
                    changed.writestr(member, data)
            replacement.replace(archive)
            revised = archive.read_bytes()
            entry["archiveBytes"], entry["archiveSha256"] = len(revised), sha256(revised).hexdigest()
            manifest_path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "table without fees"):
                rent.build_release(raw)

            entry["statInfId"] = "000031865871"
            manifest_path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "unexpected e-Stat table"):
                rent.build_release(raw)


if __name__ == "__main__":
    unittest.main()
