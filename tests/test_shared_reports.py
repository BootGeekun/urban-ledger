"""One retained report can feed several independent publication jobs."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import source_inventory
from shared_reins_reports import compare, reconcile, summary


def copy(source="reins-east", digest="a", month="2025-08", file="shared"):
    edition = {"id": "ZMW:" + month, "through": month} if source == "reins-east" else {"slot": "E01", "period": month}
    return source, dict(edition, sha256=digest * 64, tableSha256=("c" if "detail" in source else "d") * 64,
                        url=f"https://example.org/{file}.pdf")


class SharedReports(unittest.TestCase):
    def test_same_file_and_period_compare_the_original_not_different_extractions(self):
        items = [copy(), copy("reins-detail-east")]
        rows = compare(items)
        self.assertEqual(rows, compare(reversed(items)))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["state"], "matches")
        self.assertEqual(rows[0]["period"], "2025-08")
        self.assertIn("1/1", summary(rows))

    def test_either_publication_can_arrive_first_and_the_other_can_catch_up(self):
        for source in ("reins-detail-east", "reins-east"):
            other = "reins-east" if "detail" in source else "reins-detail-east"
            before = [copy(source), copy(other), copy(source, "b")]
            rows = compare(before)
            self.assertEqual([x["state"] for x in rows], ["mismatch"])
            self.assertEqual({x["sha256"] for x in rows[0]["copies"]}, {"a" * 64, "b" * 64})
            alert = summary(rows)
            for s in ("要確認", "2025-08", "reins-east", "reins-detail-east", "0/1"):
                self.assertIn(s, alert)
            self.assertNotIn("example.org", alert)
            self.assertEqual(compare([*before, copy(other, "b")])[0]["state"], "matches")

    def test_fixed_link_rolling_editions_and_single_source_history_are_not_disagreements(self):
        self.assertEqual(compare([copy(), copy("reins-detail-east", "b", month="2025-09")]), [])
        self.assertEqual(compare([copy(), copy("reins-detail-east", "b", file="elsewhere")]), [])
        self.assertEqual(compare([copy(), copy(digest="b")]), [])
        self.assertEqual(compare([copy(), copy(digest="b", file="corrected"), copy("reins-detail-east")]), [])
        self.assertIn("照合対象なし", summary([]))

    def test_two_periods_at_one_url_stay_separate(self):
        def chubu(month, regional, detail):
            url = "https://example.org/pr_aichi1.pdf"
            return [
                ("reins-chubu", dict(id="aichi-condo", through=month, url=url, sha256=regional * 64)),
                ("reins-detail-chubu", dict(slot="C01-aichi1", period=month, url=url, sha256=detail * 64)),
            ]

        items = [*chubu("2025-08", "a", "b"), *chubu("2025-09", "c", "c")]
        rows = compare(items)
        self.assertEqual({r["period"]: r["state"] for r in rows}, {"2025-08": "mismatch", "2025-09": "matches"})
        self.assertIn("C01-aichi1", summary(rows))
        self.assertIn("aichi-condo", summary(rows))
        rows = compare([*items, chubu("2025-08", "b", "b")[0]])
        self.assertEqual([r["state"] for r in rows], ["matches", "matches"])

    def test_do_not_interpolate_untrusted_links_or_ids_into_ci(self):
        rows = compare([copy(), copy("reins-detail-east", "b")])
        rows[0]["copies"][0]["document"] = "x` [link](https://example.org/)"
        with self.assertRaises(ValueError):
            summary(rows)

    def test_read_retained_families_without_freezing_the_live_count_or_state(self):
        rows = reconcile(ROOT)
        groups = {frozenset(c["source"] for c in r["copies"]) for r in rows}
        self.assertIn(frozenset(("reins-east", "reins-detail-east")), groups)
        self.assertIn(frozenset(("reins-kinki-stations", "reins-periodic-kinki")), groups)
        self.assertEqual(len(rows), len({(r["url"], r["period"]) for r in rows}))

    def test_ci_announces_conflicts_and_offline_audit_returns_nonzero(self):
        rows = compare([copy(), copy("reins-detail-east", "b")])
        with patch("shared_reins_reports.reconcile", return_value=rows):
            with patch.object(sys, "argv", ["inventory", "--adoption-summary"]), redirect_stdout(StringIO()) as out:
                source_inventory.main()
                self.assertIn("要確認", out.getvalue())
                self.assertIn("reins-detail-east", out.getvalue())
            with patch.object(sys, "argv", ["inventory", "--shared-reports"]), redirect_stdout(StringIO()) as out:
                with self.assertRaises(SystemExit) as exc:
                    source_inventory.main()
                self.assertEqual(exc.exception.code, 2)
                self.assertEqual(json.loads(out.getvalue()), rows)
