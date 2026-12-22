"""Check the design and isolation of the fictional comparison, without inference."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from development_drafts import costs, outlook, provider, revision, revision_examples, revision_transfer


class TransferTests(unittest.TestCase):
    def test_six_new_cases_with_predeclared_local_explanations(self):
        cases = revision_transfer.examples()
        self.assertEqual(list(cases), ["birch", "cedar", "elm", "maple", "oak", "pine"])
        self.assertEqual([outcome for _, outcome in cases.values()], ["revise"] * 3 + ["low-priority"] * 3)
        self.assertEqual(cases.keys(), revision_transfer.REASONS.keys())
        earlier = revision_examples.examples()
        self.assertTrue(cases.keys().isdisjoint(earlier))
        sent = {provider.digest(plan["payload"]) for plan, _ in cases.values()}
        self.assertEqual(len(sent), 6)
        self.assertTrue(sent.isdisjoint(provider.digest(plan["payload"]) for plan, _ in earlier.values()))
        self.assertEqual(cases, revision_transfer.examples())

    def test_article_meets_district_checks_and_is_shared_by_six_single_fact_changes(self):
        with patch.object(revision, "prepare", wraps=revision.prepare) as prepare:
            cases = revision_transfer.examples()
        self.assertEqual(prepare.call_count, 6)
        base, _, article = prepare.call_args_list[0].args
        checked = outlook.validate(base | {"edition": outlook.EDITION},
                                   {k: v for k, v in article.items() if k != "evidence"})
        self.assertEqual(checked, article)
        for field in revision.FIELDS:
            self.assertNotRegex(article[field], r"\d")
        for (name, (plan, _)), call in zip(cases.items(), prepare.call_args_list, strict=True):
            with self.subTest(name=name):
                previous, current, prior = call.args
                self.assertEqual((previous, prior), (base, article))
                self.assertEqual(current | {"facts": base["facts"]}, base)
                self.assertEqual(current["facts"].keys(), base["facts"].keys())
                changed = [k for k, text in current["facts"].items() if text != base["facts"][k]]
                self.assertEqual(len(changed), 1)
                self.assertEqual(plan["changedFacts"], changed)
                self.assertEqual(plan["citedChanges"], changed)
                self.assertTrue(plan["factCheck"])
                self.assertEqual(plan["status"], "compare")
                self.assertIn("demand", plan["affectedFields"])

    def test_pairs_hold_citation_context_fixed_across_opposite_outcomes(self):
        cases = revision_transfer.examples()
        for first, second, field in [("birch", "maple", "hours"), ("cedar", "oak", "route"),
                                     ("elm", "pine", "admission")]:
            with self.subTest(field=field):
                a, b = cases[first][0], cases[second][0]
                self.assertEqual(a["changedFacts"], [field])
                self.assertEqual(a["changedFacts"], b["changedFacts"])
                self.assertEqual(a["affectedFields"], b["affectedFields"])
                self.assertNotEqual(cases[first][1], cases[second][1])
                self.assertNotEqual(a["payload"], b["payload"])

    def test_no_labels_reasons_or_study_identifiers_in_model_input(self):
        for name, (plan, _) in revision_transfer.examples().items():
            with self.subTest(name=name):
                text = provider.packed(plan["payload"])
                self.assertLessEqual(len(text.encode()) + 1024, costs.STEPS["decide"].inputs)
                self.assertIn("試験専用の架空事例", text)
                self.assertNotRegex(text, r"revise|low-priority|expected|fictionalharbour|harbour-study-v1|02999")
                for key, reason in revision_transfer.REASONS.items():
                    self.assertRegex(reason, r"[ぁ-ん]")
                    self.assertNotIn(reason, text)
                    self.assertNotIn(f'"{key}"', text)


if __name__ == "__main__":
    unittest.main()
