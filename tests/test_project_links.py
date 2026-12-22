"""Regression cases for identities and the consequences of missing or ambiguous evidence."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from insights.projects import check_evidence
from project_links.graph import resolve_graph
from project_links.matching import _evidence, _same_place, make_cases
from project_links.provider import Voter, request_id
from project_links.records import inventory
from project_links.report import build_report
from project_links.review import review
from project_link_fixture import frozen_inventory


def answer(payload, relation):
    data = json.loads(payload["input"])
    basis = {"same": "name_site", "rail": "rail", "renamed": "former", "related": "context",
             "a_part_of_b": "block", "b_part_of_a": "block", "distinct": "separate", "hold": "uncertain"}
    return {"relation": "same" if relation == "rail" else relation, "basis": basis[relation],
            **{k.lower() + "Title": v["title"] for k, v in data.items()},
            **{k.lower() + "Place": v["places"][0] for k, v in data.items()}}


class Votes:
    """Offline adapter. The two readers must never receive one another's answers."""

    def __init__(self, *relations, edit=None):
        self.answers = iter(relations)
        self.requests = []
        self.edit = edit

    def vote(self, case_id, role, payload):
        self.requests.append((role, payload))
        response = {"status": "saved", "answer": answer(payload, next(self.answers)),
                    "requestId": request_id(case_id, role, payload)}
        if self.edit:
            self.edit(response)
        return response


class AdoptedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = frozen_inventory()
        cls.rows = cls.data["records"]
        cls.cases = {(c["left"], c["right"]): c for c in make_cases(cls.rows)}

    def case(self, a, b):
        return self.cases[tuple(sorted([a, b]))]

    def test_offline_run_is_deterministic_without_key_or_network(self):
        with patch("draft_regional_insight.request_once", side_effect=AssertionError()):
            data = inventory(ROOT)
            report = build_report(data, Voter(None))
        self.assertEqual(report["visibility"], "private_review")
        self.assertEqual(report["summary"]["voteStates"].get("not_requested", 0),
                         report["summary"]["aiPairs"] + report["summary"]["compoundLocations"])
        self.assertEqual(report, build_report(
            {**data, "records": dict(reversed(list(data["records"].items())))}, Voter(None)
        ))
        # The private links can be consumed by the existing evidence verifier.
        for proof in report["evidence"].values():
            state = check_evidence(proof, ROOT, None, datetime.max.replace(tzinfo=timezone.utc))
            self.assertEqual(state, {"state": "pinned"})

    def test_change_number_and_succession_have_different_meanings(self):
        self.assertEqual(self.case("tokyo-eia:1", "tokyo-eia:20")["reason"], "official_revision")
        self.assertEqual(self.case("tokyo-eia:2", "tokyo-eia:109")["relation"], "related")

    def test_prefecture_register_titles_are_candidates_not_proof(self):
        city, pref = ([r for r in self.rows.values() if r["source"] == source]
                      for source in ("osaka-city-eia", "osaka-pref-eia"))
        exact = [(a, b) for a in city for b in pref if a["title"] == b["title"]]
        self.assertGreaterEqual(len(exact), 7)
        for a, b in exact:
            case = self.case(a["key"], b["key"])
            self.assertEqual(review(case, self.rows, Voter(None))["relation"], "hold")
        repeated = [r for r in self.rows.values() if r["title"] == "用途地域の変更"]
        self.assertGreaterEqual(len(repeated), 5)
        self.assertFalse(any(self.cases.get((a["key"], b["key"])) for a in repeated for b in repeated))

    def test_parent_town_and_chome_references_do_not_double_count_akasaka(self):
        keys = ["mlit-urban-certifications:52", "tokyo-eia:287", "mlit-urban-certifications:160", "tokyo-eia:371"]
        rows = {key: self.rows[key] for key in keys}
        report = build_report({**self.data, "records": rows}, Votes("same", "same", "same", "same"))
        area = report["areas"]["town-2025-13103-0220"]
        self.assertEqual(len(area["rootsWithDirectLocation"]), 1)
        self.assertEqual(len(area["rootsWithChildLocation"]), 2)
        self.assertEqual(area["locatedRoots"], report["linkedRoots"])
        self.assertEqual(len(area["locatedRoots"]), 2)
        self.assertEqual(area["siteRecords"].count("tokyo-eia:371"), 1)

    def test_generation_or_competing_block_cannot_be_voted_away(self):
        for left, right, reason in (
            ("tokyo-eia:215", "tokyo-eia:383", "same_register_collision"),
            ("mlit-urban-certifications:49", "osaka-city-eia:city-44", "competing_registration"),
            ("osaka-city-eia:city-4", "osaka-pref-eia:guideline-planning-6", "different_scope"),
        ):
            decision = review(self.case(left, right), self.rows, Votes())
            self.assertEqual((decision["relation"], decision["reason"]), ("hold", reason))

    def test_unparenthesized_suffix_is_a_competing_registration_too(self):
        a, b, part = "mlit-urban-certifications:49", "osaka-city-eia:city-44", "mlit-urban-certifications:69"
        for suffix in ("西地区", "（西地区）", "第二期", "(Ⅱ期)", "A棟", "第二工区"):
            records = {k: self.rows[k] for k in (a, b)}
            records[part] = dict(self.rows[a], key=part, title=self.rows[a]["title"] + suffix)
            d = next(c for c in make_cases(records) if (c["left"], c["right"]) == (a, b))
            self.assertEqual((d["mode"], d["reason"], d["competingRecords"]),
                             ("rule", "competing_registration", [part]))

    def test_blind_reverse_order_and_directional_parts(self):
        parent, child = "mlit-urban-certifications:133", "osaka-city-eia:city-50"
        voter = Votes("b_part_of_a", "a_part_of_b")
        decision = review(self.case(parent, child), self.rows, voter)
        self.assertEqual(decision["relation"], "right_part_of_left")
        self.assertEqual([role for role, _ in voter.requests], ["analyst", "skeptic"])
        first, second = [json.loads(p["input"]) for _, p in voter.requests]
        self.assertEqual(first, {"A": second["B"], "B": second["A"]})
        for _, payload in voter.requests:
            self.assertFalse(payload["store"])
            self.assertFalse(payload["tools"])
            self.assertNotIn("https://", payload["input"])
            self.assertNotIn("caseId", payload["input"])
        self.assertEqual(self.case(child, "osaka-city-eia:city-51")["relation"], "distinct")
        self.assertEqual(self.case("mlit-urban-certifications:83", "tokyo-eia:310")["relation"], "left_part_of_right")
        self.assertEqual(self.case("mlit-urban-certifications:85", "tokyo-eia:310")["relation"], "left_part_of_right")
        self.assertEqual(self.case("mlit-urban-certifications:34", "osaka-city-eia:city-42")["relation"], "right_part_of_left")

    def test_distinct_locations_and_town_exclusions(self):
        a = self.rows["osaka-city-eia:city-49"]
        self.assertFalse(_same_place(a, {**a, "municipalities": ["27127"]}))
        self.assertTrue(_same_place(a, self.rows["osaka-naniwasuji:project"]))
        self.assertNotIn("27127", self.rows["mlit-urban-certifications:34"]["municipalities"])
        self.assertEqual(self.rows["tokyo-eia:382"]["municipalities"], ["13108"])
        self.assertTrue(all(loc["relation"] == "endpoint" for loc in self.rows["tokyo-eia:382"]["locations"]))

    def test_rail_proof_is_bound_to_named_line_and_terminals(self):
        row, route = self.rows["tokyo-eia:382"], self.rows["tokyo-yurakucho:project"]
        self.assertEqual(_evidence(row, route)[2], "rail_endpoints")
        self.assertEqual(_evidence(row, {k: v for k, v in route.items() if k != "routeHeading"})[1], "hold")
        for altered in ("南北線延伸（豊洲～住吉）", row["title"] + "第二工区",
                        row["title"].replace("８", "９"), row["title"].replace("住吉", "東陽町")):
            self.assertEqual(_evidence({**row, "title": altered}, route)[1], "hold")

    def test_scope_after_a_nested_former_name_is_never_stripped(self):
        cert = self.rows["mlit-urban-certifications:152"]
        current = self.rows["tokyo-eia:375"]
        self.assertEqual(_evidence(cert, current)[1], "same")
        for suffix in ("（第二工区）", "（第2期）", "（北地区）"):
            renamed = dict(current, title=current["title"] + suffix)
            self.assertEqual(_evidence(cert, renamed)[1], "hold")

    def test_a_common_site_stem_is_not_proof_of_a_parent(self):
        parent = self.rows["mlit-urban-certifications:133"]
        part = self.rows["osaka-city-eia:city-50"]
        for suffix in ("更新計画", "建替事業", "土地区画整理事業", "地区計画の変更"):
            changed = dict(parent, title=parent["title"].replace("開発事業", suffix))
            self.assertEqual(_evidence(changed, part)[1], "hold", suffix)

    def test_separate_phases_remain_navigable_without_merging(self):
        i, ii, extension = ["osaka-city-eia:city-" + k for k in ("4", "12", "46")]
        for a, b in ((i, ii), (i, extension), (ii, extension)):
            result = review(self.case(a, b), self.rows, Votes())
            self.assertEqual((result["relation"], result["reason"]), ("related", "separate_phases"))

    def test_underlying_decision_remains_reversible(self):
        parent, child = "mlit-urban-certifications:133", "osaka-city-eia:city-50"
        group = lambda keys: {**self.data, "records": {k: self.rows[k] for k in keys}}
        report = build_report(group([parent, child]), Votes("b_part_of_a", "a_part_of_b"))
        self.assertEqual(len(report["linkedRoots"]), 1)
        root = report["nodes"][report["linkedRoots"][0]]
        self.assertEqual(root["members"], [parent])
        self.assertEqual(report["nodes"][root["parts"][0]]["members"], [child])
        self.assertNotIn("rootsWithDirectLocation", report["areas"]["27127"])
        self.assertEqual(report["areas"]["27100"]["rootsWithDirectLocation"], report["linkedRoots"])
        self.assertEqual(build_report(group([child]), Votes())["linkedRoots"], [])

    def test_only_disagreement_triggers_a_third_call(self):
        case = self.case("mlit-urban-certifications:35", "osaka-city-eia:city-40")
        self.assertEqual(review(case, self.rows, Votes("same", "same"))["reason"], "independent_agreement")
        votes = Votes("same", "hold", "same")
        result = review(case, self.rows, votes)
        self.assertEqual(result["relation"], "same")
        self.assertEqual(result["reason"], "adjudicated")
        self.assertEqual(votes.requests[2][0], "arbiter")
        self.assertNotEqual(votes.requests[2][1]["model"], votes.requests[0][1]["model"])
        for answers in [("hold", "hold"), ("hold", "same", "distinct"), ("rail", "rail")]:
            self.assertEqual(review(case, self.rows, Votes(*answers))["relation"], "hold")

    def test_votes_cannot_exceed_documented_scope(self):
        for left, right in (("mlit-urban-certifications:133", "osaka-city-eia:city-51"),
                            ("mlit-urban-certifications:164", "tokyo-eia:368")):
            result = review(self.case(left, right), self.rows, Votes("same", "same"))
            self.assertEqual((result["relation"], result["reason"]), ("hold", "unsupported_relation"))

    def test_invalid_vote_cannot_trigger_adjudication(self):
        case = self.case("mlit-urban-certifications:35", "osaka-city-eia:city-40")
        for edit in (lambda r: r.update(requestId="another-pair"),
                     lambda r: r["answer"].update(aPlace="not in the input"),
                     lambda r: r["answer"].update(bTitle="別の工事"),
                     lambda r: r["answer"].update(url="unverified"),
                     lambda r: r["answer"].update(relation=["same"]),
                     lambda r: r["answer"].update(basis="arbitrary")):
            result = review(case, self.rows, Votes("same", edit=edit))
            self.assertEqual((result["relation"], result["reason"]), ("hold", "invalid_vote"))
        rows = deepcopy({k: self.rows[k] for k in (case["left"], case["right"])})
        rows[case["left"]]["title"] = "https://example.invalid/"
        self.assertEqual(review(case, rows, Votes())["reason"], "unsafe_evidence")

    def test_one_identity_edge_cannot_conceal_duplicate_decisions(self):
        case = self.case("tokyo-eia:1", "tokyo-eia:20")
        for invalid in ({**case, "relation": "distinct"}, {**case, "right": case["left"]},
                        {**case, "left": case["right"], "right": case["left"]}):
            with self.assertRaises(ValueError):
                resolve_graph([case, invalid])
