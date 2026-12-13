from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import chubu_reins


PDF = b"%PDF-1.4\nsynthetic fixture"
TITLE = "20 中古マンション（愛知県）成約・在庫価格推移"
METRICS = "件数 [件] ㎡単価 [万円] 平均価格[万円] 平均面積[㎡]"
COLUMNS = "17 10.5 1,200 60.0 123 20.0 2,000 85.1"


def table(*, title=TITLE, columns=COLUMNS):
    months = [(2025, 12), *((2026, month) for month in range(1, 13))]
    rows = [f"{year % 100}年 {month}月  {columns}" for year, month in months]
    return "\n".join([
        "公益社団法人中部圏不動産流通機構",
        title,
        "成約物件                  在庫物件",
        f"{METRICS}              {METRICS}",
        *rows,
        "12ヶ月合計              204 - - - - - - -",
        "12ヶ月平均               17 10.5 1,200 60.0 123 20.0 2,000 85.1",
        "成約物件",
    ])


def historic_table(*, start=2025, title=TITLE.removeprefix("20 "), values=None):
    populated = {year: COLUMNS for year in range(start, start + 3)} if values is None else values
    lines = [f"{title} {start}～{start + 2}"]
    for year in range(start, start + 3):
        era = "元" if year == 2019 else year - 2018
        lines.extend((f"令和{era}年 成約物件                 在庫物件", f"{METRICS}            {METRICS}"))
        for month in range(1, 13):
            prefix = f"{year % 100}年 " if month == 1 else ""
            lines.append(f"{prefix}{month}月    {populated.get(year, '')}")
        lines.extend(("12ヶ月合計  0 － － － － － － －", "12ヶ月平均  #DIV/0!"))
    return "\n".join(lines)


def parse_text(content, document_id="aichi-condo"):
    with patch.object(chubu_reins.subprocess, "run") as convert:
        convert.return_value.stdout = content.encode("utf-8")
        rows = chubu_reins.parse(document_id, PDF)
    convert.assert_called_once_with(
        ["pdftotext", "-enc", "UTF-8", "-layout", "-", "-"],
        input=PDF, capture_output=True, check=True, timeout=20,
    )
    return rows


