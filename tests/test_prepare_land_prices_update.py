import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile
from unittest.mock import patch
from urllib.error import HTTPError

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import prepare_land_prices_update as update


class PrepareLandPricesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = update.REPO / update.RAW
        cls.entry = update.read_json(cls.raw / "manifest.json")["archives"][-1]
        cls.candidate = {
            **cls.entry,
            "archive_group": "current",
            "catalog_url": cls.entry["data_dictionary_url"],
            "last_modified": None,
            "etag": None,
        }

    def test_download_classifies_revision_drift_and_transient_http(self):
        candidate = self.candidate
        for expected, response, status in (
            (update.RetrySource, HTTPError(candidate["source_url"], 503, "unavailable", {}, None), None),
            (update.ManualReview, io.BytesIO(), 206),
            (update.RetrySource, io.BytesIO(), 200),
        ):
            with (self.subTest(expected=expected, status=status),
                  tempfile.TemporaryDirectory() as directory,
                  patch.object(update, "build_opener") as opener):
                if status:
                    response.status = status
                    response.headers = {"Content-Length": "1"}
                    opener.return_value.open.return_value = response
                else:
                    opener.return_value.open.side_effect = response
                with self.assertRaises(expected):
                    update.download(candidate, Path(directory) / "update.zip")

    def test_preparation_rejects_invalid_local_plan_as_operational_failure(self):
        with (tempfile.TemporaryDirectory() as directory,
              patch.object(update, "git", return_value=b""),
              contextlib.redirect_stderr(io.StringIO())):
            patch_path = Path(directory) / "update.patch"
            plan = Path(directory) / "plan.json"
            plan.write_text("{}", encoding="utf-8")
            with (patch.object(sys, "argv", ["prepare_land_prices_update.py", "--patch", str(patch_path),
                                             "--plan", str(plan)]),
                  self.assertRaises(SystemExit) as result):
                update.main()
            self.assertEqual(result.exception.code, 1)
            self.assertFalse(patch_path.exists())

    def test_official_current_zip_has_consistent_national_dbf_and_geojson(self):
        stem, group = update.candidate_location(self.candidate)
        checked, sites = update.inspect_zip(self.raw / self.entry["file"], self.candidate, stem, self.entry,
                                            group == "current")
        self.assertEqual(checked["sha256"], self.entry["sha256"])
        self.assertEqual(checked["metadata_date"], self.entry["metadata_date"])
        self.assertEqual(len(sites), self.entry["point_count"])

    def test_missing_zip_is_restored_even_when_download_matches_pinned_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            stage = Path(temp) / "stage"
            repo = Path(temp) / "repo"
            (stage / update.RAW).mkdir(parents=True)
            original = self.raw / self.entry["file"]
            manifests = {"current": {self.entry["year"]: self.entry}}

            def download_pinned(_, path):
                path.hardlink_to(original)

            stem, group = update.candidate_location(self.candidate)
            with patch.object(update, "REPO", repo), patch.object(update, "download", download_pinned):
                changed = update.archive_candidate(stage, self.candidate, manifests, stem, group, self.entry)
            relative = update.RAW / self.entry["file"]
            self.assertIsNone(changed)  # the restored input must never become a patch output
            self.assertEqual(update.sha256(stage / relative), self.entry["sha256"])

    def test_missing_previous_zip_blocks_adoption_of_a_different_edition(self):
        content = b"replacement"
        candidate = {**self.candidate, "size_bytes": len(content)}
        stem, group = update.candidate_location(candidate)
        with tempfile.TemporaryDirectory() as temp:
            stage = Path(temp)
            with patch.object(update, "REPO", stage / "empty-repo"), patch.object(
                update, "download", side_effect=lambda _, path: path.write_bytes(content)
            ), self.assertRaisesRegex(ValueError, "restore the previous archive"):
                update.archive_candidate(stage, candidate, {}, stem, group, self.entry)

    def test_plan_checksum_covers_all_candidates(self):
        candidates = [self.candidate]
        revision = hashlib.sha256(json.dumps(candidates, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        plan = {"candidates": candidates, "changed": True, "latest_year": self.entry["year"], "revision": revision}
        update.validate_plan(plan)
        altered = {**plan, "candidates": [{**self.candidate, "size_bytes": 1}]}
        with self.assertRaisesRegex(ValueError, "revision checksum"):
            update.validate_plan(altered)

    def test_new_catalog_requires_verifiable_license_and_updates_attribution(self):
        manifest = update.read_json(self.raw / "manifest.json")
        with self.assertRaisesRegex(ValueError, "catalog license"):
            update.verify_catalog_license(manifest, self.candidate, self.entry["year"])
        candidate = {
            **self.candidate,
            "catalog_license": {
                "name": manifest["license"]["name"],
                "url": manifest["license"]["url"],
                "dataset_terms_url": self.candidate["catalog_url"],
                "source_terms": "2019年（平成31年）以降：オープンデータ（CC_BY_4.0）",
            },
        }
        manifest["catalog_url"] = manifest["catalog_url"].replace(str(self.entry["year"]), "2025")
        manifest["license"]["attribution"] = f"出典：{manifest['catalog_url']}"
        update.verify_catalog_license(manifest, candidate, self.entry["year"])
        update.update_attribution(manifest, candidate)
        self.assertEqual(manifest["catalog_url"], candidate["catalog_url"])
        self.assertEqual(manifest["license"]["dataset_terms_url"], candidate["catalog_url"])
        self.assertIn(candidate["catalog_url"], manifest["license"]["attribution"])

    def test_rejects_external_urls_and_archive_member_paths(self):
        with self.assertRaisesRegex(ValueError, "unexpected nationwide"):
            update.candidate_location({**self.candidate, "source_url": "https://example.invalid/L01.zip"})
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / self.entry["file"]
            with ZipFile(path, "w") as archive:
                for name in ("../bad.xml", "L01-26.dbf", "L01-26.shp", "L01-26.shx", "L01-26.xml"):
                    archive.writestr(name, b"contents")
            with ZipFile(path) as archive, self.assertRaisesRegex(ValueError, "unexpected ZIP member path"):
                update.zip_layout(archive, "L01-26", self.entry, recent=True)


if __name__ == "__main__":
    unittest.main()
