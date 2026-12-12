import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_census_rental_tenure as tenure
from publish_retail_rent import json_bytes


TABLE_ID = "000040528016"
ENTRY = {
    "prefecture_code": "27",
    "prefecture_name": "大阪府",
    "statistical_table_id": TABLE_ID,
    "catalog_url": f"{tenure.ESTAT}files?stat_infid={TABLE_ID}",
    "source_url": f"{tenure.ESTAT}file-download?statInfId={TABLE_ID}&fileKind=1",
    "catalog_release_or_updated_date": "2026-12-01",
    "file": "2025-27.csv",
}
ROWS = [
    ["-", "1", "-", "-", "900", "350", "", "", ""],
    ["0010", "2", "町", "-", "0", "-", "", "", ""],
    ["0020", "3", "町", "-", "25", "12", "合算地域あり", "", "002001;002002"],
    ["002001", "4", "町", "一丁目", "X", "X", "秘匿地域", "0020", ""],
    ["002002", "4", "町", "二丁目", "X", "X", "秘匿地域", "0020", ""],
    ["002003", "4", "", "三丁目", "X", "X", "", "", ""],
]


def table(rows=ROWS, heading=tenure.TABLE_HEADING):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerows([
        ["1", tenure.REPORT_HEADING, *([""] * 20)],
        ["2", heading, *([""] * 20)],
        ["3", *([""] * 11), *(["一般世帯数"] * 10)],
        ["4", *tenure.SOURCE_COLUMNS],
    ])
    writer.writerows(
        [line, "27127", code, level, flag, merged_into, includes, "大阪府", "大阪市", "大阪市北区",
         town, aza, "999", housed, "700", "400", "150", renters, "50", "25", "49", "-"]
        for line, (code, level, town, aza, housed, renters, flag, merged_into, includes) in enumerate(rows, 5)
    )
    return output.getvalue().encode("cp932")


class CensusRentalTenurePublicationTest(unittest.TestCase):
    def test_retains_published_levels_symbols_and_merge_fields(self):
        area = tenure.read_areas(table(), ENTRY)["27127"]
        self.assertEqual(area, {
            "areaCode": "27127", "areaName": "大阪市北区", "statisticalTableId": TABLE_ID, "rows": [
                ["-", 1, "-", "-", 900, 350, "", "", ""],
                ["0010", 2, "町", "-", 0, "-", "", "", ""],
                ["0020", 3, "町", "-", 25, 12, "合算地域あり", "", "002001;002002"],
                ["002001", 4, "町", "一丁目", "X", "X", "秘匿地域", "0020", ""],
                ["002002", 4, "町", "二丁目", "X", "X", "秘匿地域", "0020", ""],
                ["002003", 4, "", "三丁目", "X", "X", "", "", ""],
            ],
        })

    def test_rejects_wrong_table_duplicate_codes_and_missing_parents(self):
        for raw, message in (
            (table(heading="第7-2表"), "headings"),
            (table([*ROWS, ROWS[-1]]), "duplicate source town code"),
            (table([*ROWS[:2], *ROWS[3:]]), "no level 3"),
            (table([["-", "1", "-", "-", "4", "5", "", "", ""]]), "exceed"),
            (table([["-", "1", "-", "-", "Y", "X", "", "", ""]]), "unrecognized count"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                tenure.read_areas(raw, ENTRY)

    def test_verifies_retained_and_published_bytes_and_versions(self):
        source = table()
        entry = {**ENTRY, "size_bytes": len(source), "sha256": sha256(source).hexdigest()}
        manifest = {
            "dataset": tenure.DATASET, "reference_date": tenure.AS_OF, "table_number": tenure.TABLE,
            "table_title": tenure.TITLE, "encoding": "cp932", "source": "https://www.stat.go.jp/",
            "source_catalog": tenure.ESTAT, "terms": tenure.TERMS, "credit": "集計", "archives": [entry],
        }
        with TemporaryDirectory() as temporary, patch.object(tenure, "PREFECTURES", {"27"}):
            raw = Path(temporary)
            source_path = raw / entry["file"]
            source_path.write_bytes(source)
            (raw / "manifest.json").write_bytes(json_bytes(manifest))
            published, payloads = tenure.build_release(raw)
            version_index = {key: value for key, value in published.items() if key not in ("version", "areas")}
            self.assertEqual(published["version"], sha256(json_bytes(version_index)).hexdigest())
            self.assertEqual(published["areas"]["27127"], f"versions/{published['version']}/27127.json")
            self.assertEqual(published["sha256"]["27127"], sha256(payloads["27127"]).hexdigest())
            self.assertEqual(published["archives"]["27"]["source"], entry["catalog_url"])
            self.assertEqual(published["sourceSymbols"], {"-": 1, "X": 6})
            target = raw / "published"
            tenure.write_flat(target, published, payloads)
            self.assertEqual(json.loads((target / "current.json").read_bytes())["version"], published["version"])
            (target / "areas/27127.json").write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "Published file differs"):
                tenure.verify_flat(target, published, payloads)
            source_path.write_bytes(source[:-1] + b"x")
            with self.assertRaisesRegex(ValueError, "size or SHA-256 differs"):
                tenure.build_release(raw)
