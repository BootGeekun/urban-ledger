from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from land_archive import LAND, grouping, label, index, adopted, CC, LEGACY
from land_sources import ROOT, manifests


class ArchiveIdentity(unittest.TestCase):
    def test_current_catalog(self):
        assignments = grouping(ROOT)
        self.assertEqual(assignments["census-small-areas"], "raw-census")
        self.assertEqual(assignments["family-schools"], assignments["family-after-school"])
        self.assertEqual(assignments["property-assessments"], assignments["property-tax-receipts"])
        self.assertNotEqual(assignments["osaka-standard-roads"], assignments["property-tax-receipts"])
        self.assertTrue(all((ROOT / "data/raw" / name).is_dir() for name in assignments))

    def test_source_provenance(self):
        records = index(ROOT)
        self.assertIn("2026-11-30", {r.get("unresolvedNotice", {}).get("date") for r in records.values()})
        for item in manifests(ROOT):
            row = adopted(records, item)
            self.assertIn(row["license"], (CC, LEGACY))
            self.assertEqual(label(row).split("/")[-1].split("|")[0], item["official"].split("/")[-1])
            self.assertTrue(label(row | {"revision": 2}).endswith(".zip|r2"))
            with self.assertRaises(ValueError):
                adopted(records, item | {"bytes": item["bytes"] + 1})

    def test_duplicate_and_ambiguous_assignments(self):
        groups = {LAND.tag: {"title": LAND.title, "sources": ["land-prices", "prefecture-land-price-survey"]},
                  "raw-extra": {"title": "duplicate", "sources": ["land-prices"]}}
        with patch("land_archive.read", return_value=groups), self.assertRaises(ValueError):
            grouping(ROOT)
