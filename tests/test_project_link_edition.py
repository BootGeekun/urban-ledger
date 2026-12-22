"""A private selector receipt must not change the article body or the public release."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_project_analysis as fixture
from insights.projects import write_private
from project_links import edition, refresh


class PrivateEditionTests(unittest.TestCase):
    def test_preserves_article_and_detects_a_selector_change_in_the_same_document(self):
        sample = fixture.CompilationTests()
        self.addCleanup(sample.doCleanups)
        sample.setUp()
        root = Path(self.enterContext(TemporaryDirectory()))
        args = SimpleNamespace(cases=root / "cases.json", edition=root / "edition")
        spec = {"schemaVersion": 1, "projects": [sample.case]}
        selection, stories = root / "selection.json", root / "stories.json"
        write_private(args.cases, json.dumps(spec))
        write_private(selection, json.dumps({"fiction": sample.profile}))
        write_private(stories, json.dumps({"fiction": sample.story}))
        with patch("insights.project_analysis.ProjectLedger", fixture.Ledger), patch(
            "insights.project_analysis.selected_tables", return_value=([fixture.table()], [])
        ), redirect_stdout(StringIO()):
            edition.prepare(args.cases, selection, stories, sample.root, args.edition,
                            root=sample.root, as_of=fixture.NOW)
        (body, cases, trace), _ = refresh._editorial(args)
        self.assertEqual(json.loads(body), sample.review)
        self.assertEqual(cases, spec)
        self.assertIn("citationDigest", trace["fiction"])
        self.assertNotIn(b"citationDigest", body)
        sample.source["record"]["value"] = "different-row"
        write_private(args.cases, json.dumps(spec))
        with self.assertRaisesRegex(ValueError, "selector"):
            refresh._editorial(args)
