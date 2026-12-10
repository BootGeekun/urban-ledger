import json
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
DISPATCH = (WORKFLOWS / "check-data-updates.yml").read_text()
REUSABLE = (WORKFLOWS / "update-source.yml").read_text()
WEEKLY = (WORKFLOWS / "check-census-small-areas.yml").read_text()


class WorkflowSourceRouting(unittest.TestCase):
    def setUp(self):
        self.options = json.loads(re.search(r"(?m)^\s*options: (\[[^\n]+\])$", DISPATCH)[1])
        expression = re.search(r"(?s)source: >-\s+\$\{\{ (fromJSON\(.*?) \}\}", DISPATCH)[1]
        self.expression = " ".join(expression.split())
        self.scheduled, self.individual, self.invalid = (
            json.loads(literal) for literal in re.findall(r"'(\[\"[^']+\])'", self.expression)
        )

    def test_dispatch_lists_match_the_reusable_source_handlers(self):
        self.assertEqual(self.options, ["all", *self.scheduled])
        self.assertEqual(self.scheduled, self.individual)
        self.assertEqual(len(self.scheduled), len(set(self.scheduled)))
        self.assertIn("default: all", DISPATCH)
        weekly = re.search(r"(?m)^      source: ([a-z-]+)$", WEEKLY)[1]
        self.assertNotIn(weekly, self.scheduled)
        expected = set(self.scheduled) | {weekly}
        handlers = re.findall(r'case "\$SOURCE" in\n(.*?)\n\s*esac', REUSABLE, re.DOTALL)
        self.assertEqual(len(handlers), 3)
        for handler in handlers:
            routes = dict(re.findall(r"(?m)^ +([a-z-]+)\)[^;]*?\b(scripts/[a-z0-9_]+\.py)", handler))
            self.assertEqual(set(routes), expected)
            for script in routes.values():
                self.assertTrue((ROOT / script).is_file(), script)

    def test_unmatched_selection_fails_before_checking_sources(self):
        self.assertEqual(self.invalid, ["invalid-source-selection"])
        self.assertNotIn(self.invalid[0], self.options)
        fallback = re.search(r"\|\|\s*'(\[[^']+\])'\s*\)$", self.expression)
        self.assertIsNotNone(fallback, "The matrix needs an explicit invalid selection fallback")
        self.assertEqual(json.loads(fallback[1]), self.invalid)
        failure = REUSABLE.split("    steps:\n", 1)[1].split("\n\n", 1)[0]
        self.assertIn("if: inputs.source == 'invalid-source-selection'", failure)
        self.assertIn("::error title=Invalid source selection::", failure)
        self.assertIn("exit 1", failure)


if __name__ == "__main__":
    unittest.main()
