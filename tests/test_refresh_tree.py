"""Exercise routine refreshes without touching the current worktree or index."""

from contextlib import chdir
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from project_history_review import ORIGINALS, PUBLISHED
from project_history_index import index_path
from refresh_tree import UnsafeRefresh, _owners, prepare_commit, verify_step
from source_update_pr import BOT_EMAIL, Review, TABLE_UPDATES, TITLES, git, review_commit, sha


RENT = "retail-rent"
RENT_CURRENT = "data/published/retail-rent/current.json"
RENT_OBJECT = "data/raw/rent/retail-prices/objects/two\tparts\n.json"
REGISTRY = "data/published/resident-registry/catalog.json"
CONDO = "data/published/residential-condo-price-index/current.json"
PROJECT = "osaka-city-eia"
OLD_REVISION = "a" * 64
SNAPSHOT = "2026-12-12T09-00-00Z.json"


def observation(source):
    return f"{PUBLISHED}/{source}/{SNAPSHOT}"


def message(commit):
    return git("cat-file", "commit", commit).partition(b"\n\n")[2].decode()


class RefreshTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.work = root / "work"
        self.work.mkdir()
        self.enterContext(chdir(self.work))
        git("init", "-b", "main")
        git("config", "user.name", "Test Author")
        git("config", "user.email", "author@example.invalid")
        git("config", "commit.gpgSign", "false")
        self.base = self.commit({"README.md": b"Base\n", RENT_CURRENT: b"September\n"})

    def commit(self, changes, message="Commit"):
        for path, content in changes.items():
            file = Path(path)
            if content is None:
                file.unlink()
            else:
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(content)
        git("add", "-A")
        git("commit", "--allow-empty", "-m", message)
        return sha(git("rev-parse", "HEAD"))

    def commit_from(self, base, changes, message="Commit"):
        git("checkout", "--detach", base)
        return self.commit(changes, message)

    def rent_head(self, changes=None):
        if changes is None:
            changes = {RENT_CURRENT: b"October\n", RENT_OBJECT: b"binary\x00data"}
        return self.commit_from(
            self.base, changes,
            f"{TITLES[RENT]}\n\nDiscard obsolete body.\n\nSource-Update: {RENT} {OLD_REVISION} {self.base}",
        )

    def test_repeated_statistics_refresh_preserves_exact_change_and_checkout(self):
        head = self.rent_head()
        main_one = self.commit_from(self.base, {observation("aichi-eia"): b"Observation\n"})
        main_two = self.commit({CONDO: b"Index\n"})
        Path("README.md").write_bytes(b"Staged edit\n")
        git("add", "README.md")
        status = git("status", "--porcelain=v1")
        index_tree = git("write-tree")
        first = prepare_commit(RENT, self.base, head, main_one)
        verify_step(RENT, self.base, head, main_one, first)
        second = prepare_commit(RENT, main_one, first, main_two)
        verify_step(RENT, main_one, first, main_two, second)
        self.assertEqual(message(second), f"{TITLES[RENT]}\n\nRoutine-Refresh: {first} {main_two}\n"
                         f"Source-Update: {RENT} {OLD_REVISION} {main_two} {first}\n")
        self.assertEqual(Review.marker(SimpleNamespace(source=RENT), message(second), [first, main_two], BOT_EMAIL),
                         (OLD_REVISION, main_two))
        self.assertEqual(git("show", f"{second}:{RENT_OBJECT}"), b"binary\x00data")
        self.assertEqual(git("show", f"{second}:{RENT_CURRENT}"), b"October\n")
        self.assertEqual(git("show", f"{second}:{CONDO}"), b"Index\n")
        self.assertEqual(git("show", f"{second}:{observation('aichi-eia')}"), b"Observation\n")
        self.assertEqual(sha(git("rev-parse", "HEAD")), main_two)
        self.assertEqual(git("status", "--porcelain=v1"), status)
        self.assertEqual(git("write-tree"), index_tree)

    def test_project_refresh_preserves_subject_and_collection_trailer(self):
        subject = "観測記録を更新"
        trailer = f"Project-Collection: {PROJECT} complete"
        head = self.commit_from(self.base, {observation(PROJECT): b"Pending\n", index_path(PROJECT): b"Index\n"},
                                f"{subject}\n\nExtra body.\n\n{trailer}")
        new_base = self.commit_from(self.base, {
            observation("nagoya-eia"): b"Other publisher\n",
            index_path("nagoya-eia"): b"Other index\n",
            f"{ORIGINALS}/osaka-pref-eia/{'b' * 64}.pdf": b"%PDF-example\n",
            REGISTRY: b"Other statistics\n",
        })
        refresh = prepare_commit(PROJECT, self.base, head, new_base)
        verify_step(PROJECT, self.base, head, new_base, refresh)
        self.assertEqual(git("show", f"{refresh}:{index_path(PROJECT)}"), b"Index\n")
        self.assertEqual(message(refresh), f"{subject}\n\nRoutine-Refresh: {head} {new_base}\n{trailer}\n")

    def test_project_holds_changes_from_same_collector_or_publisher(self):
        head = self.commit_from(self.base, {observation(PROJECT): b"Pending\n"},
                                f"Observation\n\nProject-Collection: {PROJECT} complete")
        for path in (observation(PROJECT), observation("osaka-city-planning-inspections"),
                     index_path(PROJECT), index_path("osaka-city-planning-inspections"),
                     f"{ORIGINALS}/osaka-city-planning-inspections/{'b' * 64}.pdf"):
            with self.subTest(path=path):
                new_base = self.commit_from(self.base, {path: b"Main\n"})
                with self.assertRaisesRegex(UnsafeRefresh, "related or unrecognized"):
                    prepare_commit(PROJECT, self.base, head, new_base)

    def test_main_holds_unknown_paths_and_source_changes(self):
        head = self.rent_head()
        for path in ("scripts/verify_public_data.py", ".github/workflows/verify-public-data.yml", "README.md",
                     "data/reference/land-prices/area-names.json", "data/published/new-source/current.json",
                     observation("unknown-collector"), f"{PUBLISHED}/aichi-eia/metadata.json",
                     "data/raw/census-small-areas/2025/.gitattributes",
                     "data/published/resident-ages/process.py", RENT_CURRENT,
                     "data/published/retail-rent/different.json"):
            with self.subTest(path=path):
                # Even an otherwise unrelated update cannot hide this change.
                new_base = self.commit_from(self.base, {path: b"Main\n", CONDO: b"Index\n"})
                with self.assertRaisesRegex(UnsafeRefresh, "related or unrecognized"):
                    prepare_commit(RENT, self.base, head, new_base)

    def test_main_holds_dependencies_stored_under_another_source(self):
        source = "housing-starts"
        head = self.commit_from(
            self.base, {"data/published/housing-starts/current.json": b"New starts\n"},
            f"{TITLES[source]}\n\nSource-Update: {source} {OLD_REVISION} {self.base}",
        )
        new_base = self.commit_from(self.base, {REGISTRY: b"Main\n"})
        with self.assertRaisesRegex(UnsafeRefresh, "changed inputs"):
            prepare_commit(source, self.base, head, new_base)

    def test_only_the_exact_reviewed_table_ledger_has_a_refresh_owner(self):
        for source in TABLE_UPDATES:
            with self.subTest(source=source):
                path = f"data/archive/tables/{source}.json"
                self.assertEqual(_owners(path), {source})
                self.assertFalse(_owners(path + ".json"))
                self.assertFalse(_owners(path + "/nested.json"))
        for path in ("data/archive/tables/unknown.json", "data/archive/tables/retail-rent.json",
                     "data/archive/tables/housing-stock.json", "data/raw/condo-transactions/book.xlsx",
                     "data/raw/housing-starts/estat-table18/2026.xls.xz",
                     "data/raw/census-small-areas/2025/2025-01.csv"):
            with self.subTest(path=path):
                self.assertFalse(_owners(path))

    def test_table_refresh_carries_only_an_existing_ledger_of_the_verified_source(self):
        source = "condo-transactions"
        own = f"data/archive/tables/{source}.json"
        other = "data/archive/tables/resident-ages.json"
        base = self.commit({own: b"Known", other: b"Known"})
        trailer = f"{TITLES[source]}\n\nSource-Update: {source} {OLD_REVISION} {base}"
        head = self.commit_from(base, {own: b"Append"}, trailer)
        latest = self.commit_from(base, {other: b"Unrelated"})
        refreshed = prepare_commit(source, base, head, latest)
        verify_step(source, base, head, latest, refreshed)
        self.assertEqual(git("show", f"{refreshed}:{own}"), b"Append")
        self.assertEqual(git("show", f"{refreshed}:{other}"), b"Unrelated")
        with self.assertRaisesRegex(UnsafeRefresh, "related or unrecognized"):
            prepare_commit(source, base, head, self.commit_from(base, {own: b"Concurrent"}))
        with self.assertRaisesRegex(UnsafeRefresh, "unsupported paths"):
            prepare_commit(source, base, self.commit_from(base, {other: b"Wrong"}, trailer), latest)
        # A receipt in a new path is a migration, not a routine append.
        added = self.commit_from(self.base, {own: b"First"}, trailer.replace(base, self.base))
        with self.assertRaisesRegex(UnsafeRefresh, "unsupported paths"):
            prepare_commit(source, self.base, added, self.commit_from(self.base, {CONDO: b"Index"}))

    def test_prefecture_survey_refresh_holds_a_registry_receipt_change(self):
        source = "prefecture-land-price-survey"
        registry = "data/archive/tables/resident-registry.json"
        base = self.commit({registry: b"Known"})
        head = self.commit_from(base, {f"data/published/{source}/current.json": b"Survey"},
                                f"{TITLES[source]}\n\nSource-Update: {source} {OLD_REVISION} {base}")
        latest = self.commit_from(base, {registry: b"Append"})
        with self.assertRaisesRegex(UnsafeRefresh, "changed inputs"):
            prepare_commit(source, base, head, latest)

    def test_candidate_requires_local_commit_ids_and_regular_additions_or_modifications(self):
        new_base = self.commit_from(self.base, {CONDO: b"Index\n"})
        for changes in ({RENT_CURRENT: None}, {CONDO: b"Index\n"}, {}):
            with self.subTest(changes=changes):
                head = self.rent_head(changes)
                with self.assertRaises(UnsafeRefresh):
                    prepare_commit(RENT, self.base, head, new_base)
        head = self.rent_head()
        Path(RENT_CURRENT).chmod(0o755)
        executable = self.commit({}, message(head))
        with self.assertRaisesRegex(UnsafeRefresh, "unsupported paths or file changes"):
            prepare_commit(RENT, self.base, executable, new_base)
        tree = sha(git("rev-parse", f"{head}^{{tree}}"))
        for invalid in ("HEAD", "-p", tree, "f" * 40):
            with self.subTest(invalid=invalid), self.assertRaises(UnsafeRefresh):
                prepare_commit(RENT, self.base, invalid, new_base)

    def test_holds_divergence_and_empty_main_delta(self):
        head = self.rent_head()
        old_base = self.commit_from(self.base, {REGISTRY: b"Catalog\n"})
        divergent = self.commit_from(self.base, {CONDO: b"Index\n"})
        emptied = self.commit_from(old_base, {})
        with self.assertRaisesRegex(UnsafeRefresh, "ancestor"):
            prepare_commit(RENT, old_base, head, divergent)
        with self.assertRaisesRegex(UnsafeRefresh, "no data changes"):
            prepare_commit(RENT, old_base, head, emptied)

    def test_verification_rejects_altered_blobs_parents_and_refresh_marker(self):
        head = self.rent_head()
        new_base = self.commit_from(self.base, {CONDO: b"Index\n"})
        valid = prepare_commit(RENT, self.base, head, new_base)
        tree = sha(git("rev-parse", f"{valid}^{{tree}}"))
        reversed_parents = review_commit(head, tree, message(valid), new_base)
        with self.assertRaisesRegex(UnsafeRefresh, "unexpected parents"):
            verify_step(RENT, self.base, head, new_base, reversed_parents)
        altered = self.commit_from(valid, {RENT_CURRENT: b"Different October\n"})
        altered_tree = sha(git("rev-parse", f"{altered}^{{tree}}"))
        altered_refresh = review_commit(new_base, altered_tree, message(valid), head)
        with self.assertRaisesRegex(UnsafeRefresh, "changed the verified data delta"):
            verify_step(RENT, self.base, head, new_base, altered_refresh)
        incorrect_marker = review_commit(new_base, tree, message(valid).replace("Routine-Refresh:", "Refresh:"), head)
        with self.assertRaisesRegex(UnsafeRefresh, "unexpected message"):
            verify_step(RENT, self.base, head, new_base, incorrect_marker)

    def test_refresh_in_a_shallow_partial_clone(self):
        head = self.rent_head()
        new_base = self.commit_from(self.base, {CONDO: b"Index\n"})
        git("branch", "review", head)
        git("branch", "-f", "main", new_base)
        git("config", "uploadpack.allowFilter", "true")
        checkout = self.work.parent / "partial"
        git("clone", "--no-checkout", "--depth=2", "--no-single-branch", "--filter=blob:none",
            self.work.as_uri(), str(checkout))
        with chdir(checkout):
            self.assertEqual(git("rev-parse", "--is-shallow-repository"), b"true\n")
            refresh = prepare_commit(RENT, self.base, head, new_base)
            verify_step(RENT, self.base, head, new_base, refresh)
            self.assertFalse(Path("data").exists())


if __name__ == "__main__":
    unittest.main()
