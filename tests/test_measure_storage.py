import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import measure_storage as storage


def git(repo, *args, **env):
    return subprocess.run(
        ["git", "-C", str(repo), *args], env={**os.environ, **env},
        capture_output=True, check=True, text=True,
    ).stdout.strip()


class StorageTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.repo = self.temp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.name", "Test")
        git(self.repo, "config", "user.email", "test@example.com")
        git(self.repo, "config", "commit.gpgsign", "false")

    def put(self, path, content):
        path = self.repo / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def commit(self, date):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "test snapshot", GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        return git(self.repo, "rev-parse", "HEAD")

    def test_commit_inventory_and_explicit_diff_ignore_worktree(self):
        self.put("data/raw/inside/chart|1\n日本.csv", b"12345")
        self.put("data/published/current.json", b"{}")
        self.put("data/derived/old.txt", b"old")
        (self.repo / "data/shortcut").symlink_to("published/current.json")
        base = self.commit("2026-12-01T12:00:00Z")
        self.put("data/published/current.json", b'{"version":2}')
        (self.repo / "data/derived/old.txt").unlink()
        self.put("data/published/new.json", b"[]")
        head = self.commit("2026-12-03T12:00:00Z")
        self.put("data/raw/inside/chart|1\n日本.csv", b"uncommitted")
        self.put(".env", b"secret")

        result = storage.measure(self.repo, base=base)
        self.assertEqual(result["commit"], head)
        self.assertEqual(result["totals"]["files"], 3)
        self.assertEqual(result["totals"]["bytes"], 20)
        self.assertEqual(result["directories"]["data"]["entries"], 3)
        self.assertEqual(result["directories"]["data/raw"]["entries"], 1)
        self.assertEqual(result["directories"]["data/raw"]["bytes"], 5)
        self.assertEqual(result["otherEntries"], {"symlinks": 1})
        self.assertEqual(result["comparison"]["fileChanges"], {"added": 1, "removed": 1, "modified": 1})
        self.assertEqual(result["comparison"]["totals"]["bytes"], 10)
        self.assertEqual(result["comparison"]["directories"]["data/derived"]["bytes"], -3)
        self.assertEqual(storage.measure(self.repo, ref=base)["totals"]["bytes"], 10)
        self.assertNotIn(".env", json.dumps(result))
        self.assertIn("chart&#124;1\\n日本.csv", storage.markdown(result))

    def test_automatic_cutoff_matches_commit_with_sufficient_history(self):
        self.put("kept", b"123")
        old = self.commit("2026-10-31T00:00:00Z")
        self.put("kept", b"1234")
        eligible = self.commit("2026-11-15T10:00:00Z")
        self.put("kept", b"12345")
        close = self.commit("2026-11-16T10:00:00Z")
        self.put("kept", b"123456")
        self.commit("2026-12-15T10:00:00Z")

        result = storage.measure(self.repo)
        self.assertEqual(result["comparison"]["cutoff"], "2026-11-15T10:00:00+00:00")
        self.assertEqual(result["comparison"]["commit"], eligible)
        self.assertEqual(result["comparison"]["totals"]["bytes"], 2)
        self.assertNotEqual(result["comparison"]["commit"], old)
        self.assertNotEqual(result["comparison"]["commit"], close)

    def test_short_and_shallow_history_are_explicit(self):
        self.put("file", b"a")
        self.commit("2026-01-01T00:00:00Z")
        self.assertEqual(storage.measure(self.repo)["comparison"]["reason"], "insufficient_history")
        self.put("file", b"ab")
        self.commit("2026-12-01T00:00:00Z")
        shallow = self.temp / "shallow"
        git(self.temp, "clone", "--quiet", "--depth=1", self.repo.as_uri(), str(shallow))
        result = storage.measure(shallow)
        self.assertTrue(result["shallow"])
        self.assertEqual(result["comparison"]["reason"], "shallow_history")
        self.assertEqual(result["totals"]["bytes"], 2)

    def test_sparse_checkout_measures_files_outside_the_checkout(self):
        self.put("data/raw/file", b"12345")
        self.put("docs/readme", b"doc")
        self.commit("2026-12-01T00:00:00Z")
        git(self.repo, "sparse-checkout", "set", "docs")
        self.assertFalse((self.repo / "data/raw/file").exists())
        result = storage.measure(self.repo)
        self.assertEqual(result["status"], "measured")
        self.assertEqual(result["directories"]["data/raw"]["bytes"], 5)
        self.assertEqual(result["totals"]["bytes"], 8)

    def test_partial_clone_reports_missing_blob_without_fetching(self):
        self.put("data/raw/file", b"12345")
        self.commit("2026-12-01T00:00:00Z")
        git(self.repo, "config", "uploadpack.allowFilter", "true")
        partial = self.temp / "partial"
        git(self.temp, "clone", "--quiet", "--filter=blob:none", "--no-checkout", self.repo.as_uri(), str(partial))
        packs = partial / ".git/objects/pack"
        before = set(packs.iterdir())

        result = storage.measure(partial, base="HEAD")
        self.assertEqual(set(packs.iterdir()), before)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["totals"]["files"], 1)
        self.assertEqual(result["totals"]["unknownSizes"], 1)
        self.assertIsNone(result["directories"]["data/raw"]["bytes"])
        self.assertEqual(result["comparison"]["status"], "incomplete")
        self.assertIsNone(result["comparison"]["totals"]["bytes"])

    def test_partial_clone_counts_shared_local_blobs_per_file_with_offline_origin(self):
        self.put("data/raw/absent", b"not retained")
        self.put("docs/one", b"doc")
        self.put("docs/two", b"doc")
        self.commit("2026-12-01T00:00:00Z")
        git(self.repo, "config", "uploadpack.allowFilter", "true")
        partial = self.temp / "partial"
        git(self.temp, "clone", "--quiet", "--filter=blob:none", "--no-checkout", self.repo.as_uri(), str(partial))
        git(partial, "remote", "set-url", "origin", (self.temp / "gone").as_uri())
        git(partial, "hash-object", "-w", str(self.repo / "docs/one"))

        result = storage.measure(partial)
        self.assertEqual(result["totals"]["knownBytes"], 6)
        self.assertEqual(result["totals"]["unknownSizes"], 1)
        self.assertIsNone(result["totals"]["bytes"])
        self.assertEqual(result["directories"]["docs"]["bytes"], 6)
        self.assertEqual(result["directories"]["data/raw"]["unknownSizes"], 1)
        self.assertEqual(result["topFiles"], [{"path": "docs/one", "bytes": 3}, {"path": "docs/two", "bytes": 3}])

    def test_thresholds_and_summary_include_directory_width(self):
        self.put("data/raw/large", b"123456")
        self.put("data/raw/small", b"1234")
        self.commit("2026-12-01T00:00:00Z")
        with mock.patch.multiple(storage, GITHUB_DIRECTORY_ENTRIES=1, GITHUB_FILE_WARNING_BYTES=3,
                                 GITHUB_FILE_LIMIT_BYTES=5, WATCH_BYTES=8, REVIEW_BYTES=10):
            result = storage.measure(self.repo, top=1)
        self.assertEqual(result["storageLevel"], "review")
        self.assertEqual(result["wideDirectories"], [{"path": "data/raw", "entries": 2}])
        self.assertEqual(result["widestDirectory"], {"path": "data/raw", "entries": 2})
        self.assertEqual([row["overGitHubLimit"] for row in result["largeFiles"]], [True, False])
        self.assertEqual(result["topFiles"], [{"path": "data/raw/large", "bytes": 6}])
        self.assertIn("大容量ファイル", storage.markdown(result))

    def test_step_summary_requires_explicit_flag_and_json_stays_on_stdout(self):
        self.put("file", b"a")
        self.commit("2026-12-01T00:00:00Z")
        summary = self.temp / "summary.md"
        summary.write_text("Prior output", encoding="utf-8")
        args = ["--repo", str(self.repo), "--json"]
        with mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(storage.main(args), 0)
            self.assertEqual(summary.read_text(encoding="utf-8"), "Prior output")
            out.truncate(0)
            out.seek(0)
            self.assertEqual(storage.main([*args, "--step-summary"]), 0)
        self.assertEqual(json.loads(out.getvalue())["totals"]["bytes"], 1)
        self.assertTrue(summary.read_text(encoding="utf-8").startswith("Prior output\n## urban-ledger 容量計測"))
