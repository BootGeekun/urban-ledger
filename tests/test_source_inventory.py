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
