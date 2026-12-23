from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import update_prefecture_land_price_survey as update
from check_land_prices_update import OfficialPage
from source_update_errors import ManualReview, RetrySource


def announcement(year, *, matching=True, edition_format="JPGIS2.1"):
    return (f"<tr><td>{year}/09/16</td><td><a href='{update.catalog_url(year if matching else year - 1)}'>"
            f"都道府県地価調査データ（{year}年版）＜{edition_format}＞の提供を開始しました。</a></td></tr>")


def announcements(*rows):
    return OfficialPage("<table>" + "".join(rows) + "</table>")


def catalog(year, *, terms="オープンデータ（CC_BY_4.0）", spec=update.latest.SPECIFICATION):
    return SimpleNamespace(rows=[["このデータの使用許諾条件", terms]],
                           links=[update.archive_url(year), update.latest.TERMS, spec])


def status(code, tag):
    headers = Message()
    if tag:
        headers["ETag"] = tag
    return HTTPError(update.archive_url(2026), code, "status", headers, BytesIO())


class PrefectureLandPriceSurveyUpdates(unittest.TestCase):
    def setUp(self):
        self.repo = update.REPO
        self.current, self.history = update.read_state(self.repo)
        self.year = self.current["year"]
        self.by_year = {entry["year"]: entry for entry in self.history["sources"]}

    def listing(self, source):
        if source == update.NEWS:
            return announcements(announcement(self.year))
        if source == update.CORRECTIONS:
            return SimpleNamespace(rows=[
                ["2026.11.30", "都道府県地価調査", "L01-26_GML.zip", "誤ったファイル名"],
                ["2025.01.09", "都道府県地価調査", "L02-24_GML.zip", "全国の一部を修正"],
            ])
        return catalog(int(source[-9:-5]))

    def candidate(self, year, *, body=None, tag='"a-new-strong-etag"'):
        entry = self.by_year[year]
        return {"archiveEtag": tag, "archiveBytes": len(body) if body is not None else entry["archiveBytes"],
                "archiveLastModified": entry["archiveLastModified"]}

    def test_unchanged_archive_uses_a_conditional_head_with_verified_etag(self):
        retained = self.by_year[self.year]
        tag = retained["archiveEtag"]
        with patch.object(update, "request_zip", side_effect=status(304, tag)) as request:
            self.assertIsNone(update.probe_zip(self.year, retained))
            request.assert_called_once_with(self.year, "HEAD", **{"If-None-Match": tag})
        for invalid in (None, 'W/' + tag, '"another"'):
            with self.subTest(validator=invalid), patch.object(update, "request_zip", side_effect=status(304, invalid)):
                with self.assertRaises(ManualReview):
                    update.probe_zip(self.year, retained)

    def test_only_strong_http_validators_are_accepted_and_412_is_retryable(self):
        headers = Message()
        headers["Content-Type"] = "application/zip"
        headers["Content-Length"] = "20000"
        headers["Last-Modified"] = "Mon, 30 Nov 2026 05:51:48 GMT"
        response = SimpleNamespace(status=200, headers=headers)
        for tag in (None, 'W/"weak"'):
            if tag:
                headers["ETag"] = tag
            with self.assertRaises(ManualReview):
                update.archive_headers(response, self.year)
        with patch.object(update, "request_zip", side_effect=status(412, None)):
            with self.assertRaises(RetrySource):
                update.download_zip(self.year, self.candidate(self.year))

    def test_unmodified_checks_cover_all_retained_editions_without_catalog_get(self):
        probed = set()
        def probe(year, previous):
            self.assertEqual(previous, self.by_year[year])
            probed.add(year)
        def fetch_page(source):
            self.assertEqual(source, update.NEWS)
            return announcements(announcement(self.year))
        plan = update.check(self.repo, fetch_page=fetch_page, probe=probe)
        self.assertEqual(probed, self.by_year.keys())
        self.assertFalse(plan["changed"])
        self.assertEqual(plan["candidates"], [])

    def test_a_history_timeout_raises_retry_and_cannot_become_a_partial_plan(self):
        oldest = min(self.by_year)
        def probe(year, previous):
            if year == oldest:
                raise TimeoutError("mock L02 archive timed out")
            return self.candidate(year) if year == self.year else None
        with self.assertRaisesRegex(RetrySource, "timed out"):
            update.check(self.repo, fetch_page=self.listing, probe=probe)

    def test_new_year_requires_both_official_links_terms_and_known_specification(self):
        following = self.year + 1
        def plan(page):
            return update.check(self.repo, fetch_page=lambda source: announcements(announcement(following))
                                if source == update.NEWS else page,
                                probe=lambda year, prior: self.candidate(self.year) if prior is None else None)
        self.assertEqual(plan(catalog(following))["candidates"][0]["year"], following)
        for bad in (catalog(following, terms="無断転載禁止"), catalog(following, spec=update.latest.SPECIFICATION.replace("5_0", "6_0")),
                    SimpleNamespace(rows=catalog(following).rows, links=[update.archive_url(self.year)])):
            with self.assertRaises(ManualReview):
                plan(bad)
        with self.assertRaises(ManualReview):
            update.next_announced_year(announcements(announcement(following, matching=False)), self.year)
        unsupported = announcements(announcement(following, edition_format="JPGIS3.0"), announcement(self.year))
        with self.assertRaisesRegex(ManualReview, "no supported L02 announcement"):
            update.next_announced_year(unsupported, self.year)
        with patch.object(update, "read_json", return_value={"files": []}):
            with self.assertRaisesRegex(ManualReview, "resident registry"):
                update.new_latest_manifest(self.repo, self.current, {"year": following}, {}, {})

    def test_catch_up_selects_one_official_edition_and_rejects_a_gap(self):
        following = self.year + 1
        later = following + 1
        page = announcements(announcement(later), announcement(following))
        catalogs = []
        probes = []

        def listing(url):
            if url == update.NEWS:
                return page
            catalogs.append(url)
            return catalog(following)

        def probe(year, previous):
            probes.append(year)
            return self.candidate(self.year) if previous is None else None

        plan = update.check(self.repo, fetch_page=listing, probe=probe)
        self.assertEqual([item["year"] for item in plan["candidates"]], [following])
        self.assertEqual(catalogs, [update.catalog_url(following)])
        self.assertEqual(set(probes), self.by_year.keys() | {following})
        self.assertEqual(update.next_announced_year(page, following), later)
        for incomplete in (announcements(announcement(later)),
                           announcements(announcement(later, matching=False), announcement(following, matching=False))):
            with self.assertRaises(ManualReview):
                update.next_announced_year(incomplete, self.year)

    def original_zip(self, year):
        row = self.by_year[year]
        return (self.repo / update.RAW / row["asOf"] / row["file"]).read_bytes()

    def test_a_validator_rotation_without_byte_changes_only_updates_the_retained_pointer(self):
        year = self.year
        plan = update.check(self.repo, fetch_page=self.listing,
                            probe=lambda y, prior: self.candidate(y) if y == year else None)
        with TemporaryDirectory(dir=self.repo.parent) as temp:
            stage = Path(temp)

            def fetch_page(url):
                if url == update.CORRECTIONS:
                    raise TimeoutError("mock correction notices timeout")
                return self.listing(url)

            paths = update.prepare(self.repo, stage, plan, fetch_page=fetch_page,
                                   fetch_zip=lambda y, _: self.original_zip(y))
            self.assertEqual(paths, [update.HISTORY])
            staged = json.loads((stage / update.HISTORY).read_bytes())["sources"][-1]
            self.assertEqual(staged["archiveSha256"], self.current["archiveSha256"])
            self.assertEqual(staged["archiveEtag"], plan["candidates"][0]["archiveEtag"])
            self.assertFalse((stage / update.LATEST).exists())

    def test_both_publishers_reuse_the_same_changed_zip_and_keep_old_archives(self):
        # Repackage two retained official files locally to exercise a changed archive hash.
        changed = {}
        for year in (2024, self.year):
            stream = BytesIO(self.original_zip(year))
            with ZipFile(stream, "a") as archive:
                archive.comment = b"test-only archive comment"
            changed[year] = stream.getvalue()
        plan = update.check(self.repo, fetch_page=self.listing,
                            probe=lambda year, prior: self.candidate(year, body=changed[year]) if year in changed else None)
        downloaded = []
        def fetch_zip(year, entry):
            downloaded.append(year)
            return changed[year]
        with TemporaryDirectory(dir=self.repo.parent) as temp:
            stage = Path(temp)
            outputs = update.prepare(self.repo, stage, plan, fetch_page=self.listing, fetch_zip=fetch_zip)
            self.assertEqual(downloaded, list(changed))
            self.assertIn(update.LATEST, outputs)
            for dataset in (update.latest.DATASET, update.history.DATASET):
                self.assertIn(Path("data/published") / dataset / "current.json", outputs)
            latest_published = stage / "data/published" / update.latest.DATASET
            published_manifest = json.loads((latest_published / "current.json").read_bytes())
            self.assertEqual(published_manifest["sites"]["coordinateReferenceSystem"], "JGD2011")
            shard = json.loads((latest_published / "areas" / "01000.json").read_bytes())
            self.assertEqual(shard["rows"].keys(), shard["sites"].keys())
            staged = {entry["year"]: entry for entry in json.loads((stage / update.HISTORY).read_bytes())["sources"]}
            for year in changed:
                old = self.by_year[year]
                prior = update.RAW / old["asOf"] / old["file"]
                self.assertTrue((stage / prior).is_file())
                self.assertNotIn(prior, outputs)
                candidate = staged[year]
                self.assertNotEqual(candidate["archiveSha256"], old["archiveSha256"])
                staged_zip = update.RAW / candidate["asOf"] / candidate["file"]
                self.assertEqual((stage / staged_zip).read_bytes(), changed[year])
                self.assertNotIn(staged_zip, outputs)
                self.assertFalse(any(p.suffix == ".zip" for p in outputs))
            self.assertEqual(json.loads((stage / update.LATEST).read_bytes())["archiveSha256"],
                             staged[self.year]["archiveSha256"])
            self.assertEqual(staged[2024]["correctionNotice"]["date"],
                             max("2025-01-09", self.by_year[2024].get("correctionNotice", {}).get("date", "")))
            self.assertEqual(staged[self.year].get("correctionNotice"), self.by_year[self.year].get("correctionNotice"))
