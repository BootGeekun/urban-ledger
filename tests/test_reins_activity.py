from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from reins_activity import parse_activity


MONTH = "2026-10"
REGIONS = (
    "全国", "北海道", "東北", "関東甲信越", "首都圏", "中部4県",
    "中部圏", "近畿圏", "中国", "四国", "九州",
)
SALE = ("北海 道", "売 地 東北", "関東甲信越", "首都圏", "中部４県",
        "中部圏", "近畿圏", "中国", "物 別 四国", "九州")
RENT = ("北海道", "地 東北", "関東甲信越", "貸 首都圏", "中部４県",
        "中部圏", "近畿圏", "中国", "件 別 四国", "九州")
BROKERAGE = ("専属専任", "引 専任媒介", "様 一般媒介", "売主", "代理")
CHANGE_LINE = "    ［前月比］  [ － ] [ 0.0 ] [ -1.0 ] [ 2.0 ] [ 0.0 ] [ 0.0 ]"


def count_row(label, scale):
    columns = [scale * i for i in (15, 1, 2, 3, 4, 5)]
    return f"{label}    " + "    ".join(f"{count:,}" for count in columns)


def table(page, title, multiplier):
    rows = [("全 総計件数", 605), ("総 計", 55)]
    rows.extend((label, i) for i, label in enumerate(SALE, 1))
    rows.extend((label, scale) for label, scale in zip(BROKERAGE, (55, 0, 0, 0, 0)))
    rows.append(("総 計", 550))
    rows.extend((label, i * 10) for i, label in enumerate(RENT, 1))

    total_label = "数 総" if page == 7 else "総 数"
    lines = [
        "   令和 ８年 １０ 月",
        f"指定流通機構実態調査集計、総括表 {title}",
        "物 件 種 別",
        f"{total_label}     マンション     一 戸 建     土 地     住宅外全部     住宅外一部",
    ]
    for label, scale in rows:
        lines.extend((count_row(label, scale * multiplier), CHANGE_LINE))
    if page == 7:
        lines.append("＊ 成約件数は成約報告のあった件数である。")
    lines.append(str(page))
    return "\n".join(lines)


def report():
    return "\f".join([
        "令和８年１１月２０日（金）\n"
        "指定流通機構の活用状況について（令和８年１０月分）",
        "p2",
        "p3",
        table(4, "新規登録件数", 1),
        "p5",
        "p6",
        table(7, "月間成約件数", 2),
        table(8, "当月末総登録件数", 3),
        "",
    ])


class ReinsActivityTest(unittest.TestCase):
    def test_returns_all_source_count_columns_by_month_region_and_side(self):
        parsed = parse_activity(report(), MONTH)
        self.assertEqual(tuple(parsed), (MONTH,))
        self.assertEqual(tuple(parsed[MONTH]), REGIONS)
        for region, scale in zip(REGIONS, (55, *range(1, 11)), strict=True):
            actual = parsed[MONTH][region]
            self.assertEqual(tuple(actual), ("sale", "rent"))
            for side, side_scale in (("sale", scale), ("rent", scale * 10)):
                with self.subTest(region=region, side=side):
                    self.assertEqual(actual[side], {
                        property_type: {
                            "new_registrations": side_scale * weight,
                            "contract_reports": side_scale * weight * 2,
                            "month_end_registrations": side_scale * weight * 3,
                        }
                        for property_type, weight in (
                            ("total", 15),
                            ("condominium", 1),
                            ("detached_house", 2),
                            ("land", 3),
                            ("non_residential_entire", 4),
                            ("non_residential_partial", 5),
                        )
                    })

    def test_rejects_wrong_months_tables_and_columns(self):
        original = report()
        pages = original.split("\f")
        for invalid, error in (
            (original.replace("１０月分", "９月分"), "表紙"),
            (original.replace("１０月分）", "１０月分）\n指定流通機構の活用状況について（令和８年９月分）"), "表紙"),
            (original.replace("１０ 月", "９ 月", 1), "対象年月"),
            (original.replace("月間成約件数", "月間取引件数"), "総括表"),
            (original.replace("住宅外全部     住宅外一部", "住宅外一部     住宅外全部"), "列見出し"),
            ("\f".join([*pages[:6], pages[7], pages[6]]), "総括表"),
            ("\f".join([*pages, pages[6]]), "一意"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                parse_activity(invalid, MONTH)
        for invalid_month in ("2026-2", "2026-13", "2026-09"):
            with self.subTest(month=invalid_month), self.assertRaises(ValueError):
                parse_activity(original, invalid_month)

    def test_rejects_missing_duplicate_reordered_and_non_numeric_counts(self):
        original = report()
        sale_hokkaido = count_row(SALE[0], 1)
        sale_tohoku = count_row(SALE[1], 2)
        for replacement, error in (
            ("", "前月比行"),
            (f"{sale_hokkaido}\n{CHANGE_LINE}\n", "不足|重複"),
            (sale_tohoku, "行ラベル"),
            ("北海 道    15    －    2    3    4    5", "欠測"),
            ("北海 道    15         2    3    4    5", "行ラベル"),
            ("北海 道    15    1,0    2    3    4    5", "整数以外"),
        ):
            bad = original.replace(sale_hokkaido, replacement, 1)
            with self.subTest(replacement=replacement), self.assertRaisesRegex(ValueError, error):
                parse_activity(bad, MONTH)
        adjacent = f"{sale_hokkaido}\n{CHANGE_LINE}\n{sale_tohoku}"
        reordered = f"{sale_tohoku}\n{CHANGE_LINE}\n{sale_hokkaido}"
        with self.assertRaisesRegex(ValueError, "順序"):
            parse_activity(original.replace(adjacent, reordered, 1), MONTH)
        footnote = "＊ 成約件数は成約報告のあった件数である。"
        with self.assertRaisesRegex(ValueError, "重複"):
            parse_activity(original.replace(footnote, f"{footnote}\n{sale_hokkaido}"), MONTH)

    def test_preserves_explicit_zero_counts(self):
        original = report()
        original = original.replace(table(7, "月間成約件数", 2), table(7, "月間成約件数", 0))
        parsed = parse_activity(original, MONTH)
        self.assertEqual(parsed[MONTH]["近畿圏"]["rent"]["condominium"]["contract_reports"], 0)

    def test_rejects_inconsistent_individual_regional_and_overall_totals(self):
        original = report()
        for label, scale, replacement, error in (
            (SALE[0], 1, "北海 道    16    1    2    3    4    5", "総数と物件種別"),
            (RENT[0], 10, count_row(RENT[0], 11), "全国件数と地域"),
            (BROKERAGE[0], 55, count_row(BROKERAGE[0], 54), "取引態様別"),
            ("全 総計件数", 605, count_row("全 総計件数", 606), "全総計件数と売り・賃貸"),
        ):
            bad = original.replace(count_row(label, scale), replacement, 1)
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, error):
                parse_activity(bad, MONTH)
