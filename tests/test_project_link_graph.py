from copy import deepcopy
from hashlib import sha256
from itertools import permutations
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from project_links.graph import resolve_graph


def pair(a, b, relation="same"):
    left, right = sorted((a, b))
    if relation == "part":
        relation = "left_part_of_right" if a == left else "right_part_of_left"
    return {"left": left, "right": right, "relation": relation, "reason": "source_evidence",
            "caseId": sha256(f"{left}|{right}".encode()).hexdigest(), "proof": [left, right]}


class ProjectLinkGraphTests(unittest.TestCase):
    def test_empty_and_non_identity(self):
        self.assertEqual(resolve_graph([]), ([], []))
        rows = [pair("a", "b", "hold"), pair("a", "c", "distinct"), pair("b", "c", "related")]
        self.assertEqual(resolve_graph(rows), (rows, []))

    def test_complete_clique_rename_and_stable_id(self):
        rows = [pair("a", "b"), pair("b", "c", "renamed"), pair("a", "c"), pair("d", "e")]
        expected = resolve_graph(rows)
        for order in permutations(rows):
            self.assertEqual(resolve_graph(list(order)), expected)
        _, groups = expected
        self.assertEqual([g["members"] for g in groups], [["a", "b", "c"], ["d", "e"]])
        self.assertRegex(groups[0]["id"], r"^project-[0-9a-f]{24}$")
        self.assertNotEqual(groups[0]["id"], groups[1]["id"])
        rows[1]["relation"] = "same"
        self.assertEqual(resolve_graph(rows[:-1])[1], groups[:1])
        self.assertNotEqual(resolve_graph(rows[:1])[1][0]["id"], groups[0]["id"])

    def test_chain_missing_or_conflicting_edge_never_merges(self):
        for relation in (None, "hold", "related", "distinct", "part"):
            with self.subTest(relation=relation):
                raw = [pair("a", "b"), pair("b", "c", "renamed"), pair("x", "y")]
                if relation:
                    raw.append(pair("a", "c", relation))
                saved = deepcopy(raw)
                rows, groups = resolve_graph(raw)
                self.assertEqual(raw, saved)
                self.assertEqual([g["members"] for g in groups], [["x", "y"]])
                by_pair = {(r["left"], r["right"]): r for r in rows}
                for item in raw[:2]:
                    held = by_pair[item["left"], item["right"]]
                    self.assertEqual(held, {**item, "relation": "hold", "reason": "incomplete_identity",
                                            "proposedRelation": item["relation"]})
                if relation:
                    self.assertEqual(by_pair["a", "c"], raw[-1])
                self.assertEqual(resolve_graph(rows), (rows, groups))
                rows[0]["proof"].clear()
                self.assertEqual(raw, saved)

    def test_pending_attachment_does_not_remove_the_official_pair(self):
        direct = {**pair("a", "b"), "mode": "rule"}
        extra = {**pair("c", "a"), "mode": "ai"}
        for link in ("hold", "distinct", "related"):
            cases, groups = resolve_graph([direct, extra, {**pair("c", "b", link), "mode": "ai"}])
            self.assertEqual(groups, resolve_graph([direct])[1])
            self.assertEqual(cases[1]["reason"], "incomplete_identity")
            self.assertEqual(cases[1]["relation"], "hold")
        _, all_confirmed = resolve_graph([direct, extra, {**pair("c", "b"), "mode": "ai"}])
        self.assertEqual(all_confirmed[0]["members"], ["a", "b", "c"])

    def test_umbrella_project_and_siblings_stay_separate(self):
        parent = "mlit-urban-certifications:34"
        a, b = "osaka-city-eia:city-42", "osaka-city-eia:city-43"
        parts = [pair(a, parent, "part"), pair(b, parent, "part")]
        rows, groups = resolve_graph(parts + [pair(a, b)])
        self.assertEqual(groups, [])
        self.assertEqual(rows[:2], parts)
        self.assertEqual(rows[2]["relation"], "hold")
        self.assertEqual(rows[2]["reason"], "separate_parts")

    def test_parent_aliases_are_one_parent(self):
        rows = [pair("a", "b"), pair("c", "a", "part"), pair("c", "b", "part")]
        resolved, groups = resolve_graph(rows)
        self.assertEqual(resolved, rows)
        self.assertEqual([g["members"] for g in groups], [["a", "b"]])

    def test_multiple_parents_only_affect_the_ambiguous_child(self):
        rows = [pair("b", "a", "part"), pair("b", "c", "part"), pair("d", "c", "part")]
        result, groups = resolve_graph(rows)
        self.assertEqual(groups, [])
        for item, original in zip(result[:2], rows[:2]):
            self.assertEqual(item["reason"], "multiple_parents")
            self.assertEqual(item["proposedRelation"], original["relation"])
            self.assertEqual(item["relation"], "hold")
        self.assertEqual(result[2], rows[2])

    def test_aliases_cannot_override_a_negative_relation(self):
        for relation in ("part", "related"):
            rows = [pair("a", "b"), pair("a", "c", "distinct"), pair("b", "c", relation)]
            result, _ = resolve_graph(rows)
            self.assertEqual(result[:2], rows[:2])
            self.assertEqual(result[2]["reason"], "conflicting_relations")
            self.assertEqual(result[2]["relation"], "hold")

    def test_cycle_with_incoming_branch_and_unrelated_group(self):
        branch = pair("a", "b", "part")
        cycle = [pair("b", "c", "part"), pair("c", "d", "part"), pair("d", "b", "part")]
        rows, groups = resolve_graph([branch, *cycle, pair("x", "y")])
        self.assertEqual(rows[0], branch)
        for item in rows[1:4]:
            self.assertEqual((item["relation"], item["reason"]), ("hold", "part_cycle"))
        self.assertEqual([g["members"] for g in groups], [["x", "y"]])

    def test_cycle_created_by_collapsing_an_ancestor(self):
        rows = [pair("a", "b", "part"), pair("b", "c", "part"), pair("a", "c", "renamed")]
        result, groups = resolve_graph(rows)
        self.assertEqual(groups, [])
        self.assertEqual({r["relation"] for r in result}, {"hold"})
        self.assertEqual({r["reason"] for r in result}, {"part_cycle"})

    def test_rejected_aliases_can_reveal_multiple_parents(self):
        rows = [pair("a", "b"), pair("a", "c", "part"), pair("c", "b", "part"),
                pair("d", "a", "part"), pair("d", "b", "part")]
        result, groups = resolve_graph(rows)
        self.assertEqual(groups, [])
        self.assertEqual([r["reason"] for r in result if r["right"] == "d"], ["multiple_parents"] * 2)
        self.assertEqual(resolve_graph(result), (result, groups))

    def test_multiple_parents_cannot_mask_an_ancestor_cycle(self):
        rows = [pair("a", "b"), pair("a", "c", "part"), pair("c", "b", "part"),
                pair("c", "d", "part"), pair("x", "y", "part")]
        result, groups = resolve_graph(rows)
        self.assertEqual(groups, [])
        self.assertEqual({r["relation"] for r in result[:-1]}, {"hold"})
        self.assertEqual(result[-1], rows[-1])
        self.assertEqual(resolve_graph(result), (result, groups))

    def test_long_chain_is_iterative(self):
        rows = [pair(f"n:{i:04}", f"n:{i+1:04}", "part") for i in range(1500)]
        self.assertEqual(resolve_graph(rows), (rows, []))

    def test_rebuild_drops_identity_after_evidence_changes(self):
        self.assertTrue(resolve_graph([pair("a", "b")])[1])
        self.assertFalse(resolve_graph([pair("a", "b", "hold")])[1])
        self.assertFalse(resolve_graph([])[1])


if __name__ == "__main__":
    unittest.main()
