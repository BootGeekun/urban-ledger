import json
import shutil
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import check_land_prices_update as check


def page(*rows):
    return check.OfficialPage("<table>" + "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows
    ) + "</table>")


def announcement(year):
    return (f"{year}/03/18", f"地価公示データ（{year}年版）＜JPGIS2.1＞の提供を開始しました。")


def notice(published, dataset, filename):
    return (published, dataset, filename, "誤りを修正しました。")


def catalog(year, previous=(), terms="2019年（平成31年）以降：オープンデータ（CC_BY_4.0）"):
    filename = f"L01-{year % 100:02d}_GML.zip"
    link = check.archive_url(filename).removeprefix(check.BASE.rstrip("/"))
    directory, _, name = link.rpartition("/")
    return check.OfficialPage(
        f'<a onclick="javascript:DownLd(\'20MB\',\'{name}\',\'{directory}//{name}\',this);"></a>'
        + "".join(f'<a href="{check.catalog_url(y)}">詳細</a>' for y in previous)
        + f"<tr><th>このデータの使用許諾条件</th><td>{terms}</td></tr>"
    )


METADATA = {
    "size_bytes": 100,
    "last_modified": "Wed, 18 Mar 2026 01:00:00 GMT",
    "etag": '"1-test"',
}


class LandPricesCheckTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raw = Path(tmp.name)
        (self.raw / "historical").mkdir()
        self.historical = self.entry(2021)
        self.current = self.entry(2026)
        self.write_manifests()
        self.pages = {
            check.NEWS: page(*(announcement(y) for y in range(2022, 2027))),
            check.CORRECTIONS: page(notice("2026.11.30", "都道府県地価調査", "L01-26_GML.zip")),
        }
        pages_mock = patch.object(check, "read_page", side_effect=self.pages.__getitem__)
        self.read_page = pages_mock.start()
        self.addCleanup(pages_mock.stop)
        probe_mock = patch.object(check, "probe_archive", return_value=METADATA)
        self.probe = probe_mock.start()
        self.addCleanup(probe_mock.stop)

    def entry(self, year):
        filename = f"L01-{year % 100:02d}_GML.zip"
        return {"year": year, "file": filename, "source_url": check.archive_url(filename),
                "retrieved_on": "2026-12-08", "size_bytes": 100}

    def write_manifests(self):
        current = [self.entry(y) for y in range(2022, 2026)] + [self.current]
        historical = [self.entry(y) for y in range(2007, 2021)] + [self.historical]
        for directory, entries in ((self.raw, current), (self.raw / "historical", historical)):
            (directory / "manifest.json").write_text(json.dumps({"archives": entries}))
            for entry in entries:
                (directory / entry["file"]).touch()

    def test_sparse_checkout_without_zip_does_not_trigger_twenty_downloads(self):
        root = self.raw / "isolated"
        raw = root / "data/raw/land-prices"
        (raw / "historical").mkdir(parents=True)
        actual = Path(check.__file__).resolve().parents[1]
        shutil.copytree(actual / "data/archive", root / "data/archive")
        for subset in ("manifest.json", "historical/manifest.json"):
            shutil.copyfile(actual / "data/raw/land-prices" / subset, raw / subset)
        self.assertFalse(list(raw.rglob("*.zip")))
        latest = max(r["year"] for r in json.loads((raw / "manifest.json").read_bytes())["archives"])
        self.pages[check.NEWS] = page(*(announcement(y) for y in range(2022, latest+1)))
        self.assertFalse(check.check(raw)["changed"])
        self.probe.assert_not_called()
        self.pages[check.CORRECTIONS] = page(notice("2099.01.01", "地価公示", "L01-23_GML.zip"))
        self.assertEqual([r["year"] for r in check.check(raw)["candidates"]], [2023])
        self.probe.assert_called_once_with(check.archive_url("L01-23_GML.zip"))

    def test_unchanged_ignores_l02_notice_even_with_l01_filename(self):
        result = check.check(self.raw)
        self.assertFalse(result["changed"])
        self.assertEqual(result["latest_year"], 2026)
        self.assertEqual(self.read_page.call_count, 2)
        self.probe.assert_not_called()

    def test_imported_notices_are_not_repeated(self):
        self.pages[check.CORRECTIONS] = page(
            notice("2027.06.01", "地価公示", "L01-21_GML.zip<br>L01-26_GML.zip"),
        )
        result = check.check(self.raw)
        self.assertTrue(result["changed"])
        self.assertEqual(result["revision"], check.check(self.raw)["revision"])
        self.assertEqual(
            [(entry["year"], entry["archive_group"]) for entry in result["candidates"]],
            [(2021, "historical"), (2026, "current")],
        )
        for entry, accepted in zip((self.historical, self.current), result["candidates"]):
            entry.update(official_revision=accepted["official_revision"], source_http=METADATA)
        self.write_manifests()
        self.probe.reset_mock()
        self.assertFalse(check.check(self.raw)["changed"])
        self.probe.assert_not_called()

    def test_new_release_and_missed_intermediate_year(self):
        self.pages[check.NEWS] = page(announcement(2028), announcement(2026))
        self.pages[check.catalog_url(2027)] = catalog(2027)
        self.pages[check.catalog_url(2028)] = catalog(2028, previous=(2027,))
        result = check.check(self.raw)
        self.assertTrue(result["changed"])
        self.assertEqual(result["latest_year"], 2028)
        candidates = result["candidates"]
        self.assertEqual([entry["year"] for entry in candidates], [2027, 2028])
        self.assertEqual(candidates[0]["source_url"], check.archive_url("L01-27_GML.zip"))
        self.assertEqual(candidates[1]["published_on"], "2028-03-18")
        self.assertEqual(candidates[1]["catalog_license"]["dataset_terms_url"], check.catalog_url(2028))

    def test_new_release_requires_current_catalog_license(self):
        self.pages[check.NEWS] = page(announcement(2027))
        self.pages[check.catalog_url(2027)] = catalog(2027, terms="商用可")
        with self.assertRaisesRegex(ValueError, "Cannot verify CC BY 4.0"):
            check.check(self.raw)
        self.probe.assert_not_called()

    def test_missing_local_zip_is_planned_even_without_notice(self):
        (self.raw / self.current["file"]).unlink()
        result = check.check(self.raw)
        self.assertEqual([item["year"] for item in result["candidates"]], [2026])

    def test_sparse_checkout_zip_is_not_reported_missing(self):
        def git(*args):
            run(["git", *args], cwd=self.raw.parent, check=True, capture_output=True)

        # Use the raw directory as a subtree, as in the production checkout.
        with TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self.raw.rename(repo / "raw")
            self.raw = repo / "raw"
            git("init", "-q")
            git("add", "raw")
            archive = self.raw / "historical" / self.historical["file"]
            git("update-index", "--skip-worktree", archive.relative_to(repo).as_posix())
            archive.unlink()
            self.assertFalse(check.check(self.raw)["changed"])
            self.probe.assert_not_called()

            git("update-index", "--no-skip-worktree", archive.relative_to(repo).as_posix())
            candidate, = check.check(self.raw)["candidates"]
            self.assertEqual(candidate["year"], 2021)

    def test_earliest_missing_year_uses_grouped_catalog(self):
        path = self.raw / "historical/manifest.json"
        manifest = json.loads(path.read_text())
        del manifest["archives"][0]
        path.write_text(json.dumps(manifest))
        self.pages[check.catalog_url(2026)] = catalog(2026, previous=(2013,))
        self.pages[check.catalog_url(2013)] = catalog(2007)
        candidate, = check.check(self.raw)["candidates"]
        self.assertEqual((candidate["year"], candidate["archive_group"]), (2007, "historical"))
        self.assertEqual(candidate["catalog_url"], check.catalog_url(2013))

    def test_probe_failure_is_an_error(self):
        self.pages[check.CORRECTIONS] = page(notice("2027.06.01", "地価公示", "L01-26_GML.zip"))
        self.probe.side_effect = HTTPError(self.current["source_url"], 503, "Unavailable", {}, None)
        with self.assertRaises(HTTPError):
            check.check(self.raw)

    def test_invalid_corrections_page_is_an_error(self):
        self.pages[check.CORRECTIONS] = page()
        with self.assertRaisesRegex(ValueError, "corrections table"):
            check.check(self.raw)


if __name__ == "__main__":
    unittest.main()
