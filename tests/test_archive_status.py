"""Live inventory counts include unresolved uploads but never label them adopted."""
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import archive_status as status
from land_release_fixture import Fixture
from release_assets import Blob, Release


class ArchiveStatusTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.store = Fixture(Path(work.name) / "store")
        self.store.body = "出典\r\n利用条件\r\n"
        self.credit = "出典\n利用条件"
        self.blob = Blob(sha256(b"one").hexdigest(), 3, ".zip")
        item = self.store.seed(self.blob.name, "原表", b"one")
        self.rows = [(self.blob, item["id"], "原表"), (self.blob, item["id"], "別の集計")]

    def inspect(self):
        return status.inspect(Release(self.store.target, self.store.client()), self.rows, self.credit)

    def test_ledger_aliases_count_once_and_pending_uploads_do_not_look_adopted(self):
        self.assertIn("| 1 | 3 | 1 / 1,000 | 照合済み |", self.inspect())
        self.store.assets[0]["label"] = "別の集計"
        self.store.seed("unresolved", "審査中", b"two")
        self.assertIn("| 1 | 3 | 2 / 1,000 | 台帳外 1 件 |", self.inspect())
        self.store.assets[0]["label"] = "changed"
        self.assertIn("表示名の差 1 件", self.inspect())
        self.store.assets[0]["id"] += 10
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            self.inspect()

    def test_capacity_counts_all_pages_without_downloading_or_modifying_files(self):
        row = self.store.assets[0]
        self.store.assets.extend(row | {"name": str(i), "id": i} for i in range(1, 800))
        capture = StringIO()
        with patch.object(status, "references", return_value={self.store.target: self.rows}), \
                patch.object(status.tables, "credit", return_value=self.credit), redirect_stdout(capture):
            status.report(None, self.store.client())
        self.assertIn("800 / 1,000 | 次の保管先を検討、台帳外 799 件", capture.getvalue())
        self.assertEqual(self.store.downloads, [])
        self.assertEqual(self.store.writes, [])

    def test_check_credits_before_the_next_update(self):
        self.store.body = "unreviewed"
        with self.assertRaisesRegex(ValueError, "出典"):
            self.inspect()
