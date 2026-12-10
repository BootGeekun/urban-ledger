from datetime import date, timedelta
from io import BytesIO
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_resident_ages_update as observer
import check_resident_registry_update as registry
import prepare_resident_ages_update as update
from source_update_errors import ManualReview, RetrySource
from source_update_pr import UpdateError, validate_paths
from test_resident_registry_updates import listing, listing_card


class ResidentAgesUpdatesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads((observer.RAW / "manifest.json").read_bytes())
        cls.baseline = json.loads((observer.RAW / observer.OBSERVATION).read_bytes())
        cls.observed = {row["year"]: row for row in cls.baseline["files"]}
        cls.through = cls.manifest["through"]

    def compare(self, observed):
        return observer.compare(self.manifest, self.baseline, observed)

    def test_watch_only_the_age_listing_and_skip_unchanged_originals(self):
        ordered = sorted(self.observed.values(), key=lambda row: row["year"], reverse=True)
        page = listing(*(listing_card(row, title=observer.TITLE, table=f"{row['year'] % 100:02d}-04") for row in ordered))
        with patch.object(registry, "read_page", return_value=page) as read:
            plan = observer.check()
            read.assert_called_once_with(1, url=observer.LISTING_URL)
        self.assertIn("%22", observer.LISTING_URL)
        self.assertFalse(plan["changed"])
        with TemporaryDirectory() as temp:
            fetch = Mock()
            self.assertEqual(update.prepare(Path(temp), Path(temp) / "stage", plan, fetch=fetch), [])
            fetch.assert_not_called()
        row = self.observed[self.through]
        for card in (listing_card(row), listing_card(row, title=observer.TITLE),
                     listing_card(row, title=observer.TITLE, table=f"{row['year'] % 100:02d}-03")):
            with self.assertRaises(ManualReview):
                observer.parse_listing(listing(card))

    def test_detect_each_revision_independently_and_limit_new_years(self):
        row = self.observed[self.through]
        for fields in ({"releaseCount": row["releaseCount"] + 1},
                       {"publishedOrUpdated": (date.fromisoformat(row["publishedOrUpdated"]) + timedelta(days=1)).isoformat()},
                       {"fileId": "000099123456"}, {"statisticalTableId": "000099654321"}):
            with self.subTest(fields=fields):
                changed = {**row, **fields}
                self.assertEqual(self.compare({**self.observed, self.through: changed})["candidates"], [changed])
        year = self.through + 1
        new = {"year": year, "publishedOrUpdated": f"{year}-07-31", "statisticalTableId": "000098765431",
               "fileId": "000088765431", "releaseCount": 1}
        page = listing(listing_card(new, title=observer.TITLE, table=f"{year % 100:02d}-04"))
        self.assertEqual(observer.parse_listing(page, today=date(year, 8, 1)), {year: new})
        self.assertEqual(self.compare({**self.observed, year: new})["candidates"], [new])
        with self.assertRaisesRegex(ManualReview, "unsupported"):
            self.compare({**self.observed, year + 1: {**new, "year": year + 1}})
        with self.assertRaisesRegex(ManualReview, "missing"):
            self.compare({year: row for year, row in self.observed.items() if year != self.through})

    def test_file_id_change_uses_one_workbook_and_preserves_identical_bytes(self):
        row = self.observed[self.through]
        corrected = {**row, "fileId": "000099123456"}
        observed = {**self.observed, self.through: corrected}
        plan = self.compare(observed)
        prior = self.manifest["files"][-1]
        data = (observer.RAW / prior["file"]).read_bytes()
        with TemporaryDirectory() as temp:
            repo = Path(temp)
            raw = repo / update.RAW
            raw.mkdir(parents=True)
            for name in ["manifest.json", observer.OBSERVATION, *(entry["file"] for entry in self.manifest["files"])]:
                (raw / name).hardlink_to(observer.RAW / name)
            fetch = Mock(return_value=(prior["file"], data))
            observe = Mock(return_value=observed)
            self.assertEqual(update.prepare(repo, repo / "stage", plan, observe=observe, fetch=fetch),
                             [update.RAW / observer.OBSERVATION])
            fetch.assert_called_once_with(corrected)
            self.assertEqual(observe.call_count, 2)
            self.assertEqual((raw / prior["file"]).read_bytes(), data)
            self.assertFalse((repo / "stage" / update.RAW / "revisions").exists())
            observe = Mock(side_effect=[observed, self.observed])
            with self.assertRaisesRegex(RetrySource, "changed during collection"):
                update.prepare(repo, repo / "interrupted", plan, observe=observe, fetch=fetch)

    def test_corrected_workbook_and_next_year_are_staged_for_review(self):
        # 2026 is retained data. Derive both proposed files locally to test the update path.
        year = self.through
        prior = self.manifest["files"][-1]
        original = (observer.RAW / prior["file"]).read_bytes()
        current_title = f"令和{year - 2018}年1月1日".encode()
        next_title = f"令和{year - 2017}年1月1日".encode()
        self.assertGreater(year, 2020)

        def changed_excel(*, next_year=False):
            buffer = BytesIO()
            with ZipFile(BytesIO(original)) as archive, ZipFile(buffer, "w", ZIP_DEFLATED) as result:
                for name in archive.namelist():
                    content = archive.read(name)
                    if next_year and name == "xl/sharedStrings.xml":
                        self.assertIn(current_title, content)
                        content = content.replace(current_title, next_title, 1)
                    if not next_year and name == "xl/worksheets/sheet1.xml":
                        first_age = re.compile(rb'(<c r="F4"[^>]*><v>)([0-9]+)(</v>)')
                        content, changed = first_age.subn(lambda match: match[1] + str(int(match[2]) + 1).encode()
                                                         + match[3], content)
                        self.assertEqual(changed, 1)
                    result.writestr(name, content)
            return buffer.getvalue()

        corrected_bytes = changed_excel()
        next_bytes = changed_excel(next_year=True)
        row = self.observed[year]
        corrected = {**row, "fileId": "000099999998", "releaseCount": row["releaseCount"] + 1}
        new = {"year": year + 1, "publishedOrUpdated": f"{year + 1}-07-31", "statisticalTableId": "000099999999",
               "fileId": "000099999999", "releaseCount": 1}
        observed = {**self.observed, year: corrected, year + 1: new}
        plan = self.compare(observed)
        with TemporaryDirectory() as temp:
            repo = Path(temp)
            raw = repo / update.RAW
            raw.mkdir(parents=True)
            for name in ["manifest.json", observer.OBSERVATION, *(entry["file"] for entry in self.manifest["files"])]:
                (raw / name).hardlink_to(observer.RAW / name)
            (repo / update.PUBLISHED).parent.mkdir(parents=True)
            (repo / update.PUBLISHED).symlink_to(observer.RAW.parents[1] / "published" / observer.DATASET,
                                                target_is_directory=True)
            fetch = Mock(side_effect=[(prior["file"], corrected_bytes), (f"age-{year + 1}.xlsx", next_bytes)])
            stage = repo / "stage"
            paths = update.prepare(repo, stage, plan, observe=lambda: observed, fetch=fetch)
            self.assertEqual([call.args[0] for call in fetch.call_args_list], [corrected, new])
            archive = update.RAW / "revisions" / str(year) / prior["sha256"]
            self.assertIn(archive / prior["file"], paths)
            self.assertEqual((stage / archive / prior["file"]).read_bytes(), original)
            self.assertEqual((raw / prior["file"]).read_bytes(), original)
            self.assertIn(update.RAW / f"age-{year + 1}.xlsx", paths)
            self.assertTrue(all(path.is_relative_to(update.RAW) or path.is_relative_to(update.PUBLISHED) for path in paths))
            published = stage / update.PUBLISHED
            self.assertEqual(json.loads((published / "current.json").read_bytes())["years"][-1], year + 1)
            national = json.loads((published / "areas/00000.json").read_bytes())["annual"]
            self.assertEqual(national[-2]["age0To14"], national[-1]["age0To14"] + 1)

    def test_only_age_inputs_outputs_and_new_archive_files_can_change(self):
        def changed(path, old=b"100644", new=b"100644"):
            diff = b":" + old + b" " + new + b" a b M\0" + path.encode() + b"\0"
            return patch("source_update_pr.git", return_value=diff)

        original = "data/raw/resident-ages/age-2026.xlsx"
        archive = "data/raw/resident-ages/revisions/2026/" + "a" * 64 + "/age-2026.xlsx"
        for path, old in ((original, b"100644"), (archive, b"000000"),
                          ("data/published/resident-ages/areas/14103.json", b"100644")):
            with changed(path, old), self.subTest(path=path):
                self.assertEqual(validate_paths("resident-ages", "base", "tree"), [path])
        for path, new in (("data/raw/resident-registry/manifest.json", b"100644"),
                          ("data/published/resident-ages/areas/14103.json", b"000000"),
                          (archive, b"100644")):
            with changed(path, new=new), self.subTest(path=path), self.assertRaises(UpdateError):
                validate_paths("resident-ages", "base", "tree")
