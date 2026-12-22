"""Review coverage without authorizing any new origin or opening the network."""

from datetime import date
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from source_inventory import (
    inventory,
    signals,
    sheet,
    domain,
    SOURCES,
    COLLECTOR_DOMAINS,
    LABELS,
    publication,
)


class Inventory(unittest.TestCase):
    def test_every_registered_target_once(self):
        rows = list(inventory(today=date(2026, 12, 22)))
        expected = set(SOURCES) | set(COLLECTOR_DOMAINS)
        self.assertEqual(len(rows), len(expected))
        self.assertEqual({r["source"] for r in rows}, expected)
        for r in rows:
            self.assertEqual(set(r), set(LABELS))
            self.assertTrue(all(sheet(v) or v == "" for v in r.values()))
            self.assertGreater(r["hours"], 0)
            self.assertTrue(r["publication"].startswith("https://"))
            self.assertNotIn("package_show", r["publication"])
        self.assertEqual(domain("https://www.e-stat.go.jp/"), "e-stat.go.jp")
        self.assertEqual(domain("https://www.stat.go.jp/"), "stat.go.jp")
        self.assertEqual(domain("https://foo.stat.go.jp/"), "stat.go.jp")
        self.assertEqual(domain("https://otherstat.go.jp/"), "otherstat.go.jp")
        self.assertEqual(
            publication("meguro-childcare", ""),
            "https://data.bodik.jp/dataset/131105_available_child_care",
        )
        for url in ("http://www.stat.go.jp", "https://foo@www.stat.go.jp", "https://www.stat.go.jp:443/"):
            with self.assertRaises(ValueError):
                domain(url)

    def test_each_published_directory_has_an_explainable_update_path(self):
        from source_inventory import publication_routes, PENDING_STATS, PENDING_PROJECTS

        actual = {p.name for p in (ROOT / "data/published").iterdir() if p.is_dir()}
        paths = {r["dataset"]: r for r in publication_routes(ROOT)}
        self.assertEqual(set(paths), actual)
        for path in paths.values():
            feeds = set(path["recurring"]) | set(path["pending"])
            self.assertLessEqual(feeds, set(SOURCES) | set(COLLECTOR_DOMAINS))
            self.assertEqual(set(path["pending"]), feeds & (PENDING_STATS | PENDING_PROJECTS))
            self.assertEqual(not feeds, path["route"] in ("monthly", "editorial"))
        self.assertEqual(paths["construction-period-rent"]["recurring"], ["housing-archive-watch"])
        self.assertEqual(paths["urban-district-plans-comparison"]["route"], "comparison")
        self.assertEqual(paths["family-services"]["route"], "monthly")
        self.assertEqual(paths["project-history"]["recurring"], paths["project-history-index"]["recurring"])
        self.assertEqual(paths["project-history"]["pending"], sorted(PENDING_PROJECTS))
        self.assertGreater(len(paths["appraisal-roads"]["recurring"]), 1)
        self.assertIn("family-schools", paths["family-services"]["inputs"])
        self.assertIn("family-services", paths["insight-comparisons"]["inputs"])
        self.assertIn("retail-rent", paths["regional-insights"]["inputs"])
        registered = set(SOURCES) | set(COLLECTOR_DOMAINS)
        # Some collectors write normalized inputs only. They must feed a published analysis.
        covered = {
            key for path in paths.values()
            for key in path["recurring"] + path["pending"] + path.get("inputs", [])
        }
        self.assertEqual(registered - covered, set())

    def test_unassigned_output_cannot_disappear_from_the_inventory(self):
        from source_inventory import publication_routes
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            (root / "data/published/project-reports").mkdir(parents=True)
            self.assertEqual(list(publication_routes(root)), [
                dict(dataset="project-reports", route="editorial", recurring=[], pending=[]),
            ])
            (root / "data/published/unassigned").mkdir()
            with self.assertRaisesRegex(ValueError, "unassigned"):
                list(publication_routes(root))

    def test_adoption_summary_explains_what_needs_review_without_failing_ci(self):
        from observatory.retained import CENSUS, HOUSING, TENURE
        from source_inventory import adoption_summary

        row = dict(dataset="construction-period-rent", source=HOUSING,
                   expected=1, matched=0, revised=1, unmatched=0, state="review")
        rows = [
            row,
            dict(dataset="housing-stock", source=HOUSING, expected=1, matched=1, state="matches"),
            dict(dataset=TENURE, source=CENSUS, expected=47, matched=47, state="matches"),
        ]
        summary = adoption_summary(rows)
        self.assertIn("原本 1/2", summary)
        self.assertIn("掲載版 47/47", summary)
        self.assertIn("construction-period-rent", summary)
        self.assertIn("内容変更 1", summary)
        self.assertNotIn("housing-stock", summary)
        row.update(revised=0, unmatched=1)
        self.assertIn("対応なし 1", adoption_summary(rows))

    def test_website_announcements_remain_leads(self):
        rows = list(signals())
        self.assertGreater(len(rows), 0)
        self.assertTrue(
            all(r["status"] == "candidate" and r["firstRecorded"] <= r["lastRecorded"] for r in rows)
        )
        self.assertEqual(len(rows), len({(r["source"], r["url"]) for r in rows}))

    def test_do_not_export_spreadsheet_expressions(self):
        for value in ("  =formula", "-1", "a\tb", "\t+plus", "@macro", "a\rcomment", "a\nb"):
            with self.assertRaises(ValueError):
                sheet(value)
