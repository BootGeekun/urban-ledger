import csv
from datetime import datetime, timezone
import gzip
import json
import os
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import annual_appraisal_roads as annual
import fetch_appraisal_roads as fetch
from ingest_land_prices import POINT_COLUMNS, sha256
import publish_appraisal_roads as appraisal
import prepare_land_prices_update as land_update
from source_update_errors import LocalUpdateError, ManualReview, PublicationPending, RetrySource


PREFECTURES = sorted(appraisal.PREFECTURES)
NEXT = appraisal.INITIAL_THROUGH + 1
TEST_KEY = "credential-for-test-938173"


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def api_report(year, pref):
    return {
        "価格時点": str(year), fetch.CITY + "県コード": pref, fetch.CITY + "市区町村コード": "001",
        "標準地番号 用途区分": "住宅地", "標準地番号 連番": "1", "標準地番号 地域名": "標準地",
        fetch.LOCATION + "所在地番": "町１丁目２番３", fetch.LOCATION + "仮換地番号": "",
        "標準地 地積 地積": "150", fetch.ROAD + "方位": "西", fetch.ROAD + "道路種別": "市道",
        fetch.ROAD + "道路幅員": "5.5", "標準地 法令上の規制等 用途地域": "住居地域",
        "路線価 年": str(year - 1), "路線価 相続税路線価": "135000", "路線価 倍率": "0", "路線価 倍率種別": "",
        "対象外": "unpublished-report-text",
    }


def write_dbf_zip(path, year, *, point_number="001"):
    fields = (1, 2, 3, 7, 8)
    records = [(pref + "001", "000", point_number, str(year), "200000") for pref in PREFECTURES]
    widths = tuple(map(len, records[0]))
    header = bytearray(32)
    header[0] = 3
    struct.pack_into("<IHH", header, 4, len(records), 33 + 32 * len(fields), 1 + sum(widths))
    for number, width in zip(fields, widths):
        descriptor = bytearray(32)
        descriptor[:7] = f"L01_{number:03d}".encode()
        descriptor[11] = ord("C")
        descriptor[16] = width
        header += descriptor
    with ZipFile(path, "w") as archive:
        archive.writestr("L01.dbf", header + b"\r" + b"".join((" " + "".join(row)).encode() for row in records))


