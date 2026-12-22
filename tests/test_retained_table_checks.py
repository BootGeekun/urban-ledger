"""Trust different sources of evidence for past corrections and for future editions."""

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from io import BytesIO
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from observatory.adoptions import compare, inventory, adopted, LINKS, reconcile
from observatory import retained as checks
from observatory.editions import compute, validate, verify
from observatory.views import EXPOSED


class KnownFiles(unittest.TestCase):
    def load(self, code):
        return json.loads((ROOT / "data" / "published" / code / "current.json").read_bytes())

    def test_existing_datasets_are_assigned_and_result_counts_add_up(self):
        rows = list(reconcile(ROOT))
        self.assertEqual(set(LINKS), {r["dataset"] for r in rows})
        self.assertNotIn(checks.CENSUS, EXPOSED)
        for record in rows:
            # A later adoption may legitimately be pending. Do not make drift a CI failure.
            self.assertEqual(
                record["expected"], sum(record[key] for key in ("matched", "revised", "unmatched"))
            )
            self.assertEqual(record["state"] == "matches", record["expected"] == record["matched"])
        adopted_data = adopted(ROOT, "census-boundary-totals")
        self.assertEqual(
            inventory(adopted_data, "census-boundary-totals")[0], adopted_data["boundaryAsOf"]
        )

    def test_latest_construction_rent_is_checked_even_when_manifest_order_changes(self):
        code = "construction-period-rent"
        self.assertEqual(LINKS[code], checks.HOUSING)
        data = adopted(ROOT, code)
        data["archives"].reverse()
        period, expected = inventory(data, code)
        newest = max(data["archives"], key=lambda entry: entry["year"])
        self.assertEqual(period, str(newest["year"]))
        self.assertIn(code, {item[0] for item in checks.BOOKS[checks.HOUSING].values()})
        url = newest["archiveSource"]
        self.assertEqual(expected, {url: (newest["archiveSha256"], newest["archiveBytes"])})
        self.assertEqual(compare(expected, {url: ("f" * 64, 5)})["revised"], 1)
        self.assertEqual(compare(expected, {})["unmatched"], 1)
        newest.update(statInfId="999999999999", archiveSource=checks.workbook_url("999999999999"))
        replacement = inventory(data, code)[1]
        self.assertEqual(compare(replacement, expected)["unmatched"], 1)

    def test_wrong_or_duplicate_adopted_housing_table_rejected(self):
        for key, (code, year, table) in checks.HOUSING_TABLES.items():
            for problem in ("duplicate", "wrong-id", "swapped-table", "wrong-year", "wrong-number"):
                latest = dict(year=int(year), tableNumber=table, statInfId=key,
                              archiveSource=checks.workbook_url(key), archiveSha256="a" * 64, archiveBytes=42)
                rows = [latest]
                data = {"archives": rows}
                if problem == "duplicate":
                    extra = dict(latest, statInfId="000000000001", archiveSource=checks.workbook_url("000000000001"))
                    rows.append(extra)
                if problem == "wrong-id":
                    latest["statInfId"] = "000000000001"
                if problem == "swapped-table":
                    other = next(k for k, (name, _) in checks.BOOKS[checks.HOUSING].items() if name != code)
                    latest.update(statInfId=other, archiveSource=checks.workbook_url(other))
                if problem == "wrong-year":
                    latest["year"] += 1
                if problem == "wrong-number":
                    latest["tableNumber"] = table + "-wrong"
                with self.subTest(code=code, problem=problem), self.assertRaises(ValueError):
                    inventory(data, code)

    def test_different_file_and_changed_url_are_distinct(self):
        before = {"a": ("x", 2), "b": ("y", 3), "c": ("z", 8)}
        self.assertEqual(compare(before, dict(before, other=("x", 2)))["state"], "matches")
        self.assertEqual(
            compare(before, {"a": ("x", 2), "b": ("z", 3), "moved": ("z", 8)}),
            dict(expected=3, matched=1, revised=1, unmatched=1, state="review"),
        )

    def test_missing_row_changed_table_or_reused_catalogue_id_rejected(self):
        code = checks.CENSUS
        for example in ("missing", "repeated", "altered", "wrong-year", "unknown"):
            facts = self.load(code)
            books = [r for r in facts["rows"] if r["key"] != checks.TENURE]
            if example == "missing":
                facts["rows"].pop()
            if example == "repeated":
                facts["rows"][-1]["file"] = facts["rows"][-2]["file"]
            if example == "altered":
                books[0]["url"] = books[1]["url"]
            if example == "wrong-year":
                books[0]["period"] = "2012"
            if example == "unknown":
                books[0]["dataset"] = "other"
            with self.subTest(example=example), self.assertRaises(ValueError):
                validate(code, facts)

    def test_do_not_accept_a_modified_check_record_without_the_file(self):
        code = checks.HOUSING
        state = verify(ROOT, code)
        inputs = state["history"][state["current"]]["inputs"]
        rows = self.load(code)["rows"]
        checks.validate_evidence(code, rows, inputs)
        changed = deepcopy(inputs)
        changed[0]["sha256"] = "1" * 64
        with self.assertRaises(ValueError):
            checks.validate_evidence(code, rows, changed)
        with self.assertRaises(ValueError):
            checks.validate_evidence(code, rows, inputs[1:])

    def test_revised_book_requires_a_new_proposal_and_rejects_html(self):
        code = checks.HOUSING
        state = verify(ROOT, code)
        buf = BytesIO()
        with ZipFile(buf, "w") as book:
            for name in ("[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"):
                book.writestr(name, b"<workbook/>")
        plan, proof = compute(code, state, lambda url, size: buf.getvalue(), planning=True)
        self.assertTrue(plan["changed"])
        self.assertNotIn("value", proof["facts"]["rows"][0])
        with self.assertRaisesRegex(ValueError, "XLSX"):
            compute(code, state, lambda url, size: b"<html>Redirect</html>", planning=True)
