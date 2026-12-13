"""Verify project history from offline copies of the retained records."""

import json
from pathlib import Path
from shutil import copytree
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

from verify_project_history import ORIGINALS, PLANNING, PUBLISHED, SOURCES, verify


class VerifyProjectHistoryTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for directory in (PUBLISHED, ORIGINALS):
            copytree(REPO / directory, self.root / directory)

    def latest(self, source):
        return max((self.root / PUBLISHED / source).glob("*.json"))

    def write_observation(self, source, observed, data):
        path = self.root / PUBLISHED / source / (observed.replace(":", "-") + ".json")
        data["observedAt"] = observed
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def commit_base(self):
        self.git("init", "--quiet")
        self.git("add", "data")
        self.git("-c", "user.name=Verifier Test", "-c", "user.email=verifier@example.com", "commit", "--quiet", "-m", "base")
        return self.git("rev-parse", "HEAD")

    def test_yokohama_history_cannot_opt_into_detail_collection(self):
        path = self.latest("yokohama-planning-inspections")
        record = json.loads(path.read_bytes())
        record["projects"][0]["trackUrl"] = record["url"]
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n")
        with self.assertRaisesRegex(ValueError, "Invalid Yokohama inspection candidate"):
            verify(self.root)

    def test_city_retail_candidate_cannot_hide_fields_in_duplicate_keys(self):
        path = self.latest("osaka-city-retail-inspections")
        path.write_bytes(path.read_bytes().replace(b'"source":', b'"source":"other","source":', 1))
        with self.assertRaisesRegex(ValueError, "Invalid Osaka City retail candidate"):
            verify(self.root)

    def test_discovery_projects_are_retained_after_delisting(self):
        count = verify(self.root)
        self.assertGreaterEqual(count, len(SOURCES))
        source = "aichi-eia"
        entry = self.latest(source)
        data = json.loads(entry.read_bytes())
        observed = "2099-01-01T00:00:00Z"
        data["projects"][0]["listed"] = False
        self.write_observation(source, observed, data)
        self.assertEqual(verify(self.root), count + 1)

        data["projects"].pop(0)
        self.write_observation(source, observed, data)
        with self.assertRaisesRegex(ValueError, "projects disappeared"):
            verify(self.root)

    def test_discovery_rejects_duplicate_ids(self):
        source = "aichi-eia"
        data = json.loads(self.latest(source).read_bytes())
        data["projects"].append(data["projects"][0])
        self.write_observation(source, "2099-01-01T00:00:00Z", data)
        with self.assertRaisesRegex(ValueError, "duplicate project ID"):
            verify(self.root)

    def test_source_metadata_can_migrate_without_rewriting_history(self):
        source = "tokyo-yurakucho"
        entry = self.latest(source)
        data = json.loads(entry.read_bytes())
        former = {**data, "url": "https://archives.example.org/rail-extension", "publisher": "旧公表元"}
        entry.write_text(json.dumps(former), encoding="utf-8")
        base = self.commit_base()
        count = verify(self.root, base)
        self.assertEqual(verify(self.root), count)

        observed = "2099-01-01T00:00:00Z"
        self.write_observation(source, observed, former)
        with self.assertRaisesRegex(ValueError, "new latest observation does not match its collector"):
            verify(self.root, base)
        self.write_observation(source, observed, data)
        self.assertEqual(verify(self.root, base), count + 1)

    def test_rejects_renamed_observation_and_corrupt_archive(self):
        entry = self.latest("tokyo-yurakucho")
        changed = entry.with_name("2099-01-01T00-00-00Z.json")
        entry.rename(changed)
        with self.assertRaisesRegex(ValueError, "filename differs from observedAt"):
            verify(self.root)
        changed.rename(entry)

        data = json.loads(self.latest(PLANNING).read_bytes())
        original = self.root / data["originals"][0]["path"]
        original.write_bytes(original.read_bytes() + b"extra")
        with self.assertRaisesRegex(ValueError, "path, size, or digest differs"):
            verify(self.root)

    def test_base_rejects_backdating_rewriting_and_deletion(self):
        base = self.commit_base()
        source = "tokyo-yurakucho"
        original = self.latest(source)
        bytes_before = original.read_bytes()
        data = json.loads(bytes_before)
        count = verify(self.root, base)
        backdated = self.write_observation(source, "2000-01-01T00:00:00Z", data)
        with self.assertRaisesRegex(ValueError, "backdated project history observation"):
            verify(self.root, base)
        backdated.unlink()

        data["facts"]["openingTarget"] = "2040年"
        self.write_observation(source, "2099-01-01T00:00:00Z", data)
        self.assertEqual(verify(self.root, base), count + 1)
        original.write_bytes(bytes_before + b"\n")
        with self.assertRaisesRegex(ValueError, "modified or deleted"):
            verify(self.root, base)
        original.unlink()
        with self.assertRaisesRegex(ValueError, "modified or deleted"):
            verify(self.root, base)


if __name__ == "__main__":
    unittest.main()