class ChubuReinsTest(unittest.TestCase):
    def test_lists_only_the_supported_official_monthly_tables(self):
        urls = chubu_reins.documents()
        self.assertEqual(len(set(urls.values())), 15)
        self.assertEqual(len(urls), 15)
        for prefecture in ("toyama", "ishikawa", "fukui", "gifu", "shizuoka", "aichi", "mie"):
            for kind, suffix in (("condo", 1), ("land", 4)):
                with self.subTest(prefecture=prefecture, kind=kind):
                    self.assertEqual(
                        urls[f"{prefecture}-{kind}"],
                        f"https://www.chubu-reins.or.jp/reinspdf/data/pr_{prefecture}{suffix}.pdf",
                    )
        self.assertEqual(urls["nagoya-land"], "https://www.chubu-reins.or.jp/reinspdf/data/pr_aichi6.pdf")

    def test_parses_month_order_separate_stages_and_original_units(self):
        rows = parse_text(table().replace("25年 12月", "２５年　１２月"))
        self.assertEqual(len(rows), 26)
        self.assertEqual(rows[0], {
            "month": "2025-12", "areaCode": "23", "areaName": "愛知県", "propertyType": "condo",
            "stage": "contract", "count": 17, "priceManYen": 1200, "unitManYenM2": 10.5,
        })
        self.assertEqual(rows[-1], {
            "month": "2026-12", "areaCode": "23", "areaName": "愛知県", "propertyType": "condo",
            "stage": "inventory", "count": 123, "priceManYen": 2000, "unitManYenM2": 20.0,
        })
        self.assertEqual({row["stage"] for row in rows}, {"contract", "inventory"})

    def test_nagoya_and_other_aichi_land_have_distinct_areas(self):
        reports = (
            ("aichi-land", "愛知県－名古屋市以外", "aichi-excluding-nagoya", "愛知県（名古屋市以外）"),
            ("nagoya-land", "名古屋市", "23100", "名古屋市"),
        )
        for document_id, report_area, code, name in reports:
            with self.subTest(document_id=document_id):
                rows = parse_text(table(title=f"土地 －住宅地－（{report_area}）成約・在庫価格推移"), document_id)
                self.assertEqual({row["areaCode"] for row in rows}, {code})
                self.assertEqual({row["areaName"] for row in rows}, {name})
                self.assertEqual({row["propertyType"] for row in rows}, {"land"})

    def test_history_uses_distinct_document_ids_for_each_official_period(self):
        urls = chubu_reins.history_documents()
        expected = {f"{doc}-{year}" for doc in chubu_reins.documents() for year in (2019, 2022, 2025)}
        self.assertEqual(set(urls), expected)
        self.assertEqual(len(set(urls.values())), 45)
        for document, path in (
            ("aichi-condo-2019", "p1036_aichi1.pdf"),
            ("aichi-land-2022", "p1236_aichi4.pdf"),
            ("nagoya-land-2025", "p1418_aichi6.pdf"),
        ):
            with self.subTest(document=document):
                self.assertEqual(urls[document], f"https://www.chubu-reins.or.jp/reinspdf/data/{path}")

    def test_history_preserves_blank_months_and_zero_count_with_suppressed_price(self):
        values = "0                      81 20.5 1,900 77.1"
        rows = parse_text(historic_table(values={2025: values}), "aichi-condo-2025")
        self.assertEqual(len(rows), 24)
        self.assertEqual(rows[0]["month"], "2025-01")
        self.assertEqual(rows[-1]["month"], "2025-12")
        self.assertEqual(rows[0]["count"], 0)
        self.assertIsNone(rows[0]["priceManYen"])
        self.assertIsNone(rows[0]["unitManYenM2"])
        self.assertEqual(rows[1]["count"], 81)
        self.assertEqual(rows[1]["priceManYen"], 1900)

    def test_history_matches_era_year_order_and_exact_land_coverage(self):
        content = historic_table(start=2019, title="土地 －住宅地－（名古屋市）成約・在庫価格推移")
        rows = parse_text(content, "nagoya-land-2019")
        self.assertEqual(len(rows), 72)
        self.assertEqual({row["areaCode"] for row in rows}, {"23100"})
        self.assertEqual(rows[0]["month"], "2019-01")
        self.assertEqual(rows[-1]["month"], "2021-12")
        for invalid in (
            content.replace("名古屋市", "愛知県－名古屋市以外"),
            content.replace("2019～2021", "2020～2022"),
            content.replace("令和2年", "令和3年"),
            content.replace("19年 1月", "20年 1月"),
            content.replace("6月    ", "7月    ", 1),
            content.replace(COLUMNS, "2                      81 20.5 1,900 77.1", 1),
        ):
            with self.subTest(invalid=invalid[:100]), self.assertRaises(ValueError):
                parse_text(invalid, "nagoya-land-2019")

    def test_source_dashes_and_published_zero_have_different_values(self):
        rows = parse_text(table(columns="0 － ― − ‐ 0.0 0 85.1"))
        self.assertEqual(rows[0]["count"], 0)
        self.assertIsNone(rows[0]["priceManYen"])
        self.assertIsNone(rows[0]["unitManYenM2"])
        self.assertIsNone(rows[1]["count"])
        self.assertEqual(rows[1]["priceManYen"], 0)
        self.assertEqual(rows[1]["unitManYenM2"], 0.0)

    def test_fails_closed_on_source_region_period_header_and_value_changes(self):
        content = table()
        for invalid in (
            content.replace("中古マンション", "新築マンション"),
            content.replace("愛知県", "静岡県"),
            content.replace("公益社団法人", ""),
            content.replace(TITLE, f"{TITLE}\n{TITLE}"),
            content.replace("成約物件                  在庫物件", "在庫物件                  成約物件"),
            content.replace("平均価格[万円]", "平均価格[円]"),
            content.replace("26年 6月", "26年 5月"),
            content.replace("26年 12月", "26年 13月"),
            content.replace(f"26年 7月  {COLUMNS}\n", ""),
            table(columns=COLUMNS.removesuffix(" 85.1")),
            table(columns=COLUMNS.replace("1,200", "12,00")),
            table(columns=COLUMNS.replace("17 ", "17.0 ")),
        ):
            with self.subTest(invalid=invalid[:180]), self.assertRaises(ValueError):
                parse_text(invalid)

    def test_rejects_non_pdf_unknown_document_and_conversion_failures(self):
        with patch.object(chubu_reins.subprocess, "run") as convert:
            with self.assertRaises(ValueError):
                chubu_reins.parse("aichi-condo", b"<html>not a PDF</html>")
            with self.assertRaises(ValueError):
                chubu_reins.parse("unknown", PDF)
            convert.assert_not_called()

            for error in (FileNotFoundError(), subprocess.TimeoutExpired("pdftotext", 20)):
                with self.subTest(error=error), self.assertRaises(ValueError):
                    convert.side_effect = error
                    chubu_reins.parse("aichi-condo", PDF)


if __name__ == "__main__":
    unittest.main()
