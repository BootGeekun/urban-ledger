import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from review_nursery_indexes import FIELDS, inspect, kind


def csv(records, headings=FIELDS):
    return ("\n".join(",".join(r) for r in [headings, *records]) + "\n").encode("utf-8-sig")


class Admission(unittest.TestCase):
    first = ["131199", "1", "区", "131199S1", "検証園", "3", "3歳先行", "50"]

    def test_rounds_do_not_count_as_facilities_or_probabilities(self):
        second = [*self.first[:6], "3歳一般", "非公開"]
        result = inspect(csv([self.first, second]))
        self.assertEqual(len(result["classes"]), 2)
        self.assertEqual((result["splitPairs"], result["facilityAgePairs"], result["idReuse"]), (1, 1, 1))
        self.assertIsNone(result["eligibilityRate"])
        self.assertEqual(result["state"], "review")
        self.assertIn("intake-year-unconfirmed", result["reasons"])
        self.assertSetEqual(
            set(k for x in result["classes"] for k in x["status"]), {"numeric", "withheld"}
        )

    def test_column_position_can_change_while_typo_cannot_be_inferred(self):
        record = self.first[::-1]
        result = inspect(csv([record], FIELDS[::-1]))
        self.assertTrue(result["columnOrderChanged"])
        for name in ("最低入居指数", "年齢", "最低入所指数（世帯）"):
            wrong = (*FIELDS[:-1], name)
            blocked = inspect(csv([self.first], wrong))
            self.assertEqual(blocked["reasons"], ["review-heading"])
            self.assertNotIn("classes", blocked)

    def test_intervals_missing_and_no_intake_never_become_zero(self):
        markers = (
            "0",
            "１００以上１０５未満",
            "28以下",
            "非公開",
            "",
            "-",
            "?",
            "新規受入れなし",
            "欠員あり",
            "１次選考での希望者はすべて入園",
        )
        self.assertEqual(
            list(map(kind, markers)),
            [
                "numeric",
                "bound",
                "bound",
                "withheld",
                "blank",
                "dash",
                "unresolved",
                "noIntake",
                "vacancy",
                "allFirstRound",
            ],
        )
        with self.assertRaises(ValueError):
            inspect(csv([self.first, ["131200", "2", "別の区", "131200s", "別園", "1", "1歳", "40"]]))
