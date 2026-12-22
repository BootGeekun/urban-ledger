"""The legal stage, dates, type and extent must refer to the same work."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from discovery_osaka import CITY_EIA, PREF_EIA
from project_links.matching import make_cases
from project_links.provider import request_id
from project_links.review import review


def assessment(source, title, **fields):
    key = source + ":test"
    return {"key": key, "source": source, "title": title, "kind": "assessment", "fingerprint": key,
            "fields": fields, "coverage": ["27100" if source == CITY_EIA else "27000"], "cities": [],
            "municipalities": [], "locations": []}


def compare(city, pref, basis=None, *, broken=False):
    class Independent:
        def vote(self, key, role, payload):
            if not basis:
                raise AssertionError("Should not request a decision")
            cards = json.loads(payload["input"])
            answer = {"relation": "same", "basis": basis}
            for side, card in cards.items():
                answer[side.lower() + "Title"] = card["title"]
                answer[side.lower() + "Proof"] = card["proof"]
            if broken:
                answer["aProof"] += " / 追加"
            return {"status": "saved", "requestId": request_id(key, role, payload), "answer": answer}

    rows = {city["key"]: city, pref["key"]: pref}
    [case] = make_cases(rows)
    return review(case, rows, Independent())


class AssessmentTests(unittest.TestCase):
    def setUp(self):
        self.city = assessment(CITY_EIA, "（仮称）淀川左岸線延伸部", projectType="道路", **{
            "detail.facts.title": "（仮称）淀川左岸線延伸部",
            "detail.facts.submissionDates.方法書送付": "2012-12-25",
            "detail.facts.submissionDates.準備書送付": "2015-09-24",
            "detail.facts.submissionDates.評価書送付": "2016-11-01"})
        self.pref = assessment(PREF_EIA, "淀川左岸線延伸部", projectType="道路", **{
            "stageDates.方法書受理": "2012-12-25", "stageDates.準備書受理": "2015-09-24",
            "stageDates.評価書受理": "2016-11-07"})

    def test_independent_stage_proofs_preserve_different_dispatch_and_receipt(self):
        result = compare(self.city, self.pref, "procedure")
        self.assertEqual(result["relation"], "same")
        for vote in result["votes"]:
            self.assertIn("評価書送付 2016-11-01", vote["leftProof"])
            self.assertIn("評価書受理 2016-11-07", vote["rightProof"])
        self.assertEqual(compare(self.city, self.pref, "scale")["relation"], "hold")
        self.assertEqual(compare(self.city, self.pref, "procedure", broken=True)["reason"], "invalid_vote")

    def test_reversed_late_rounded_repeated_or_wrong_stage_is_not_evidence(self):
        for change in ({"stageDates.評価書受理": "2016-10-31"}, {"stageDates.評価書受理": "2016-12-01"},
                       {"stageDates.方法書受理": "2012-12"}, {"stageDates.評価書受理": "2016-11-31"},
                       {"stageDates.準備書受理": "2015-09-25"}, {"stageDates.準備書受理": "2012-12-25"},
                       {"projectType": "鉄道"}):
            other = deepcopy(self.pref)
            other["fields"].update(change)
            self.assertEqual(compare(self.city, other)["relation"], "hold", change)
        for change in ({"detail.facts.title": "別事業"}, {"detail.facts.submissionDates.評価書提出": "2016-11-01"}):
            other = deepcopy(self.city)
            other["fields"].update(change)
            self.assertEqual(compare(other, self.pref)["relation"], "hold", change)

    def test_prefecture_detail_cannot_describe_a_different_generation(self):
        other = deepcopy(self.pref)
        for detail in ("【アセス法】淀川左岸線建設事業（I期）", "【アセス法】淀川左岸線延伸部（北側のみ）"):
            other["fields"]["detail.facts.title"] = detail
            self.assertEqual(compare(self.city, other)["reason"], "detail_conflict")
        other["fields"]["detail.facts.title"] = "【アセス法】淀川左岸線延伸部の事後調査等（令和6年1月以降）"
        self.assertEqual(compare(self.city, other, "procedure")["relation"], "same")

    def test_matching_dates_never_overrule_different_places(self):
        a = {**self.city, "municipalities": ["27104"], "cities": ["27100"]}
        b = {**self.pref, "municipalities": ["27144"], "cities": ["27140"]}
        self.assertEqual(compare(a, b)["relation"], "hold")

    def test_phase_length_preserves_unspecified_or_different_phase(self):
        city = assessment(CITY_EIA, "淀川左岸線建設事業（II期）", projectType="道路", scaleNote="長さ 4.3キロメートル")
        pref = assessment(PREF_EIA, "淀川左岸線（2期）", scaleNote="道路の建設 4車線、延長 4.3キロメートル")
        self.assertEqual(compare(city, pref, "scale")["relation"], "same")
        conflict = deepcopy(city)
        conflict["fields"]["detail.facts.title"] = "淀川左岸線建設事業（I期）"
        self.assertEqual(compare(conflict, pref)["reason"], "detail_conflict")
        for name in ("淀川左岸線", "淀川左岸線（1期）", "淀川左岸線延伸部"):
            self.assertEqual(compare(city, dict(pref, title=name))["relation"], "hold")
        for note in ("道路の建設 延長 約4.3キロメートル", "道路の建設 延長 4.4キロメートル"):
            self.assertEqual(compare(city, dict(pref, fields={"scaleNote": note}))["relation"], "hold")

    def test_same_title_with_non_comparable_units_is_not_a_match(self):
        title = "大阪市環境事業局西淀工場建替事業"
        city = assessment(CITY_EIA, title, projectType="廃棄物処理施設（ごみ処理施設）", scaleNote="処理能力 一日あたり600トン")
        pref = assessment(PREF_EIA, title, scaleNote="廃棄物処理施設の建設 処理能力 1日あたり600トン")
        self.assertEqual(compare(city, pref, "scale")["relation"], "same")
        dated = deepcopy(city)
        dated["fields"]["detail.facts.submissionDates.評価書送付"] = "2026-04-03"
        pref["fields"]["stageDates.評価書受理"] = "1991-02"
        self.assertEqual(compare(dated, pref)["relation"], "hold")
        for unit in ("毎時600トン", "1日あたり600万トン", "1日あたり約600トン", "1日あたり500トン"):
            pref["fields"]["scaleNote"] = "廃棄物処理施設の建設 処理能力 " + unit
            self.assertEqual(compare(city, pref)["relation"], "hold")


if __name__ == "__main__":
    unittest.main()
