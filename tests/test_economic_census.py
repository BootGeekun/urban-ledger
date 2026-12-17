from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from lxml import etree


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import publish_economic_census as census


class EconomicCensusTest(unittest.TestCase):
    def test_count_keeps_original_markers_blank_and_numeric_zero(self):
        for value in (0, 1, "-", "－", "X", "．．．", "…", None):
            with self.subTest(value=value):
                self.assertIs(census.count(value), value)
        for value in (True, -1, 1.5, "0", "missing"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                census.count(value)

    def test_area_identity_uses_original_codes_and_classes(self):
        self.assertEqual(census.area_identity("0", "01101_札幌市中央区"), ("01101", ("0", "札幌市中央区")))
        self.assertEqual(census.area_identity("a", "40000_福岡県"), ("40000", ("a", "福岡県")))
        for kind, region in (("2", "40000_福岡県"), ("a", "40131_福岡市東区"), ("0", "48001_誤植"), ("d", "40131_福岡市東区")):
            with self.subTest(kind=kind, region=region), self.assertRaises(ValueError):
                census.area_identity(kind, region)

    def test_xlsx_cells_preserve_numeric_and_shared_string_values(self):
        row = etree.fromstring(
            f'<row xmlns="{census.XLSX_NS[1:-1]}" r="12">'
            '<c r="A12" t="s"><v>0</v></c><c r="B12"><v>0</v></c><c r="C12"/></row>'
        )
        positions = census.column_positions(range(3))
        self.assertEqual(census.read_cells(12, row, ["X"], positions, 3), ["X", 0, None])
        row[1].set("r", "C12")
        with self.assertRaisesRegex(ValueError, "Unexpected cell location"):
            census.read_cells(12, row, ["X"], positions, 3)

    def test_industry_columns_require_every_major_class_and_exact_units(self):
        headers = {6: {}, 7: {}, 8: {}, 9: {"A9": "地域識別コード", "B9": "地域区分"}}
        codes = (census.TOTAL, *census.MAJOR_INDUSTRIES, *(f"{index:03d}" for index in range(749)))
        for index, code in enumerate(codes, 2):
            column = census.column_name(index)
            headers[6][f"{column}6"] = "AS_全産業" if code == "AS" else f"{code}_模擬業種"
            headers[7][f"{column}7"] = "事業所数"
            headers[8][f"{column}8"] = "事業所"
        labels, positions = census.industry_columns(headers, census.ESTABLISHMENTS)
        self.assertEqual(tuple(labels), census.MAJOR_INDUSTRIES)
        self.assertEqual(len(positions), 22)
        headers[8]["C8"] = "人"
        with self.assertRaisesRegex(ValueError, "unit"):
            census.industry_columns(headers, census.ESTABLISHMENTS)

    def test_reconciliation_keeps_broader_count_and_does_not_infer_hidden_values(self):
        codes = census.PREFECTURE_AREAS | {census.NATIONAL, "40131"}
        summaries, establishments, employees = {}, {}, {}
        for code in codes:
            number = 47 if code == census.NATIONAL else 1
            identity = ("0" if code == "40131" else "a", code)
            summaries[code] = identity, (number * 2, number, number * 3)
            establishments[code] = identity, number, ["-"] * 19
            employees[code] = identity, number * 3, ["X"] * 19
        area = census.reconcile(summaries, establishments, employees)["40131"]
        self.assertEqual(area["establishments"], 1)
        self.assertEqual(area["establishmentsIncludingUnknownBusiness"], 2)
        self.assertEqual(area["industries"]["A"], {"establishments": "-", "employees": "X"})
        identity, _, industries = employees["40131"]
        employees["40131"] = identity, 4, industries
        with self.assertRaisesRegex(ValueError, "total differs"):
            census.reconcile(summaries, establishments, employees)

    def test_published_verification_rejects_changed_or_extra_shards(self):
        files = {"prefectures/40.json": b"area", "current.json": b"catalog"}
        with TemporaryDirectory() as name:
            target = Path(name)
            census.write_release(target, files)
            census.verify_release(target, files)
            shard = target / "prefectures" / "40.json"
            shard.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "Published file differs"):
                census.verify_release(target, files)
            census.write_release(target, files)
            (shard.parent / "41.json").touch()
            with self.assertRaisesRegex(ValueError, "prefecture files differ"):
                census.verify_release(target, files)

    def test_retained_index_and_sample_shard_are_verifiable(self):
        published = ROOT / "data" / "published" / census.DATASET
        index = json.loads((published / "current.json").read_bytes())
        self.assertEqual(index.pop("version"), sha256(census.json_bytes(index)).hexdigest())
        self.assertEqual(index["referenceDate"], "2021-06-01")
        self.assertEqual(tuple(index["prefectures"]), census.PREFECTURES)
        self.assertEqual(sum(item["areaCount"] for item in index["prefectures"].values()) + 1, 1966)
        self.assertEqual(index["national"]["establishments"], 5288891)
        self.assertEqual(index["national"]["employees"], 62427908)
        descriptor = index["prefectures"]["40"]
        payload = (published / descriptor["path"]).read_bytes()
        self.assertEqual((descriptor["bytes"], descriptor["sha256"]), (len(payload), sha256(payload).hexdigest()))
        areas = json.loads(payload)["areas"]
        self.assertIn("40000", areas)
        row = areas["40131"]
        self.assertEqual((row["establishments"], row["employees"], row["establishmentsIncludingUnknownBusiness"]),
                         (9490, 129861, 10914))
        self.assertEqual(row["industries"]["I"], {"establishments": 2651, "employees": 29304})
        self.assertEqual(set(row["industries"]), set(census.MAJOR_INDUSTRIES))


    def test_tokyo_special_ward_area_keeps_boundary_undetermined_region(self):
        published = ROOT / "data" / "published" / census.DATASET
        index = json.loads((published / "current.json").read_bytes())
        self.assertIn("境界未定地域", index["areaTypes"]["0"])
        areas = json.loads((published / index["prefectures"]["13"]["path"]).read_bytes())["areas"]
        combined = areas["13100"]
        unresolved = areas["13199"]
        self.assertEqual((combined["areaName"], combined["areaTypeCode"]), ("特別区部", "1"))
        self.assertEqual((unresolved["areaName"], unresolved["areaTypeCode"]), ("境界未定地域", "0"))
        wards = [areas[f"131{number:02d}"] for number in range(1, 24)]
        for field, ward_total, boundary_count, expected in (
            ("establishments", 508264, 458, 508722),
            ("employees", 8480484, 12625, 8493109),
        ):
            with self.subTest(field=field):
                self.assertEqual(sum(row[field] for row in wards), ward_total)
                self.assertEqual(unresolved[field], boundary_count)
                self.assertEqual(combined[field], expected)
                self.assertEqual(ward_total + boundary_count, combined[field])


if __name__ == "__main__":
    unittest.main()
