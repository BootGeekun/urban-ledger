from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from land_release_fixture import Fixture
from land_archive import ARCHIVE, DRAFT, LAND, grouping, label, index, adopted, CC, LEGACY
from land_sources import ROOT, manifests
import stage_land_archives as staging


class ArchiveIdentity(unittest.TestCase):
    def test_current_catalog(self):
        assignments = grouping(ROOT)
        self.assertEqual(assignments["census-small-areas"], "raw-census")
        self.assertEqual(assignments["family-schools"], assignments["family-after-school"])
        self.assertEqual(assignments["property-assessments"], assignments["property-tax-receipts"])
        self.assertNotEqual(assignments["osaka-standard-roads"], assignments["property-tax-receipts"])
        self.assertTrue(all((ROOT / "data/raw" / name).is_dir() for name in assignments))

    def test_source_provenance(self):
        records = index(ROOT, draft=True)
        for item in manifests(ROOT):
            row = adopted(records, item)
            self.assertIn(row["license"], (CC, LEGACY))
            self.assertEqual(label(row).split("/")[-1], item["official"].split("/")[-1])
            self.assertTrue(label(row | {"revision": 2}).endswith(".zip|r2"))
            with self.assertRaises(ValueError):
                adopted(records, item | {"bytes": item["bytes"] + 1})

    def test_duplicate_and_ambiguous_assignments(self):
        groups = {LAND.tag: {"title": LAND.title, "sources": ["land-prices", "prefecture-land-price-survey"]},
                  "raw-extra": {"title": "duplicate", "sources": ["land-prices"]}}
        with patch("land_archive.read", return_value=groups), self.assertRaises(ValueError):
            grouping(ROOT)


class StageMigration(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.store = Fixture(self.root / "draft", DRAFT)
        self.store.body = "credit"
        (self.root / "in.zip").write_bytes(b"zip")
        self.rows = [dict(series="L01", date="2023-01-01", official="https://example.com/original.zip",
                          path="in.zip", revision=1, sha256=sha256(b"zip").hexdigest(), bytes=3)]

    def run_upload(self, approved="review"):
        with patch.object(staging, "plan", return_value=(self.rows, "credit", "review")):
            return staging.stage(self.root, approved, self.store.client)

    def test_exact_set_and_idempotent_rerun(self):
        self.assertEqual(self.run_upload(), 1)
        self.assertEqual(self.run_upload(), 1)
        self.assertEqual(len(self.store.writes), 1)
        self.assertEqual(len(self.store.downloads), 2)
        self.store.seed("unknown", "extra", b"extra")
        with self.assertRaises(ValueError):
            self.run_upload()

    def test_approval_destination_and_credit(self):
        with self.assertRaises(ValueError):
            self.run_upload("wrong")
        self.store.body = "another"
        with self.assertRaises(ValueError):
            self.run_upload()
        self.store.body = "credit"
        self.store.target = replace(DRAFT, commit="1" * 40)
        with self.assertRaises(ValueError):
            self.run_upload()
        self.assertFalse(self.store.writes)

    def test_approved_set_matches_workflow(self):
        rows, _, fingerprint = staging.plan(ROOT)
        self.assertEqual(len(rows), 30)
        workflow = (ROOT / ".github/workflows/stage-land-archives.yml").read_text()
        self.assertIn("--stage " + fingerprint, workflow)
        self.assertNotIn("pull_request", workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertIn("github.ref == 'refs/heads/main'", workflow)
        self.assertIn("2026-11-30", {r.get("unresolvedNotice", {}).get("date") for r in rows})
        with self.assertRaises(ValueError):
            index(ROOT)
