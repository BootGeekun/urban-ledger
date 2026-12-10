from functools import partial
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_housing_starts_update import compare
import prepare_housing_starts_update as update
from find_source_patch import artifact_name
from housing_starts_source import read_workbook
from publish_retail_rent import verify_flat, write_flat
from source_update_errors import ManualReview, RetrySource
from source_update_pr import patch_tree


class HousingStartsUpdate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = update.REPO
        cls.archive = update.read_json(cls.root / update.ARCHIVE / "manifest.json")
        cls.observation = update.read_json(cls.root / update.ARCHIVE / update.OBSERVATION)
        cls.retained = cls.archive["files"]
        cls.live = cls.observation["files"]

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        self.repo = self.work / "repo"
        shutil.copytree(self.root / update.ARCHIVE, self.repo / update.ARCHIVE)
        registry = update.REGISTRY.relative_to(self.root)
        (self.repo / registry).mkdir(parents=True)
        for name in ("current.json", "catalog.json"):
            shutil.copy2(self.root / registry / name, self.repo / registry / name)
        self.archive_dir = self.repo / update.ARCHIVE
        self.observe = lambda: ({row["year"]: [row] for row in self.live}, [], 1)
        self.downloads = []

    def seed(self, retained, before):
        (self.archive_dir / "manifest.json").write_bytes(update.json_bytes({**self.archive, "files": retained}))
        (self.archive_dir / update.OBSERVATION).write_bytes(
            update.json_bytes({**self.observation, "files": before}))
        if retained[-1]["year"] == 2024:
            (self.archive_dir / "2025.xls.xz").unlink()
        write_flat(self.repo / update.PUBLISHED,
                   *update.build_release(self.archive_dir, self.repo / update.REGISTRY.relative_to(self.root)))
        update.git(self.repo, "init", "-q")
        update.git(self.repo, "add", ".")
        update.git(self.repo, "-c", "user.name=Replay", "-c", "user.email=replay@example.org", "commit", "-qm", "baseline")
        return compare(retained, before, self.observe())

    def fetch(self, candidate):
        self.downloads.append(candidate["year"])
        row = next(row for row in self.retained if row["year"] == candidate["year"])
        return row["originalFilename"], read_workbook(self.root / update.ARCHIVE, row)

    def make_patch(self, plan, **options):
        path = self.work / "update.patch"
        update.make_patch(self.repo, plan, path, **{"observe": self.observe, "fetch": self.fetch, **options})
        return path

    def restore(self, path, plan):
        base = update.git(self.repo, "rev-parse", "HEAD").decode().strip()
        name = artifact_name("housing-starts", plan["revision"], base)
        self.assertTrue(name.startswith(f"source-patch-v1-housing-starts-{base}-"))
        # Exercise the common review-stage binary patch validation without a remote.
        with patch("source_update_pr.git", partial(update.git, self.repo)):
            _, paths = patch_tree("housing-starts", base, path)
        update.git(self.repo, "apply", "--binary", str(path))
        release = update.build_release(self.archive_dir, self.repo / update.REGISTRY.relative_to(self.root))
        verify_flat(self.repo / update.PUBLISHED, *release)
        return paths

    def test_next_year_fetches_one_existing_workbook_and_restores_review_patch(self):
        plan = self.seed(self.retained[:-1], self.live[:-1])
        path = self.make_patch(plan)
        self.assertEqual(self.downloads, [2025])
        self.assertFalse(update.git(self.repo, "status", "--porcelain"))
        paths = self.restore(path, plan)
        self.assertIn(str(update.ARCHIVE / "2025.xls.xz"), paths)
        self.assertNotIn(str(update.ARCHIVE / "2024.xls.xz"), paths)
        self.assertEqual((self.archive_dir / "2025.xls.xz").read_bytes(),
                         (self.root / update.ARCHIVE / "2025.xls.xz").read_bytes())
        self.assertEqual((self.repo / update.PUBLISHED / "current.json").read_bytes(),
                         (self.root / update.PUBLISHED / "current.json").read_bytes())

    def test_correction_then_new_year_transport_failure_retries_same_revision(self):
        older = {**self.retained[-2], "publishedOrUpdated": "2025-01-31"}
        before = {**self.live[-2], "publishedOrUpdated": "2025-01-31", "releaseCount": 1}
        plan = self.seed(self.retained[:-2] + [older], self.live[:-2] + [before])
        self.assertEqual([(row["kind"], row["year"]) for row in plan["candidates"]],
                         [("corrected", 2024), ("new", 2025)])

        def interrupted(candidate):
            if candidate["year"] == 2025:
                raise RetrySource("Workbook request timed out")
            return self.fetch(candidate)

        with self.assertRaises(RetrySource):
            self.make_patch(plan, fetch=interrupted)
        self.assertFalse((self.work / "update.patch").exists())
        self.assertFalse(update.git(self.repo, "status", "--porcelain"))
        path = self.make_patch(plan)
        self.assertEqual(self.downloads, [2024, 2024, 2025])
        self.restore(path, plan)
        self.assertEqual(update.read_json(self.archive_dir / "manifest.json"), self.archive)

    def test_revision_race_before_or_after_download_and_wrong_year_are_held(self):
        plan = self.seed(self.retained[:-1], self.live[:-1])
        newer = self.live[:-1] + [{**self.live[-1], "releaseCount": 2}]

        def changed():
            return ({row["year"]: [row] for row in newer}, [], 1)

        with self.assertRaises(RetrySource):
            self.make_patch(plan, observe=changed)
        self.assertEqual(self.downloads, [])
        observed = iter([self.observe(), changed()])
        with self.assertRaises(RetrySource):
            self.make_patch(plan, observe=lambda: next(observed))
        self.assertEqual(self.downloads, [2025])
        with self.assertRaisesRegex(ManualReview, "calendar year"):
            self.make_patch(plan, fetch=lambda _: self.fetch({"year": 2024}))
        self.assertFalse((self.work / "update.patch").exists())
        self.assertFalse(update.git(self.repo, "status", "--porcelain"))

    def test_download_transport_error_is_retryable(self):
        unavailable = HTTPError("https://www.e-stat.go.jp/", 503, "unavailable", {}, None)
        with patch.object(update, "urlopen", side_effect=unavailable), self.assertRaises(RetrySource):
            update.download(self.live[-1])

    def test_unchanged_plan_does_not_collect_or_recheck(self):
        plan = self.seed(self.retained, self.live)
        path = self.make_patch(plan, observe=lambda: self.fail("no listing needed for a no-op"))
        self.assertFalse(path.exists())
        self.assertEqual(self.downloads, [])


if __name__ == "__main__":
    unittest.main()
