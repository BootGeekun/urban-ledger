"""Vacancy records are counts for a class and month, never acceptance probabilities."""

from datetime import date
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from observatory.osaka_nursery import (
    AGE,
    aggregate,
    html_counts,
    observations,
    sheet_counts,
    validate_record,
)
from observatory.quality import status
from source_registry import SOURCES


def vacancy_table(caption, name, ages=AGE):
    headings = "".join(f"<th>{label}</th>" for label in ages)
    values = "".join(f"<td>{value}</td>" for value in range(len(ages)))
    return (
        f"<table><caption>{caption}</caption><tr><th>施設名</th>{headings}</tr>"
        f"<tr><td>{name}</td>{values}</tr></table>"
    )


class Vacancies(unittest.TestCase):
    def test_infant_only_tables_are_included_without_inventing_unknown_classes(self):
        when = {"area": "27104", "referenceMonth": "2026-12", "period": "2027-01"}
        header = (
            "<p>2026年12月1日</p><h2>令和9年1月保育施設利用可能数</h2>"
            "<p>この空き情報は、ホームページ公表日時点での情報です。</p><h3>空き状況一覧</h3>"
        )
        full = vacancy_table("保育所（園）", "第一園")
        small = vacancy_table("小規模保育", "第二園", ["2歳", "1歳", "0歳"])
        archive = "<a>令和8年11月1日時点空き状況（令和8年12月入所分）</a>"
        rows = html_counts((header + full + small + archive).encode(), when)
        self.assertEqual(rows, [[0, 1, 2, 3, 4, 5], [2, 1, 0, None, None, None]])
        for broken in (
            vacancy_table("保育所（園）", "第二園", AGE[:3]),
            vacancy_table("小規模保育", "第二園", AGE[:2]),
            vacancy_table("小規模保育", "第二園", [*AGE[:3], "4歳"]),
            vacancy_table("小規模保育", "第二園", ["0歳", "0歳", "2歳"]),
        ):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                html_counts((header + full + broken).encode(), when)

    def test_duplicate_facility_across_tables_is_not_an_extra_vacancy(self):
        when = {"area": "27121", "referenceMonth": "2026-12", "period": "2027-01"}
        separate = (
            "<h2>令和8年12月1日現在の空き情報</h2>"
            + vacancy_table("認可保育所の空き情報", "第一園")
            + vacancy_table("認定こども園の空き情報", "第二園")
        )
        self.assertEqual(len(html_counts(separate.encode(), when)), 2)
        with self.assertRaises(ValueError):
            html_counts(separate.replace("第二園", "第一園").encode(), when)

    def test_an_unrelated_date_or_measure_cannot_confirm_a_table(self):
        when = {"area": "27102", "referenceMonth": "2026-12", "period": "2027-01"}
        header = "<h2>令和8年12月1日現在の空き情報</h2>"
        for markup in (
            "<a>令和8年12月1日現在</a>" + vacancy_table("空き情報", "第一園"),
            "<script>令和8年12月1日現在</script>" + vacancy_table("空き情報", "第一園"),
            header + vacancy_table("令和8年11月1日現在の空き情報", "第一園"),
            header + vacancy_table("令和8年12月1日入所分の空き状況", "第一園"),
            header + vacancy_table("利用定員", "第一園"),
            "<p>令和8年12月1日現在の利用定員</p>" + vacancy_table("", "第一園"),
            header + "<h3>待機児童数</h3>" + vacancy_table("保育所", "第一園"),
            "<p>令和8年12月1日現在の空き情報</p><p>令和8年11月1日の空き</p>"
            + vacancy_table("空き情報", "第一園"),
        ):
            with self.subTest(markup=markup), self.assertRaises(ValueError):
                html_counts(markup.encode(), when)

    def test_attachment_needs_the_vacancy_label_and_correct_application_month(self):
        when = {"area": "27127", "referenceMonth": "2026-12", "period": "2027-01"}
        with patch("observatory.osaka_nursery.Workbook") as book:

            def read(title):
                book.return_value.rows.return_value = {
                    1: [title, "令和8年12月1日現在"],
                    2: ["施設名", *AGE],
                    3: ["第一園", 1, 0, 0, 0, 0, 0],
                }
                return sheet_counts(b"test", when)

            self.assertEqual(read("1月途中入所空き情報"), [[1, 0, 0, 0, 0, 0]])
            for title in (
                "1月利用定員",
                "空き・待機児童数",
                "2月途中入所空き情報",
                "令和8年1月途中入所空き情報",
            ):
                with self.subTest(title=title), self.assertRaises(ValueError):
                    read(title)

    def test_pdf_does_not_lose_the_first_facility_or_shift_the_columns(self):
        when = {"area": "27117", "referenceMonth": "2026-12", "period": "2027-01"}
        title = "令和9年1月1日入所 保育施設等空き状況\n令和8年12月1日現在\n"
        header = "0歳 1歳 2歳 3歳 4歳 5歳\n"
        with patch("family_school_pdfs.pdf_text") as body:

            def read(first):
                body.return_value = title + header + first + "\n第二園 0 0 1 0 1 0\n"
                return sheet_counts(b"test", when)

            self.assertEqual(read("第一園 0 1 2 3 4 5")[0], list(range(6)))
            for first in ("第一園 0 1 2 3 4", "第一園 0 1 2 3 4 5 6", "第一園 0 不詳 2 3 4 5"):
                with self.subTest(first=first), self.assertRaises(ValueError):
                    read(first)

    def test_numeric_rows_preserve_unreported_fields(self):
        out = aggregate({"name": "北区", "area": "27127"}, [[0, 2, None, 0, 1, 4]] * 8)
        validate_record(out)
        self.assertEqual(out["classes"][:3], [[8, 0, 0], [8, 8, 16], [0, None, None]])
        out["classes"][2] = [0, 0, 0]
        with self.assertRaises(ValueError):
            validate_record(out)

    def test_column_order_and_incomplete_classes(self):
        self.assertEqual(
            list(observations([["施設名", *reversed(AGE)], ["園", 3, 2, 1, 0, "-", ""]], "27127")),
            [[None, None, 0, 1, 2, 3]],
        )
        for change in (["定員", *AGE], ["施設名", "定員", *AGE[1:]], ["施設名", *AGE, "0歳"]):
            with self.assertRaises(ValueError):
                list(observations([change, ["施設", 1, 1, 1, 1, 1, 1]], "27127"))

    def test_merged_cells_and_month(self):
        html = (
            """令和8年12月1日現在<table><tr><td colspan="2">施設名</td>"""
            + "".join("<td>" + x + "</td>" for x in AGE)
            + """</tr>
        <tr><td rowspan="2">保育園</td><td>一</td><td>1</td><td>0</td><td>-</td><td>0</td><td>3</td><td>1</td></tr>
        <tr><td>二</td><td>0</td><td>2</td><td>0</td><td>0</td><td>0</td><td>0</td></tr></table>"""
        )
        when = {"area": "27122", "referenceMonth": "2026-12"}
        self.assertEqual(html_counts(html.encode(), when)[1], [0, 2, 0, 0, 0, 0])
        with self.assertRaises(ValueError):
            html_counts(html.replace("12月", "11月").encode(), when)
        with self.assertRaises(ValueError):
            html_counts(html.replace("<td>3", '<td colspan="2">3').encode(), when)

    def test_coverage_and_original_scope(self):
        found = set()
        for code in ["osaka-nursery-tables", "osaka-nursery-attachments"]:
            payload = json.loads((ROOT / "data/published" / code / "current.json").read_bytes())
            for row in payload["rows"]:
                self.assertNotIn(row["area"], found)
                found.add(row["area"])
                self.assertEqual(
                    set(row),
                    {"name", "area", "url", "key", "period", "referenceMonth", "facilities", "classes"},
                )
            self.assertEqual(
                status(code, payload, date(2027, 1, 1))["reference"], payload["rows"][0]["referenceMonth"]
            )
        self.assertEqual(len(found), 24)
        self.assertTrue(SOURCES["osaka-nursery-attachments"].requirements)
        self.assertFalse(SOURCES["osaka-nursery-tables"].requirements)
