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
import publish_census_small_areas as census


ENTRY = {
    "prefecture_code": "27",
    "prefecture_name": "大阪府",
    "statistical_table_id": "000040527992",
    "catalog_url": "https://www.e-stat.go.jp/stat-search/files?stat_infid=000040527992",
    "source_url": "https://www.e-stat.go.jp/stat-search/file-download?statInfId=000040527992&fileKind=1",
    "file": "2025-27.csv",
}


def table(rows, heading=census.TABLE_HEADING):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerows([
        ["1", census.REPORT_HEADING, *([""] * 11)],
        ["2", heading, *([""] * 11)],
        ["3", *([""] * 8), "人口", "人口", "人口", "世帯数"],
        ["4", *census.SOURCE_COLUMNS],
    ])
    writer.writerows([n, "27127", code, level, "大阪府", "大阪市", "大阪市北区", town, aza,
                     population, "91", "90", households]
                     for n, (code, level, town, aza, population, households) in enumerate(rows, 5))
    return output.getvalue().encode("cp932")


ROWS = [
    ("-", "1", "-", "-", "100", "72"),
    ("0010", "2", "町", "-", "0", "-"),
    ("0020", "3", "別の町", "-", "12", "8"),
    ("002001", "4", "別の町", "同名", "-", "0"),
    ("002002", "4", "別の町", "同名", "12", "8"),
    ("002003", "4", "", "字", "5", "4"),
]


class OfficialResponse(io.BytesIO):
    status = 200

    def geturl(self):
        return ENTRY["source_url"]


class CensusSmallAreaPublicationTest(unittest.TestCase):
    def test_validates_raw_revision_metadata_while_retaining_legacy_publication_support(self):
        table_id = "000040527784"
        osaka = {**ENTRY, "catalog_release_or_updated_date": "2026-12-01", "size_bytes": 10, "sha256": "0" * 64}
        kanagawa = {**osaka, "prefecture_code": "14", "prefecture_name": "神奈川県", "statistical_table_id": table_id,
                    "catalog_url": osaka["catalog_url"].replace(osaka["statistical_table_id"], table_id),
                    "source_url": osaka["source_url"].replace(osaka["statistical_table_id"], table_id), "file": "2025-14.csv"}
        manifest = {"dataset": census.DATASET, "reference_date": census.AS_OF, "table_number": census.TABLE,
                    "table_title": census.TITLE, "encoding": "cp932"}
        with TemporaryDirectory() as temp, patch.object(census, "PREFECTURES", {"14", "27"}):
            raw = Path(temp)
            path = raw / "manifest.json"
            def read(entries):
                path.write_text(json.dumps({**manifest, "archives": entries}), encoding="utf-8")
                return census.read_manifest(raw)["archives"]

            self.assertEqual(read([osaka, kanagawa]), [osaka, kanagawa])
            current = {**osaka, "catalog_file_id": "000011034454", "catalog_release_count": 1}
            self.assertEqual(read([current, kanagawa]), [current, kanagawa])
            for invalid in (
                {**osaka, "catalog_file_id": "000011034454"},
                {**current, "catalog_file_id": "11034454"},
                {**current, "catalog_release_count": True},
                {**current, "catalog_release_count": 0},
            ):
                with self.assertRaisesRegex(ValueError, "download revision metadata"):
                    read([invalid, kanagawa])
            with self.assertRaisesRegex(ValueError, "duplicate e-Stat download revision metadata"):
                read([current, {**kanagawa, "catalog_file_id": current["catalog_file_id"], "catalog_release_count": 1}])

    def test_retains_only_official_counts_and_uses_codes_for_same_named_places(self):
        area = census.read_areas(table(ROWS), ENTRY)["27127"]
        self.assertEqual(area["asOf"], "2025-10-01")
        self.assertEqual(area["source"], ENTRY["catalog_url"])
        self.assertEqual(area["statisticalTableId"], ENTRY["statistical_table_id"])
        self.assertEqual(area["rows"][0]["population"], 100)
        self.assertEqual(area["rows"][1]["population"], 0)
        self.assertEqual(area["rows"][1]["households"], "-")
        self.assertEqual(area["rows"][3], {
            "townCode": "002001", "level": 4, "townName": "別の町", "azaName": "同名", "population": "-", "households": 0,
        })
        self.assertEqual(area["rows"][4]["townCode"], "002002")
        self.assertEqual(area["rows"][4]["azaName"], area["rows"][3]["azaName"])
        self.assertEqual(area["rows"][5]["townName"], "")

    def test_rejects_wrong_table_duplicate_codes_and_missing_parent(self):
        with self.assertRaisesRegex(ValueError, "headings"):
            census.read_areas(table(ROWS, heading="第2表"), ENTRY)
        with self.assertRaisesRegex(ValueError, "duplicated"):
            census.read_areas(table([*ROWS, ROWS[-1]]), ENTRY)
        with self.assertRaisesRegex(ValueError, "level 4 has no level 3"):
            census.read_areas(table([*ROWS[:2], *ROWS[3:]]), ENTRY)
        with self.assertRaisesRegex(ValueError, "unrecognized count"):
            census.read_areas(table([(*ROWS[0][:4], "X", "9")]), ENTRY)

    def test_detects_changed_remote_bytes_without_updating_retained_file(self):
        old = table(ROWS)
        new = table([(*ROWS[0][:4], "101", "72"), *ROWS[1:]])
        entry = {**ENTRY, "size_bytes": len(old), "sha256": sha256(old).hexdigest()}
        with TemporaryDirectory() as temp:
            raw = Path(temp)
            (raw / entry["file"]).write_bytes(old)
            with patch.object(census, "read_manifest", return_value={"archives": [entry]}):
                with patch.object(census, "urlopen", return_value=OfficialResponse(old)):
                    self.assertEqual(census.check_sources(raw, "27"), 1)
                with patch.object(census, "urlopen", return_value=OfficialResponse(new)):
                    with self.assertRaisesRegex(ValueError, "Official CSV bytes changed"):
                        census.check_sources(raw, "27")
                self.assertEqual((raw / entry["file"]).read_bytes(), old)

    def test_rejects_worker_oversize_json(self):
        with self.assertRaisesRegex(ValueError, "512 KiB limit exceeded"):
            census.verify_worker_sizes({}, {"27127": b"0" * (census.MAX_WORKER_BYTES + 1)})