class AnnualAppraisalRoads(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.stage = self.root / "stage"
        self.write_adopted_land(appraisal.INITIAL_THROUGH)
        cached = self.root / "cache"
        cached.mkdir()
        for year in range(appraisal.FIRST_YEAR, NEXT):
            for pref in PREFECTURES:
                self.save_report(cached / f"{pref}-{year}-00.json.gz", year, pref, "00", None)
            fetch.collect(year, cached, False, self.repo / annual.RAW / str(year), land=self.points)
        self.old_index, self.old_payloads = appraisal.build_release(
            self.repo / annual.RAW, self.points, self.repo / annual.LAND_RAW / "manifest.json",
        )
        annual.write_flat(self.repo / annual.PUBLISHED, self.old_index, self.old_payloads)

    def write_adopted_land(self, through, *, next_point="001"):
        land = self.repo / annual.LAND_RAW
        land.mkdir(parents=True, exist_ok=True)
        self.points = self.repo / annual.LAND_DERIVED / "points.csv"
        self.points.parent.mkdir(parents=True, exist_ok=True)
        entries, verified = [], []
        with self.points.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, POINT_COLUMNS)
            writer.writeheader()
            for year in range(appraisal.FIRST_YEAR, through + 1):
                filename = f"L01-{year % 100:02d}_GML.zip"
                path = land / filename
                write_dbf_zip(path, year, point_number=next_point if year == NEXT else "001")
                digest = sha256(path)
                entries.append({"year": year, "file": filename, "sha256": digest, "size_bytes": path.stat().st_size,
                                "point_count": len(PREFECTURES), "data_dictionary_url": appraisal.land_dictionary_url(year)})
                verified.append({"year": year, "input_zip": filename, "input_zip_sha256": digest,
                                 "point_count": len(PREFECTURES)})
                for pref in PREFECTURES:
                    area = pref + "001"
                    writer.writerow({"year": year, "municipality_code": area, "use_code": "000", "point_number": "001",
                                     "price_yen_per_m2": "200000", "selection_status_code": "1",
                                     "selected_previous_year": "1", "previous_municipality_code": area if year > 2023 else "",
                                     "previous_use_code": "000", "previous_point_number": "001",
                                     "previous_price_yen_per_m2": "200000"})
        manifest = land / "manifest.json"
        write_json(manifest, {"dataset_code": "L01", "archives": entries})
        write_json(self.points.parent / "manifest.json", {"source_manifest_sha256": sha256(manifest),
                   "yearly_verification": verified, "outputs": {"points.csv": {"sha256": sha256(self.points)}}})

    @staticmethod
    def save_report(path, year, pref, division, key, *, count=2):
        raw = json.dumps({"status": "OK", "data": [api_report(year, pref)] * count}).encode()
        path.write_bytes(gzip.compress(raw))
        timestamp = datetime(year, 4, 1, tzinfo=timezone.utc).timestamp()
        os.utime(path, (timestamp, timestamp))

    def test_check_uses_only_metadata_and_picks_the_first_missing_edition(self):
        with patch.object(fetch, "download") as download:
            self.assertIsNone(annual.check(self.repo))
            self.write_adopted_land(NEXT + 1)
            expected_digest = sha256(self.points)
            self.points.unlink()
            candidate = annual.check(self.repo)
            self.assertEqual(candidate["year"], NEXT)
            self.assertEqual(candidate["landPointsSha256"], expected_digest)
            self.assertEqual(candidate["appraisalVersion"], self.old_index["version"])
            self.assertEqual(json.loads(json.dumps(candidate)), candidate)
            download.assert_not_called()
        (self.repo / annual.RAW / str(NEXT)).mkdir()
        with self.assertRaisesRegex(ManualReview, "missing from the published index"):
            annual.check(self.repo)

    def test_prepare_extends_history_with_one_complete_new_edition(self):
        self.write_adopted_land(NEXT + 1)
        candidate = annual.check(self.repo)
        with (patch.dict(os.environ, {"REINFOLIB_API_KEY": TEST_KEY}), patch.object(fetch, "sleep") as sleep,
              patch.object(fetch, "save_response", side_effect=self.save_report) as save):
            annual.prepare(self.repo, self.stage, candidate)
        self.assertEqual(save.call_count, len(PREFECTURES))
        self.assertEqual(sleep.call_count, save.call_count)
        self.assertTrue(all(call.args[1] == NEXT for call in save.call_args_list))
        original, staged = self.repo / annual.RAW, self.stage / annual.RAW
        self.assertEqual(appraisal.report_years(staged), list(range(appraisal.FIRST_YEAR, NEXT + 1)))
        self.assertEqual(appraisal.report_years(original), list(range(appraisal.FIRST_YEAR, NEXT)))
        for path in original.glob("*/*"):
            self.assertEqual((staged / path.relative_to(original)).read_bytes(), path.read_bytes())
        published = self.stage / annual.PUBLISHED
        index, payloads = appraisal.build_release(staged, self.points, self.repo / annual.LAND_RAW / "manifest.json")
        annual.verify_flat(published, index, payloads)
        self.assertEqual(index["through"], NEXT - 1)
        self.assertEqual(index["yearlyVerification"][:-1], self.old_index["yearlyVerification"])
        self.assertEqual(index["yearlyVerification"][-1]["siteCount"], len(PREFECTURES))
        for area, raw in payloads.items():
            old = json.loads(self.old_payloads[area])["sites"][0]["annual"]
            series = json.loads(raw)["sites"][0]["annual"]
            self.assertEqual(series[:-1], old)
            self.assertEqual(series[-1]["landYenPerM2"], 200000)
        for path in self.stage.rglob("*"):
            if path.is_file():
                data = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
                self.assertNotIn(TEST_KEY.encode(), data)
                self.assertNotIn(b"unpublished-report-text", data)

    def test_land_correction_republishes_only_the_affected_appraisal_without_an_api_call(self):
        (self.stage / annual.LAND_RAW).mkdir(parents=True)
        (self.stage / annual.LAND_DERIVED).mkdir(parents=True)
        manifest = annual.LAND_RAW / "manifest.json"
        (self.stage / manifest).write_bytes((self.repo / manifest).read_bytes())
        with self.points.open() as f:
            rows = list(csv.DictReader(f))
        rows[-1]["previous_price_yen_per_m2"] = "201000"
        revised = rows[-1]["municipality_code"]
        with (self.stage / annual.LAND_DERIVED / "points.csv").open("w", newline="") as f:
            writer = csv.DictWriter(f, POINT_COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
        with patch.object(land_update, "REPO", self.repo), patch.object(fetch, "download") as download:
            self.assertEqual(land_update.stage_appraisal_correction(self.stage, [NEXT]), [])
            paths = land_update.stage_appraisal_correction(self.stage, [NEXT - 1])
            download.assert_not_called()
        area = annual.PUBLISHED / f"areas/{revised}.json"
        self.assertEqual(set(paths), {annual.PUBLISHED / "current.json", area})
        series = json.loads((self.stage / area).read_bytes())["sites"][0]["annual"]
        self.assertEqual(series[-1]["landYenPerM2"], 201000)
        self.assertEqual((self.repo / area).read_bytes(), self.old_payloads[revised])

    def test_prepare_distinguishes_missing_edition_and_partial_availability(self):
        self.write_adopted_land(NEXT)
        candidate = annual.check(self.repo)

        def unavailable(path, year, pref, division, key):
            raise HTTPError("fixture", 404, TEST_KEY, {}, None)

        def partial(path, year, pref, division, key):
            if pref == PREFECTURES[0]:
                self.save_report(path, year, pref, division, key)
            else:
                unavailable(path, year, pref, division, key)

        for upstream, message, calls in ((unavailable, "publication unconfirmed", 1),
                                         (partial, "partially available", 2)):
            with self.subTest(message=message), patch.dict(os.environ, {"REINFOLIB_API_KEY": TEST_KEY}):
                with patch.object(fetch, "save_response", side_effect=upstream) as save, patch.object(fetch, "sleep"):
                    with self.assertRaisesRegex(PublicationPending, message) as failed:
                        annual.prepare(self.repo, self.stage, candidate)
                self.assertNotIn(TEST_KEY, str(failed.exception))
                self.assertEqual(save.call_count, calls)
                self.assertEqual(list(self.stage.iterdir()), [])

    def test_prepare_rejects_stale_plans_missing_keys_and_mismatched_land(self):
        self.write_adopted_land(NEXT, next_point="002")
        candidate = annual.check(self.repo)
        with patch.object(fetch, "download") as download:
            with self.assertRaisesRegex(RetrySource, "changed after"):
                annual.prepare(self.repo, self.stage, {**candidate, "landArchiveSha256": "0" * 64})
            with patch.dict(os.environ, {"REINFOLIB_API_KEY": ""}):
                with self.assertRaisesRegex(LocalUpdateError, "REINFOLIB_API_KEY"):
                    annual.prepare(self.repo, self.stage, candidate)
            with patch.dict(os.environ, {"REINFOLIB_API_KEY": TEST_KEY}):
                with self.assertRaisesRegex(ManualReview, "point inventory differs"):
                    annual.prepare(self.repo, self.stage, candidate)
            download.assert_not_called()
        self.assertFalse(self.stage.exists())
