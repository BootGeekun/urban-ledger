import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import import_reins_monthly as reins


MONTHS = {
    "2026-10": (
        "0ded9695a9549d70fa6ed96f50bb4cb878899d55ac30ff869b7dc2a11a57b17c",
        ((6695, 3880), (5307, 2625)),
    ),
    "2026-11": (
        "040ee06150d01fbb757a17ed9af50b61b2296d01065a1ab8bc8b65e9cd428159",
        ((6479, 3823), (5092, 2662)),
    ),
}
REGION_NAMES = [
    "北海道", "東北", "北関東・甲信越", "首都圏", "北陸",
    "中部圏", "近畿圏", "中国", "四国", "九州・沖縄",
]


class ReinsMonthlyTest(unittest.TestCase):
    def test_published_months_have_documented_series_and_units(self):
        for month, (digest, national_values) in MONTHS.items():
            with self.subTest(month=month):
                report = json.loads((reins.DESTINATION / f"{month}.json").read_text("utf-8"))
                self.assertEqual(report["month"], month)
                self.assertTrue(report["source_url"].endswith(f"/bukken26{month[-2:]}.pdf"))
                self.assertEqual(report["source_sha256"], digest)
                self.assertEqual(report["source_attribution"],
                                 "出典：公益財団法人不動産流通推進センター「指定流通機構の物件動向」")
                self.assertIn("（件）", report["methodology"]["contract_count"])
                self.assertIn("（万円）", report["methodology"]["average_price_man_yen"])
                self.assertIn("（％）", report["methodology"]["yoy_pct"])
                regions = report["regions"]
                self.assertEqual(list(regions), REGION_NAMES)
                prefectures = [name for block in regions.values() for name in block]
                self.assertEqual(len(prefectures), 47)
                self.assertEqual(len(set(prefectures)), 47)
                self.assertEqual(regions["首都圏"], ["東京都", "千葉県", "埼玉県", "神奈川県"])
                self.assertIn("新潟県", regions["北関東・甲信越"])
                self.assertEqual(list(report["series"]), ["existing_condominium", "existing_detached_house"])
                for series, (count, price) in zip(report["series"].values(), national_values, strict=True):
                    rows = series["rows"]
                    self.assertEqual([row["region"] for row in rows], ["全国", *REGION_NAMES])
                    self.assertEqual(rows[0]["contract_count"], count)
                    self.assertEqual(rows[0]["average_price_man_yen"], price)
                    self.assertEqual(sum(row["contract_count"] for row in rows[1:]), count)
                    for row in rows:
                        for field in ("contract_count", "average_price_man_yen"):
                            self.assertIs(type(row[field]), int)
                            self.assertGreater(row[field], 0)
                        for field in ("contract_count_yoy_pct", "average_price_yoy_pct"):
                            self.assertIs(type(row[field]), float)
                            self.assertEqual(round(row[field], 2), row[field])

    def test_regional_parser_rejects_mixed_months_changed_units_and_missing_rows(self):
        label = "既存マンション"
        table = (
            f"R8.11月の地域別の{label}成約物件動向\n"
            "成約物件価格 前年同月比 成約物件数 前年同月比\n"
            "地域 (%) (%)\n(万円) (件)\n"
            "全国 3,823 -7.21 20 -19.18\n"
            + "".join(f"{region} 1,500 2.00 2 0.00\n" for region in REGION_NAMES)
        )
        month = reins.parse_month("2026-11")
        rows = reins.regional_table([table], label, month)
        self.assertEqual(rows[0]["average_price_man_yen"], 3823)
        for bad_table, error in (
            (table.replace("R8.11", "R8.10"), "年月"),
            (table.replace("(万円)", "(千円)"), "単位"),
            (table.replace("北海道 1,500 2.00 2 0.00\n", ""), "行が不足"),
            (table.replace("20 -19.18", "21 -19.18"), "合計"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                reins.regional_table([bad_table], label, month)
