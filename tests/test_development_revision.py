"""Offline examples of review policy. All probabilities below are invented."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from development_drafts import costs, provider, revision, revision_examples


def reply(**scores):
    # Reverse order to ensure question names, not positions, bind the scores.
    return {"answers": [{"name": k, "type": "predicate", "probability": scores.get(k, 0.1)}
                        for k in reversed(revision.QUESTIONS)]}


class RevisionTests(unittest.TestCase):
    def setUp(self):
        self.old = {
            "id": "7", "areaCode": "04101", "version": "earlier",
            "sources": {"市": {"url": "https://example.org/one.pdf", "sha256": "a" * 64}},
            "facts": {
                "route": "【市 p.1】駅から広場を結ぶ屋内通路を整備する計画。",
                "opening": "【市 p.2】店舗の開業は翌春を予定。夜の通行条件は資料で確認できない。",
                "scope": "【市 p.3】隣の会議室は100㎡。",
                "registry": "区全体の人口は前年の1,010人から2026年は1,000人、世帯数は490から500。",
                "activity": "駅の乗降は2024年度に1日あたり5,000人。",
            },
        }
        self.article = {
            "headline": "駅から帰る人は広場に立ち寄るか",
            "plan": "屋内通路と店舗が計画されている。",
            "demand": "帰宅時も通り抜けられれば、夜の買い物の機会が増えるかもしれない。",
            "outlook": "区全体では人口減と世帯増が並ぶ。駅の利用者数だけで来店は見通せない。",
            "check": "閉店後に通れるか、帰宅時間の入店が増えるかを確かめる。",
            "evidence": ["route", "opening", "registry", "activity"],
        }

    def compare(self, **updates):
        new = self.old | {"facts": self.old["facts"] | updates}
        return revision.prepare(self.old, new, self.article)

    def test_no_order_for_unchanged_meaningless_metadata_or_only_new_source_pin(self):
        newer = self.old | {"version": "later", "observedAt": "later"}
        plan = revision.prepare(self.old, newer, self.article)
        self.assertEqual(revision.classify(plan), "unchanged")
        self.assertFalse(plan["factCheck"])
        self.assertIsNone(plan["payload"])
        renamed = revision.prepare(self.old, newer | {"name": "新しい事業名"}, self.article)
        self.assertEqual(renamed["status"], "sources-only")
        self.assertTrue(renamed["factCheck"])
        newer["sources"] = {"市": {"url": "https://example.org/one.pdf", "sha256": "b" * 64}}
        plan = revision.prepare(self.old, newer, self.article)
        self.assertEqual(revision.classify(plan), "sources-only")
        self.assertTrue(plan["sourcesChanged"] and plan["factCheck"])
        self.assertIsNone(plan["payload"])
        with self.assertRaises(costs.DraftError):
            revision.classify(plan, revision.scores(reply(cosmetic=1)))

    def test_same_project_same_area_and_previous_citations_required(self):
        for previous, current, article, status in [
                (None, self.old, self.article, "unavailable"),
                (self.old, None, self.article, "unavailable"),
                (self.old, self.old, None, "no-article"),
                (self.old, self.old, {"verdict": "hold"}, "no-article"),
                (self.old, self.old | {"id": "8"}, self.article, "mismatch"),
                (self.old, self.old | {"areaCode": "04100"}, self.article, "mismatch"),
                (self.old | {"signalKind": "daytime"}, self.old | {"signalKind": "station_passengers"},
                 self.article, "mismatch"),
                (self.old, self.old | {"facts": {}}, self.article, "unavailable"),
                (self.old, self.old, self.article | {"evidence": ["new"]}, "unavailable"),
                (self.old, self.old, self.article | {"evidence": ["route"] * 2}, "unavailable"),
                (self.old, self.old, self.article | {"plan": "https://example.org"}, "unavailable"),
                (self.old, self.old, self.article | {"headline": ""}, "unavailable")]:
            with self.subTest(status=status):
                plan = revision.prepare(previous, current, article)
                self.assertEqual(revision.classify(plan), status)
                self.assertTrue(plan["factCheck"])
                self.assertIsNone(plan["payload"])

    def test_new_rule_can_disprove_a_premise_even_without_changed_citations(self):
        plan = self.compare(hours="【市 p.4】屋内通路は夕方に閉鎖する。")
        self.assertEqual(plan["addedFacts"], ["hours"])
        self.assertFalse(plan["citedChanges"])
        self.assertEqual(revision.classify(plan), "compare")
        scores = revision.scores(reply(premise=0.98))
        self.assertEqual(revision.classify(plan, scores), "revise")
        self.assertTrue(plan["factCheck"])

    def test_same_kind_different_station_or_edition_cannot_reuse_a_comparison(self):
        selector = {"kind": "station_passengers", "stationCode": "000001",
                    "station": "架空駅", "operator": "架空交通", "line": "試験線"}
        old = self.old | {"edition": "fictional-v1", "signalIdentity": selector, "signalKind": selector["kind"]}
        new = old | {"facts": old["facts"] | {"activity": "駅全体の乗降は横ばい。"},
                     "signalIdentity": dict(reversed(list(selector.items())))}
        self.assertEqual(revision.prepare(old, new, self.article)["status"], "compare")
        for variant in [
                *(new | {"signalIdentity": selector | {k: "changed"}} for k in selector),
                new | {"edition": "fictional-v2"},
                *({k: v for k, v in new.items() if k != missing} for missing in ("edition", "signalIdentity"))]:
            for previous, current in [(old, variant), (variant, old)]:
                with self.subTest(previous=previous.get("edition"), current=current.get("signalIdentity")):
                    plan = revision.prepare(previous, current, self.article)
                    self.assertEqual(plan["status"], "mismatch")
                    self.assertTrue(plan["factCheck"])
                    self.assertIsNone(plan["payload"])
        for invalid in [{"edition": None}, {"signalIdentity": None}, {"signalIdentity": {"kind": "daytime"}}]:
            self.assertIsNone(revision.prepare(old | invalid, new | invalid, self.article)["payload"])

    def test_full_delta_and_cited_context_only_no_notes_or_source_metadata(self):
        new = deepcopy(self.old)
        del new["facts"]["activity"]
        new["facts"].update(route="【市 p.1】駅からの屋内通路を取りやめる。",
                            daytime="2020年の昼間人口は区全体で1,500人。")
        article = self.article | {"reason": "内部用メモ"}
        plan = revision.prepare(self.old, new, article)
        self.assertEqual(plan["removedFacts"], ["activity"])
        self.assertEqual(plan["changedFacts"], ["route"])
        self.assertEqual(plan["citedChanges"], ["activity", "route"])
        body = plan["payload"]
        self.assertEqual(body["model"], costs.LUNA)
        self.assertEqual([q["name"] for q in body["questions"]], ["premise", "demand", "demography", "cosmetic"])
        self.assertTrue(all(q["type"] == "predicate" for q in body["questions"]))
        data = body["input"][0]["content"][1]["data"]
        self.assertEqual(data["before"], {k: self.old["facts"][k] for k in ("activity", "route")})
        self.assertEqual(data["after"], {k: new["facts"][k] for k in ("daytime", "route")})
        self.assertEqual(data["shared"], {k: self.old["facts"][k] for k in ("opening", "registry")})
        self.assertEqual(data["article"]["outlook"], article["outlook"])
        self.assertNotRegex(provider.packed(body), "会議室|内部用メモ|example.org|earlier")
        self.assertEqual(revision.classify(plan, revision.scores(reply(demand=0.91))), "revise")

    def test_field_level_citations_identify_direct_corrections_without_exposing_private_notes(self):
        refs = {"headline": ["route"], "plan": ["route", "opening"], "demand": ["route", "activity"],
                "outlook": ["registry", "activity"], "check": ["opening"]}
        article = self.article | {"verdict": "candidate", "citations": refs}
        new = self.old | {"facts": self.old["facts"] | {"activity": "駅の乗降は1日あたり5,100人。"}}
        plan = revision.prepare(self.old, new, article)
        self.assertEqual(plan["affectedFields"], ["demand", "outlook"])
        self.assertNotIn('"citations"', provider.packed(plan["payload"]))
        for bad in [None, refs | {"check": []}, refs | {"plan": ["unknown"]},
                    refs | {"headline": ["route", "scope"]}, refs | {"outlook": ["activity"]}]:
            with self.subTest(citations=bad):
                plan = revision.prepare(self.old, new, article | {"citations": bad})
                self.assertEqual(plan["status"], "unavailable")
                self.assertIsNone(plan["payload"])

    def test_change_in_demography_is_sufficient_but_minor_correction_still_needs_fact_check(self):
        plan = self.compare(registry="2027年の区全体の人口は990人、世帯数も500から480に減った。")
        self.assertEqual(revision.classify(plan, revision.scores(reply(demography=0.9))), "revise")
        for update in [
                {"registry": self.old["facts"]["registry"].replace("1,000人", "1,001人")},
                {"scope": "【市 p.3】隣の会議室は99㎡。"},
                {"opening": self.old["facts"]["opening"].replace("翌春", "翌年の春")}]:
            with self.subTest(keys=list(update)):
                plan = self.compare(**update)
                saved = deepcopy(plan)
                self.assertEqual(revision.classify(plan, revision.scores(reply(cosmetic=0.96))), "low-priority")
                self.assertTrue(plan["factCheck"])
                self.assertEqual(plan, saved)

    def test_inclusive_thresholds_conflicting_evidence_and_uncertainty(self):
        plan = self.compare(usage="店舗に代えて住宅を設ける計画。")
        for demand, cosmetic, expected in [
                (0.70, 0.30, "revise"), (0.30, 0.70, "low-priority"),
                (0.69, 0.02, "review"), (0.31, 1, "review"), (0.98, 0.98, "review"),
                (0.00, 0.00, "review"), (0.50, 0.50, "review")]:
            scores = revision.scores(reply(demand=demand, cosmetic=cosmetic))
            self.assertEqual(revision.classify(plan, scores), expected)

    def test_no_fallback_to_screening_scores_or_incomplete_answers(self):
        rows = reply()["answers"]
        for invalid in [
                None, {}, reply() | {"status": "incomplete"}, reply() | {"error": {}},
                {"answers": rows[:-1]}, {"answers": rows + rows[:1]},
                {"answers": [rows[0] | {"name": "resident"}, *rows[1:]]},
                {"answers": [rows[0] | {"type": "text"}, *rows[1:]]},
                *(reply(demand=v) for v in (None, True, -1, 1.01, float("nan"), float("inf"), "0.9"))]:
            with self.assertRaises(costs.DraftError):
                revision.scores(invalid)
        with self.assertRaises(costs.DraftError):
            revision.classify(self.compare(hours="夜間は閉鎖。"), {"cosmetic": 1})

    def test_normal_full_article_fits_and_oversize_input_is_not_truncated(self):
        # All ten facts are cited. The three regional facts roll forward together.
        common = {k: "計画" * 32 for k in ("cert", "route", "use", "scope", "schedule", "layout", "building")}
        sizes = {"registry": 167, "activity": 150, "daytime": 80}
        old = self.old | {"facts": common | {k: "旧" * n for k, n in sizes.items()}}
        new = self.old | {"facts": common | {k: "新" * n for k, n in sizes.items()}}
        article = {k: "あ" * 120 for k in revision.FIELDS} | {"evidence": list(old["facts"])}
        plan = revision.prepare(old, new, article)
        self.assertEqual(plan["status"], "compare")
        self.assertLessEqual(len(provider.packed(plan["payload"]).encode()) + 1024, costs.STEPS["decide"].inputs)
        new["facts"]["registry"] = "人" * 3000
        plan = revision.prepare(old, new, article)
        self.assertEqual(plan["status"], "too-large")
        self.assertTrue(plan["factCheck"])
        self.assertIsNone(plan["payload"])

    def test_matched_fictional_examples_are_blind_and_change_one_fact_each(self):
        examples = revision_examples.examples()
        expected = {"use": "revise", "delay": "revise", "trend": "revise",
                    "count": "low-priority", "annex": "low-priority", "wording": "low-priority"}
        self.assertEqual({key: result for key, (_, result) in examples.items()}, expected)
        articles, baselines, payloads = set(), set(), set()
        for key, (plan, _) in examples.items():
            with self.subTest(key=key):
                self.assertEqual(plan["status"], "compare")
                self.assertTrue(plan["factCheck"])
                self.assertEqual(len(plan["changedFacts"]), 1)
                self.assertEqual(plan["citedChanges"], [] if key == "annex" else plan["changedFacts"])
                payload = plan["payload"]
                self.assertEqual(len(payload["questions"]), 4)
                data = payload["input"][0]["content"][1]["data"]
                self.assertEqual(data["before"].keys(), data["after"].keys())
                self.assertEqual(list(data["before"]), plan["changedFacts"])
                self.assertIn("試験専用の架空事例", data["shared"]["scope"])
                articles.add(provider.digest(data["article"]))
                for field in revision.FIELDS:
                    self.assertNotRegex(data["article"][field], r"\d")
                old = data["shared"] | data["before"]
                baselines.add(provider.digest({k: old[k] for k in data["article"]["evidence"]}))
                self.assertNotRegex(provider.packed(payload), "revise|low-priority|expected|01999|fictional-v1")
                payloads.add(provider.digest(payload))
        self.assertEqual((len(articles), len(baselines), len(payloads)), (1, 1, len(expected)))
        self.assertEqual(examples, revision_examples.examples())


if __name__ == "__main__":
    unittest.main()
