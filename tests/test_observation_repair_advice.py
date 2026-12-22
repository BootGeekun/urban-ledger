"""Nested collector failures may be reviewed, not converted into repair authority."""

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from observatory.projects import signals
from repair_advice import Fault
from repair_plan import modules
from repair_replay import probe


class AdviceOnly(unittest.TestCase):
    def test_trace_for_a_registered_parser_is_review_only_and_sanitized(self):
        source = "tokyu-project-news"
        marker = "fake-document-body-never-send"
        try:
            signals([(marker, "", "")], None)
        except ValueError as error:
            self.assertIsNone(probe(source, error))
            result = probe(source, error, advice=True)
            self.assertIsNone(probe("household-outlook", error, advice=True))
        else:
            self.fail("invalid date must fail in the registered parser")
        self.assertIsInstance(result, Fault)
        self.assertEqual(result.module, "observatory/projects")
        self.assertNotIn(result.module, modules(source))
        self.assertEqual(result, Fault.read(source, result.encode()))
        request = result.request(source)
        self.assertNotIn(marker, json.dumps(request))
        self.assertEqual(request["tools"], [])
        self.assertTrue(json.loads(request["input"])["function"].startswith("def signals("))

    def test_fault_record_cannot_select_a_different_file_or_scope(self):
        for path in ("../scripts/observatory/projects", "observatory/../observatory/projects",
                     "observatory/inputs", "observatory/cities", "/tmp/projects", "projects"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                Fault.read("tokyu-project-news", f"fault:{path}:31:ValueError")
        with self.assertRaises(ValueError):
            Fault.read("tokyu-project-news", "plan:update_observations:31:ValueError")
        with self.assertRaises(ValueError):
            Fault.read("tokyu-project-news", "fault:observatory/projects:0:ValueError")
        self.assertIsNone(probe("tokyu-project-news", TimeoutError(), advice=True))
