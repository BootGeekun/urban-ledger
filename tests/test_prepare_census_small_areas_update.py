import csv
from contextlib import chdir, redirect_stdout
from datetime import date
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_census_small_areas_catalog import check_catalog
import prepare_census_small_areas_update as update
import publish_census_small_areas as census
from publish_retail_rent import write_flat
from source_update_errors import ManualReview, RetrySource
from source_update_pr import UpdateError, git, patch_tree, sha
from test_check_census_small_areas_catalog import KANAGAWA, OSAKA, card
from test_source_update_pr import FakeGitHub
from table_policy_fixture import append_receipts
from land_sources import ROOT
import table_updates


def table(entry, population=20, households=12, *, town="町名", total=None):
    output = io.StringIO()
    writer = csv.writer(output)
    code = entry["prefecture_code"] + "101"
    name = entry["prefecture_name"]
    writer.writerows([
        [1, census.REPORT_HEADING, *[""] * 11],
        [2, census.TABLE_HEADING, *[""] * 11],
        [3, *[""] * 8, "人口", "人口", "人口", "世帯数"],
        [4, *census.SOURCE_COLUMNS],
        [5, code, "-", 1, name, "-", "市区名", "-", "-", total or population, "-", "-", households],
        [6, code, "1000", 3, name, "-", "市区名", town, "-", population, "-", "-", households],
        [7, code, "100001", 4, name, "-", "市区名", town, "字名", population, "-", "-", households],
    ])
    return output.getvalue().encode("cp932")


def listing(osaka_count=1, *, prefectures=(KANAGAWA, OSAKA), reverse=False, osaka_table=None):
    cards = [card(entry, release_count=osaka_count, stat_id=osaka_table) if entry == OSAKA else card(entry)
             for entry in prefectures]
    if reverse:
        cards.reverse()
    html = f'<span class="js-total_resource">{len(cards)}</span>' + "".join(cards)
    return lambda entries: check_catalog(entries, fetch=lambda _, **kwargs: html, today=date(2026, 12, 10))


class CensusRevisionWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory()))
        self.repo = self.temp / "checkout"
        self.raw = self.repo / update.ARCHIVE
        self.raw.mkdir(parents=True)
        self.public = self.repo / update.PUBLIC
        self.public.mkdir(parents=True)
        self.enterContext(chdir(self.repo))
        self.enterContext(patch.object(census, "PREFECTURES", {"14", "27"}))
        archives = []
        for listing_entry in (KANAGAWA, OSAKA):
            entry = dict(listing_entry)
            data = table(entry)
            code, stat_id = entry["prefecture_code"], entry["statistical_table_id"]
            filename = f"2025-{code}.csv"
            (self.raw / filename).write_bytes(data)
            archives.append(dict(entry, file=filename, size_bytes=len(data), sha256=sha256(data).hexdigest(),
                                 catalog_url=f"{census.ESTAT}files?stat_infid={stat_id}",
                                 source_url=f"{census.ESTAT}file-download?statInfId={stat_id}&fileKind=1"))
        self.manifest = self.raw / "manifest.json"
        self.manifest.write_text(json.dumps({
            "dataset": census.DATASET, "reference_date": census.AS_OF, "table_number": census.TABLE,
            "table_title": census.TITLE, "encoding": "cp932", "source": "test", "terms": "test",
            "credit": "test", "archives": archives,
        }, ensure_ascii=False), encoding="utf-8")
        self.original_release = census.build_release(self.raw)
        write_flat(self.public, *self.original_release)
        git("init", "-b", "main")
        git("config", "user.name", "Reviewer")
        git("config", "user.email", "reviewer@example.invalid")
        git("add", ".")
        git("commit", "-m", "Base")
        self.base = sha(git("rev-parse", "HEAD"))
        self.patch = self.temp / "update.patch"

    def prepare(self, data, *, observe=None, plan=None):
        observe = observe or listing(2)
        plan = plan or update.check(self.raw, observe=observe)
        fetch = Mock(return_value=data)
        update.make_patch(self.repo, plan, self.patch, prepare_source=update.prepare, observe=observe, fetch=fetch)
        self.assertFalse(git("status", "--porcelain"))
        return fetch

    def test_unchanged_listing_uses_one_get_and_keeps_no_patch(self):
        observe = Mock(side_effect=listing(reverse=True))
        plan = update.check(self.raw, observe=observe)
        observe.assert_called_once()
        self.assertFalse(plan["changed"])
        self.assertEqual(plan, update.check(self.raw, observe=listing()))
        fetch = self.prepare(None, observe=observe, plan=plan)
        fetch.assert_not_called()
        self.assertFalse(self.patch.exists())

    def test_fetches_only_changed_prefecture_and_preserves_original_for_rollback(self):
        data = table(OSAKA, 23)
        observe = Mock(side_effect=listing(2))
        fetch = self.prepare(data, observe=observe)
        self.assertEqual(observe.call_count, 3)
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.args[0]["prefecture_code"], "27")
        _, paths = patch_tree("census-small-areas", self.base, self.patch)
        path = f"revisions/27/{sha256(data).hexdigest()}/2025-27.csv"
        self.assertEqual(set(paths), {
            str(update.ARCHIVE / "manifest.json"), str(update.ARCHIVE / path), str(update.PUBLIC / "current.json"),
            str(update.PUBLIC / "areas/27101.json"),
        })
        git("apply", "--binary", str(self.patch))
        listed = census.read_manifest(self.raw)["archives"][1]
        self.assertEqual(listed["file"], path)
        self.assertEqual(census.read_source(self.raw, listed), data)
        self.assertEqual((self.raw / "2025-27.csv").read_bytes(), table(OSAKA))
        self.assertFalse(update.check(self.raw, observe=listing(2))["changed"])
        git("restore", "--source", self.base, "--", str(update.ARCHIVE / "manifest.json"))
        self.assertEqual(census.build_release(self.raw), self.original_release)
        self.assertEqual((self.raw / path).read_bytes(), data)

    def test_identical_bytes_only_change_private_observation_and_repeat_is_suppressed(self):
        append_receipts("census-small-areas")
        groups = Path("data/archive/groups.json")
        groups.write_bytes((ROOT / groups).read_bytes())
        Path(".gitignore").write_bytes((ROOT / ".gitignore").read_bytes())
        git("rm", "--cached", "--", *[str(p.relative_to(self.repo)) for p in self.raw.glob("*.csv")])
        git("add", ".gitignore", "data/archive")
        git("commit", "-m", "Release-backed census")
        self.base = sha(git("rev-parse", "HEAD"))
        data = table(OSAKA)
        self.prepare(data).assert_called_once()
        _, paths = patch_tree("census-small-areas", self.base, self.patch)
        self.assertEqual(paths, [str(update.ARCHIVE / "manifest.json")])
        env = {"GITHUB_REPOSITORY": table_updates.archive.LAND.repository, "BASE_BRANCH": "main",
               "GITHUB_REF": "refs/heads/main", "RUNNER_TEMP": str(self.temp)}
        remote = str(self.temp / "remote.git")
        git("clone", "--bare", ".", remote)
        host = FakeGitHub(remote, self.base)
        plan = update.check(self.raw, observe=listing(2))
        with patch.dict(os.environ, env), patch.object(table_updates, "ROOT", self.repo), redirect_stdout(io.StringIO()):
            fetch = Mock(return_value=data)
            table_updates.verify(self.repo, "census-small-areas", self.base, self.patch,
                                 self.temp / "verified-tables", plan, plan["revision"], fetch=fetch)
            fetch.assert_called_once()
            review = host.review(plan["revision"], source="census-small-areas")
            review.publish(self.base, self.patch)
            self.assertTrue(review.status()["pending"])
            review.publish(self.base, self.patch)
        self.assertEqual(host.pushes, 1)
        git("apply", str(self.patch))
        self.assertEqual(census.build_release(self.raw), self.original_release)
        self.assertFalse(update.check(self.raw, observe=listing(2))["changed"])

    def test_identical_csv_can_update_public_citation_without_an_extra_archived_copy(self):
        observe = listing(osaka_table="000040529999")
        self.prepare(table(OSAKA), observe=observe).assert_called_once()
        _, paths = patch_tree("census-small-areas", self.base, self.patch)
        self.assertEqual(set(paths), {
            str(update.ARCHIVE / "manifest.json"), str(update.PUBLIC / "current.json"), str(update.PUBLIC / "areas/27101.json"),
        })
        git("apply", "--binary", str(self.patch))
        accepted = census.read_manifest(self.raw)["archives"][1]
        self.assertEqual(accepted["file"], "2025-27.csv")
        self.assertEqual(accepted["statistical_table_id"], "000040529999")
        self.assertEqual(census.read_source(self.raw, accepted), table(OSAKA))

    def test_holds_structural_invalid_and_inconsistent_csv_without_a_patch(self):
        for data, reason in [
            (table(OSAKA, town="別の町"), "area codes, names, or hierarchy"),
            (b"<html>unexpected</html>", "unexpected original"),
            (table(OSAKA, 8, 12), "More households than people"),
            (table(OSAKA, total=21), "Inconsistent population"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ManualReview, reason):
                self.prepare(data)
            self.assertFalse(self.patch.exists())
            self.assertFalse(git("status", "--porcelain"))

    def test_held_catalogue_transport_failure_and_revision_races_leave_checkout_unchanged(self):
        with self.assertRaisesRegex(ManualReview, "Cannot verify the census listing"):
            update.check(self.raw, observe=listing(prefectures=(OSAKA,)))
        plan = update.check(self.raw, observe=listing(2))
        fetch = Mock(side_effect=URLError("unavailable"))
        with self.assertRaisesRegex(RetrySource, "unavailable"):
            update.make_patch(self.repo, plan, self.patch, prepare_source=update.prepare, observe=listing(2), fetch=fetch)
        fetch.assert_called_once()
        with self.assertRaisesRegex(RetrySource, "before collection"):
            self.prepare(table(OSAKA), observe=listing(3), plan=plan)
        before, after = listing(2), listing(3)
        answers = iter([before, after])
        with self.assertRaisesRegex(RetrySource, "during collection"):
            self.prepare(table(OSAKA), observe=lambda entries: next(answers)(entries), plan=plan)
        self.assertFalse(self.patch.exists())
        self.assertFalse(git("status", "--porcelain"))

    def test_patch_cannot_replace_an_initial_or_archived_csv(self):
        original = self.raw / "2025-27.csv"
        original.write_bytes(b"replaced")
        self.patch.write_bytes(git("diff", "--binary"))
        git("restore", str(original))
        with self.assertRaisesRegex(UpdateError, "Unexpected census small-area update path"):
            patch_tree("census-small-areas", self.base, self.patch)
        self.patch.unlink()
        data = table(OSAKA, 23)
        self.prepare(data)
        git("apply", "--binary", str(self.patch))
        git("add", ".")
        git("commit", "-m", "Accept first revision")
        archive = self.raw / f"revisions/27/{sha256(data).hexdigest()}/2025-27.csv"
        archive.write_bytes(b"replaced")
        self.patch.write_bytes(git("diff", "--binary"))
        head = sha(git("rev-parse", "HEAD"))
        with self.assertRaisesRegex(UpdateError, "Unexpected census small-area update path"):
            patch_tree("census-small-areas", head, self.patch)
