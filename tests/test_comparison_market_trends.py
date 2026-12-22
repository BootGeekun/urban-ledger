"""Market interpretation must be as precise as the underlying, unrevised months."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from insight_comparisons import market
from insight_comparisons.sources import KINKI, MONTHLY, PRICE, VOLUME


class Ledger:
    """Keep seasons unequal. A ratio of averages must differ from an average of ratios."""

    def __init__(self, end="2026-08", code="27000"):
        name, series, self.source = market.MARKETS[code]
        self.code = code
        previous, current = int(end[:4]) - 1, int(end[:4])
        self.months = [
            f"{y - (m <= 0)}-{(m - 1) % 12 + 1:02d}" for y in (previous, current)
            for m in range(int(end[-2:]) - 5, int(end[-2:]) + 1)
        ]
        self.prices = [100, 120, 80, 100, 100, 100, 110, 125, 95, 102, 110, 103]
        self.volumes = [120] * 6 + [114, 114, 114, 115, 120, 119]
        self.sales = [200, 100, 300, 150, 200, 100, 180, 90, 270, 135, 190, 98]
        self.headers = {}
        for key, values in [(PRICE, self.prices), (VOLUME, self.volumes)]:
            price = key == PRICE
            rows = [
                dict(month=m, sampleCount=20, index=n) if price else
                dict(month=m, values={"condo": dict(sampleCount=30, seasonallyAdjustedIndex=n)})
                for m, n in zip(self.months, values)
            ]
            self.headers[key] = dict(
                dataset=key, baseYear=2010, baseIndex=100, frequency="monthly", through=end,
                seasonalAdjustment="original" if price else "seasonally-adjusted",
                source=f"https://www.mlit.go.jp/{key}",
                series=[dict(name="北海道地方" if code == "01000" else name,
                             prefectureCodes=[code[:2]], code=series, rows=rows)],
            )
        self.headers[KINKI] = dict(through="2027-11", sourceUrl="https://www.kinkireins.or.jp/monthlyreport/")
        self.headers[MONTHLY] = dict(through="2027-11", reportsByMonth={m: m for m in self.months},
                                     reports={m: dict(month=m, url=f"https://www.retpc.jp/{m}.pdf") for m in self.months})
        self.reins = {
            KINKI: dict(name=name, frequency="month", columns=["station", "propertyType", "stage", "period", "count"],
                        rows=[["", "condo", "contract", m, n] for m, n in zip(self.months, self.sales)]),
            MONTHLY: dict(areaName=name, rows=[dict(month=m, existing_condominium=dict(contract_count=n))
                                               for m, n in zip(self.months, self.sales)]),
        }

    def rows(self, dataset):
        if dataset in (PRICE, VOLUME):
            return self.headers[dataset]["series"][0]["rows"]
        return self.reins[dataset]["rows"]

    def manifest(self, dataset):
        return self.headers[dataset]

    def indexed(self, dataset, code):
        assert self.source == dataset and self.code[:2] == code
        return self.reins[dataset]

    def document(self):
        return market.comparison(self, self.code)


class MarketTrendsTests(unittest.TestCase):
    def test_monthly_facts_survive_and_all_windows_use_the_matched_month(self):
        ledger = Ledger()
        doc = ledger.document()
        price, volume, count, p, v, c = doc["evidence"]
        self.assertEqual([p["id"], v["id"], c["id"]],
                         ["condo_price_trend", "condo_volume_trend", "condo_contract_trend"])
        for x, y in [(price, p), (volume, v), (count, c)]:
            self.assertEqual(x["period"], "2025-08/2026-08")
            self.assertEqual(y["period"], "2026-03/2026-08")
            self.assertEqual(x["dataset"], y["dataset"])
            self.assertEqual(x["values"]["before"], y["values"]["before6"])
            self.assertEqual(x["values"]["after"], y["values"]["after6"])
        self.assertEqual(p["values"]["earlyBefore"], 100)
        self.assertEqual(p["values"]["earlyAfter"], 110)
        self.assertEqual(p["values"]["earlyChangePercent"], 10)
        self.assertEqual(p["values"]["lateChangePercent"], 5)
        self.assertEqual(p["values"]["halfAfter"], 107.5)
        self.assertEqual(p["values"]["halfChangePercent"], 7.5)
        self.assertEqual(v["values"]["beforeSample6"], 30)
        self.assertEqual(v["values"]["afterSample6"], 30)
        self.assertEqual(v["values"]["halfAfter"], 116)
        self.assertEqual(v["values"]["halfChangePercent"], -3.333333)
        self.assertEqual(c["values"]["earlyBefore"], 600)
        self.assertEqual(c["values"]["lateAfter"], 423)
        self.assertEqual(c["values"]["halfAfter"], 963)
        self.assertEqual(c["values"]["halfChangePercent"], -8.285714)
        self.assertEqual(c["sources"], count["sources"])
        for data in doc["readings"].values():
            self.assertEqual(data["evidence"], [f["id"] for f in doc["evidence"]])
            self.assertIn("3〜5月", data["body"])
            self.assertIn("6〜8月", data["body"])
            self.assertIn("7.5％", data["summary"])
            self.assertNotRegex(data["body"] + data["next"], "分かりません|判断できません|してください")
        self.assertIn("縮小", doc["readings"]["sell"]["title"])
        self.assertNotEqual(doc["readings"]["sell"]["next"], doc["readings"]["buy"]["next"])
        self.assertEqual(doc, market.replay(doc))

    def test_without_a_complete_and_reliable_pair_of_half_years_only_the_month_survives(self):
        for kind, column, value in [
            (PRICE, "sampleCount", 9), (PRICE, "referenceOnly", True), (VOLUME, "referenceOnly", True),
            (PRICE, "index", 0), (VOLUME, "seasonallyAdjustedIndex", float("inf")),
            (VOLUME, "sampleCount", None), (KINKI, 4, 9), (KINKI, 4, True),
        ]:
            with self.subTest(kind=kind, key=column, value=value):
                ledger = Ledger()
                row = ledger.rows(kind)[1]
                if kind == VOLUME:
                    row = row["values"]["condo"]
                row[column] = value
                doc = ledger.document()
                self.assertEqual(len(doc["evidence"]), 3)
                self.assertEqual(doc, market.replay(doc))
        for source in (PRICE, VOLUME, MONTHLY, KINKI):
            ledger = Ledger(code="13000" if source == MONTHLY else "27000")
            del ledger.rows(source)[8]
            doc = ledger.document()
            self.assertEqual(len(doc["evidence"]), 3)
            self.assertNotIn("6か月", doc["readings"]["buy"]["body"])
            self.assertEqual(doc, market.replay(doc))

    def test_the_pre_2025_regime_must_never_enter_a_comparison(self):
        self.assertIsNone(Ledger("2025-12").document())
        for m in ("2026-01", "2026-05"):
            self.assertEqual(len(Ledger(m).document()["evidence"]), 3)
        self.assertEqual(len(Ledger("2026-06").document()["evidence"]), 6)
        cross = Ledger("2027-02").document()
        self.assertEqual(cross["evidence"][3]["period"], "2026-09/2027-02")
        self.assertIn("2027年", cross["readings"]["buy"]["summary"])
        self.assertEqual(cross, market.replay(cross))

    def test_all_four_geographies_use_their_own_issuer_and_revision_links(self):
        for code in ("01000", "13000", "23000"):
            ledger = Ledger(code=code)
            ref = ledger.headers[MONTHLY]["reportsByMonth"]
            ref["2025-03"] = ref["2025-04"]
            doc = ledger.document()
            fact = doc["evidence"][5]
            self.assertEqual(fact["dataset"], MONTHLY)
            self.assertEqual(fact["sources"], [f"https://www.retpc.jp/{m}.pdf" for m in ledger.months[1:]])
            self.assertEqual(doc, market.replay(doc))
        ledger.headers[MONTHLY]["reportsByMonth"]["2026-03"] = "2025-03"
        with self.assertRaises(ValueError):
            ledger.document()

    def test_even_nonterminal_duplicates_and_duplicate_indices_raise(self):
        for source in (PRICE, VOLUME, MONTHLY, KINKI):
            with self.subTest(source=source):
                ledger = Ledger(code="13000" if source == MONTHLY else "27000")
                rows = ledger.rows(source)
                rows.append(deepcopy(rows[3]))
                with self.assertRaises(ValueError):
                    ledger.document()
        ledger = Ledger()
        ledger.headers[VOLUME]["series"] *= 2
        with self.assertRaises(ValueError):
            ledger.document()

    def test_through_is_the_last_common_edition_with_no_backward_search(self):
        for dataset in (PRICE, VOLUME, KINKI):
            with self.subTest(dataset=dataset):
                ledger = Ledger()
                ledger.headers[dataset]["through"] = "2026-07"
                doc = ledger.document()
                self.assertEqual(len(doc["evidence"]), 3)
                self.assertEqual(doc["evidence"][0]["period"], "2025-07/2026-07")
                # If the July observation is absent we cannot silently advance to
                # August, include another region, or fall back to June.
                del ledger.rows(dataset)[-2]
                self.assertIsNone(ledger.document())
        ledger = Ledger()
        ledger.rows(KINKI)[-1][4] = 0
        doc = ledger.document()
        self.assertEqual(len(doc["evidence"]), 3)
        self.assertEqual(doc["evidence"][2]["values"]["after"], 0)
        ledger.rows(VOLUME)[-1]["values"]["condo"]["sampleCount"] = 9
        self.assertIsNone(ledger.document())

    def test_reins_requires_a_valid_count_column_and_a_report_month(self):
        ledger = Ledger()
        ledger.rows(KINKI)[0].pop()
        with self.assertRaises(ValueError):
            ledger.document()
        ledger = Ledger(code="13000")
        ledger.headers[MONTHLY]["reports"][ledger.months[0]]["month"] = None
        with self.assertRaises(ValueError):
            ledger.document()

    def test_opposite_motions_do_not_make_the_partial_period_a_forecast(self):
        for v, counts, direction in [
            (100, [170, 220, 110], "増えて"),
            (150, [140, 180, 90], "減り"),
            (135, [150, 200, 100], "同水準"),
        ]:
            with self.subTest(volume=v, counts=counts):
                ledger = Ledger()
                for price, volume, row, count in zip(ledger.rows(PRICE)[9:], ledger.rows(VOLUME)[9:],
                                                    ledger.rows(KINKI)[9:], counts):
                    price.update(index=92)
                    volume["values"]["condo"]["seasonallyAdjustedIndex"] = v
                    row[4] = count
                doc = ledger.document()
                buy = doc["readings"]["buy"]
                self.assertIn("価格指数は低下", buy["title"])
                self.assertIn(direction, buy["next"])
                self.assertNotRegex(buy["next"], "値上がり|確実|必ず")
                self.assertNotEqual(buy["next"], doc["readings"]["sell"]["next"])
                self.assertEqual(doc, market.replay(doc))

    def test_replay_rejects_changed_windows_and_derived_values(self):
        initial = Ledger().document()
        for i, key, val in [
            (3, "after6", 999), (4, "halfBefore", 111), (5, "lateAfter", 0), (3, "afterSample3", 9),
            (5, "before5", True), (4, "extraKey", 5), (5, "before4", 0), (3, "earlyChangePercent", 0),
        ]:
            with self.subTest(field=key):
                doc = deepcopy(initial)
                doc["evidence"][i]["values"][key] = val
                with self.assertRaises(ValueError):
                    market.replay(doc)
        for i, key, val in [
            (3, "period", "2026-01/2026-08"), (4, "areaName", "東京都"), (5, "dataset", MONTHLY),
            (2, "period", "2025-07/2026-07"), (3, "sources", ["https://www.mlit.go.jp/different"]),
        ]:
            doc = deepcopy(initial)
            doc["evidence"][i][key] = val
            with self.assertRaises(ValueError):
                market.replay(doc)
        del initial["evidence"][4]
        with self.assertRaises(ValueError):
            market.replay(initial)

    def test_a_single_month_cannot_reverse_the_reading_of_a_three_month_window(self):
        ledger = Ledger()
        for n, m in zip(ledger.rows(KINKI)[9:], (100, 90, 112)):
            n[4] = m
        doc = ledger.document()
        self.assertGreater(doc["evidence"][2]["values"]["delta"], 0)
        self.assertLess(doc["evidence"][5]["values"]["lateChangePercent"], 0)
        self.assertNotIn("6か月連続", doc["readings"]["sell"]["next"])


if __name__ == "__main__":
    unittest.main()
