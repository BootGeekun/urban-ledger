from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from import_reins_monthly import REGIONS
from reins_contracts import parse_contracts


CONDO = "existing_condominium"
HOUSE = "existing_detached_house"
SAMPLE_TABLES = {
    "既存マンション": {"㎡単価": "万円", "専有面積": "㎡"},
    "既存戸建住宅": {"建物面積": "㎡", "土地面積": "㎡"},
}
DECIMAL_PLACES = {"㎡単価": "25", "専有面積": "50", "建物面積": "50", "土地面積": "75", "築年数": "00"}


def report_pages(old=False):
    if old:
        cover = "指定流通機構の物件動向（令和元年5月）"
        header = ["Ｈ３０．５月", *(f"{i}月" for i in range(6, 13)),
                  "Ｈ３１．１月", "2月", "3月", "4月", "Ｒ元．５月"]
    else:
        cover = "指定流通機構の成約物件動向（令和8年1月）"
        header = ["Ｒ７．１月", *(f"{i}月" for i in range(2, 13)), "Ｒ８．１月"]
    counts = {"全国": 91}
    labels = {"全国": "全 国", "北海道": "北海道  北海道"}
    if old:
        labels["北関東・甲信越"] = "北関東甲信越"
    for block, prefectures in REGIONS.items():
        members = prefectures.split("、")
        counts[block] = 2 * len(members) - (3 if block == "東北" else 0)
        for member in members:
            counts[member] = {"青森県": 1, "岩手県": 0}.get(member, 2)

    pages = [cover, "地域別の集計表は別ページに掲載"]
    for label, areas in SAMPLE_TABLES.items():
        for name, unit in {"価格": "万円", **areas, "築年数": "年", "数": "件"}.items():
            prefix = {"価格": "成約", "数": "物件"}.get(name, "") if old else "成約物件"
            lines = [f"{prefix}{name}（{label}）       単位：{unit}", "  ".join(header)]
            for region, count in counts.items():
                if name == "数":
                    values = [str(count)] * 13
                elif count == 1:
                    values = ["―"] * 13
                elif count == 0:
                    values = ["0" if name == "価格" else "0.00"] * 13
                elif name == "価格":
                    values = [f"{1_000 + i:,}" for i in range(13)]
                else:
                    values = [f"{i}.{DECIMAL_PLACES[name]}" for i in range(13)]
                lines.append(f"{labels.get(region, region)}    " + "  ".join(values))
            if name != "数":
                lines.append("※“―”は物件数が 1 件のもの")
            lines.append(str(len(pages) + 1))
            pages.append("\n".join(lines))
    return pages


class ReinsContractsTest(unittest.TestCase):
    def test_parses_all_13_months_across_calendar_year_and_era(self):
        for old, first, last in [(False, "2025-01", "2026-01"), (True, "2018-05", "2019-05")]:
            with self.subTest(month=last):
                pages = report_pages(old)
                report = parse_contracts("\f".join(pages), last)
                self.assertEqual(len(report), 13)
                self.assertEqual((next(iter(report)), next(reversed(report))), (first, last))
                self.assertTrue(all(len(regions) == 57 for regions in report.values()))
                self.assertEqual(report[first]["全国"][CONDO]["average_price_man_yen"], 1000)
                self.assertEqual(report[first]["全国"][CONDO]["average_age_years"], 0.0)
                self.assertEqual(report[last]["北海道"][CONDO], {
                    "average_price_man_yen": 1012,
                    "average_price_per_sqm_man_yen": 12.25,
                    "average_floor_area_sqm": 12.50,
                    "average_age_years": 12.00,
                    "contract_count": 2,
                })
                self.assertEqual(report[last]["北関東・甲信越"][HOUSE], {
                    "average_price_man_yen": 1012,
                    "average_building_area_sqm": 12.50,
                    "average_land_area_sqm": 12.75,
                    "average_age_years": 12.00,
                    "contract_count": 12,
                })
                self.assertEqual(report[last]["全国"][HOUSE]["contract_count"], 91)
                for region, count in [("青森県", 1), ("岩手県", 0)]:
                    for record in report[last][region].values():
                        self.assertEqual(record["contract_count"], count)
                        self.assertTrue(all(value is None for field, value in record.items()
                                            if field != "contract_count"))

    def test_rejects_wrong_month_duplicate_tables_and_invalid_values(self):
        pages = report_pages()
        report = "\f".join(pages)
        price_page = pages[2]
        count_page = pages[6]
        for changed, error in (
            (report.replace("令和8年1月", "令和7年1月"), "表紙の対象年月"),
            (report + "\f" + price_page, "集計表を一意"),
            (report.replace(price_page, price_page.replace("成約物件価格", "参考価格")), "集計表を一意"),
            (report.replace(price_page, price_page.replace("万円", "千円")), "単位"),
            (report.replace("大阪府    1,000", "大阪府    9,000", 1), "加重平均"),
            (report.replace(price_page, price_page.replace("Ｒ７．１月", "Ｒ８．１月")), "年月列の年"),
            (report.replace(price_page, price_page.replace("Ｒ８．１月", "1月")), "年月列の年"),
            (report.replace(price_page, price_page.replace("  2月", "", 1)), "年月列が13列"),
            (report.replace(price_page, price_page.replace("  2月", "  3月", 1)), "年月列が指定年月"),
            (report.replace(price_page, price_page.replace("北海道  北海道", "全 国")), "重複"),
            (report.replace(price_page, price_page.replace("北海道  北海道", "北海県")), "不明"),
            (report.replace(price_page, price_page.replace("  1,001", "", 1)), "列数"),
            (report.replace(price_page, "\n".join(
                line for line in price_page.splitlines() if not line.startswith("北海道")
            )), "不足"),
            (report.replace(price_page, price_page.replace("  1,001", "  1,0,1", 1)), "無効な値"),
            (report.replace(count_page, count_page.replace("全 国    91", "全 国    92")), "全国の件数"),
            (report.replace(count_page, count_page.replace("東北    9", "東北    8")), "東北の件数"),
            (report.replace(count_page, count_page.replace("青森県    1", "青森県    ―")), "無効な値"),
            (report.replace(price_page, price_page.replace("青森県    ―", "青森県    500")), "値が整合"),
            (report.replace(price_page, price_page.replace("岩手県    0", "岩手県    500")), "値が整合"),
            (report.replace(price_page, price_page.replace("北海道    1,000", "北海道    0")), "値が整合"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                parse_contracts(changed, "2026-01")
        with self.assertRaisesRegex(ValueError, "YYYY-MM"):
            parse_contracts(report, "2026-1")


if __name__ == "__main__":
    unittest.main()
