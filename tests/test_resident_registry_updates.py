from datetime import date, timedelta
from html import escape
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_resident_registry_update as observer
import prepare_resident_registry_update as update
from publish_land_prices import package_area_release
from publish_retail_rent import json_bytes, write_flat
from source_update_errors import ManualReview, RetrySource
from source_update_pr import UpdateError, validate_paths


def listing_card(record, *, title=observer.TITLE, table=None, params=observer.QUERY):
    year, identifier = record["year"], record["statisticalTableId"]
    title_code = table or f"{year % 100:02d}-03"
    details = (observer.SURVEY, f"{observer.SURVEY}/調査の結果", f"調査年月{year}年",
               f"公開（更新）日{record['publishedOrUpdated']}", "EXCEL")
    fields = "".join(f'<li class="stat-resource_list-detail-item">{escape(field)}</li>' for field in details)
    link = escape("/stat-search/files?" + urlencode({**params, "stat_infid": identifier}))
    return (f'<article class="stat-resource_list-item-dataset"><span class="stat-separator">{title_code}</span>'
            f'<span class="stat-separator">{escape(title)}</span>{fields}'
            f'<a data-key="uid" data-value="{identifier}" href="{link}">詳細</a>'
            f'<a data-file_type="EXCEL" data-file_id="{record["fileId"]}" data-release_count="{record["releaseCount"]}" '
            f'href="/stat-search/file-download?statInfId={identifier}&amp;fileKind=0">Excel</a></article>')


def listing(*cards):
    return f'<span class="js-total_resource">{len(cards)}</span>' + "".join(cards)


class RegistrySourceUpdatesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = json.loads((observer.RAW / "manifest.json").read_bytes())
        cls.baseline = json.loads((observer.RAW / observer.OBSERVATION).read_bytes())
        cls.observed = {row["year"]: row for row in cls.baseline["files"]}
        cls.through = cls.raw["through"]

    def test_saved_listing_and_live_field_shapes_are_unambiguous(self):
        sample = self.baseline["files"][-1]
        older = {**sample, "year": 2013, "publishedOrUpdated": "2013-08-28", "statisticalTableId": "000022057229"}
        self.assertEqual(observer.parse_listing(listing(listing_card(older), listing_card(sample))), {self.through: sample})
        for card in (listing_card(sample, title=observer.TITLE.replace("総計", "外国人住民")),
                     listing_card(sample, table=f"{self.through % 100:02d}-01"),
                     listing_card(sample, params={**observer.QUERY, "tclass1": "000001039600"})):
            with self.subTest(card=card), self.assertRaises(ValueError):
                observer.parse_listing(listing(card))
        with self.assertRaisesRegex(ManualReview, "duplicate"):
            observer.parse_listing(listing(listing_card(sample), listing_card(sample)))

    def test_unchanged_has_no_downloads_and_next_year_and_old_correction_are_detected(self):
        before = observer.compare(self.raw, self.baseline, self.observed)
        self.assertEqual(before, observer.compare(self.raw, self.baseline, self.observed))
        self.assertFalse(before["changed"])
        with TemporaryDirectory() as temp:
            fetch = Mock()
            self.assertEqual(update.prepare(Path(temp), Path(temp) / "stage", before, fetch=fetch), [])
            fetch.assert_not_called()
        old = 2015
        next_year = self.through + 1
        corrected = {**self.observed[old], "releaseCount": self.observed[old]["releaseCount"] + 1}
        new = {"year": next_year, "publishedOrUpdated": f"{next_year}-07-31", "statisticalTableId": "000098765431",
               "fileId": "000088765431", "releaseCount": 1}
        updated = {**self.observed, old: corrected, next_year: new}
        self.assertEqual(observer.compare(self.raw, self.baseline, updated)["candidates"], [corrected, new])
        with self.assertRaisesRegex(ManualReview, "missing"):
            observer.compare(self.raw, self.baseline, {year: row for year, row in updated.items() if year != old})
        with self.assertRaisesRegex(ManualReview, "unsupported"):
            observer.compare(self.raw, self.baseline, {**updated, next_year + 1: new})

    def test_reverted_editions_hold_but_new_table_with_newer_date_can_restart_release_count(self):
        year = 2025
        retained = self.observed[year]
        previous_date = date.fromisoformat(retained["publishedOrUpdated"])
        earlier = (previous_date - timedelta(days=1)).isoformat()
        later = (previous_date + timedelta(days=1)).isoformat()
        new_id = "000098765431"
        for change in (
            {"releaseCount": 1},
            {"releaseCount": 1, "publishedOrUpdated": later},
            {"publishedOrUpdated": earlier},
            {"publishedOrUpdated": earlier, "statisticalTableId": new_id},
            {"releaseCount": 1, "statisticalTableId": new_id},
        ):
            with self.subTest(change=change), self.assertRaisesRegex(ManualReview, "revert a reviewed revision"):
                observer.compare(self.raw, self.baseline, {**self.observed, year: {**retained, **change}})
        replacement = {**retained, "publishedOrUpdated": later, "statisticalTableId": new_id, "releaseCount": 1}
        plan = observer.compare(self.raw, self.baseline, {**self.observed, year: replacement})
        self.assertEqual(plan["candidates"], [replacement])

    def test_metadata_only_correction_keeps_original_and_repeated_run_has_no_candidate(self):
        year = self.through - 1
        changed = {**self.observed, year: {**self.observed[year], "releaseCount": self.observed[year]["releaseCount"] + 1}}
        plan = observer.compare(self.raw, self.baseline, changed)
        previous = next(entry for entry in self.raw["files"] if entry["reference_date"] == f"{year}-01-01")
        data = (observer.RAW / previous["file"]).read_bytes()
        with TemporaryDirectory() as temp:
            repo = Path(temp)
            source = repo / update.RAW
            source.mkdir(parents=True)
            for entry in self.raw["files"]:
                (source / entry["file"]).hardlink_to(observer.RAW / entry["file"])
            (source / "manifest.json").write_bytes(json_bytes(self.raw))
            (source / observer.OBSERVATION).write_bytes(json_bytes(self.baseline))
            fetch = Mock(return_value=(previous["upstream_filename"], data))
            stage = repo / "stage"
            self.assertEqual(update.prepare(repo, stage, plan, observe=lambda: changed, fetch=fetch),
                             [update.RAW / observer.OBSERVATION])
            fetch.assert_called_once_with(changed[year])
            self.assertEqual((source / previous["file"]).read_bytes(), data)
            (source / observer.OBSERVATION).write_bytes((stage / update.RAW / observer.OBSERVATION).read_bytes())
            self.assertFalse(observer.check(source, observe=lambda: changed)["changed"])
            different = {**changed, year: {**changed[year], "releaseCount": changed[year]["releaseCount"] + 1}}
            with self.assertRaises(RetrySource):
                update.prepare(repo, repo / "bad-stage", plan, observe=lambda: different, fetch=fetch)
            self.assertEqual(fetch.call_count, 1)

    def test_real_original_layouts_and_wrong_reference_year(self):
        for year in (2014, self.through):
            with self.subTest(year=year):
                candidate = self.observed[year]
                entry = next(row for row in self.raw["files"] if row["reference_date"] == f"{year}-01-01")
                data = (observer.RAW / entry["file"]).read_bytes()
                args = (entry["upstream_filename"], data, entry, Path(entry["file"]).suffix[1:])
                prepared = update.inspect_workbook(candidate, *args)
                self.assertTrue(all(entry[key] == value for key, value in prepared.items()))
                with self.assertRaisesRegex(ValueError, "January 1 stock table title"):
                    update.inspect_workbook({**candidate, "year": year + 1}, *args)

    def test_previous_geography_and_missing_fields_are_guarded(self):
        catalog = b'{"areas":[]}\n'
        from hashlib import sha256

        index = {"catalog": {"path": "catalog.json", "sha256": sha256(catalog).hexdigest()}}
        row = {"year": 2026, "population": 3, "households": 2, "movement": {"year": 2025}}
        old = {"27144": {"areaCode": "27144", "annual": [row]}}
        with TemporaryDirectory() as directory:
            repo = Path(directory)
            write_flat(repo / update.PUBLISHED, *package_area_release(index, old), catalog=catalog)
            for replacement in ({}, {"27144": {"annual": []}},
                                {"27144": {"annual": [{**row, "movement": None}]}}):
                with self.subTest(replacement=replacement), self.assertRaisesRegex(ManualReview, "disappeared"):
                    update.stage_outputs(repo, repo / "stage", (*package_area_release(index, replacement), catalog))

    def test_update_paths_exclude_other_sources_and_arbitrary_files(self):
        valid = b":100644 100644 abc def M\0data/published/resident-registry/catalog.json\0"
        with patch("source_update_pr.git", return_value=valid):
            self.assertEqual(len(validate_paths("resident-registry", "base", "tree")), 1)
            with self.assertRaises(UpdateError):
                validate_paths("station-passengers", "base", "tree")
        invalid = b":100644 100644 abc def M\0data/raw/resident-registry/wrong.xlsx\0"
        with patch("source_update_pr.git", return_value=invalid), self.assertRaises(UpdateError):
            validate_paths("resident-registry", "base", "tree")
