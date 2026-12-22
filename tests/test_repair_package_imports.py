"""The isolated parser test tree must include its reviewed Python package dependencies."""

import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import repair_sandbox


class SandboxImports(unittest.TestCase):
    def test_registered_adapters_import_without_checkout_or_credentials(self):
        files = {"scripts/update_observations.py": (ROOT / "scripts/update_observations.py").read_text(),
                 "tests/test_collector_issue_999.py": "# regression fixture\n"}

        def check_tree(folder, *failures):
            self.assertEqual({p.name for p in folder.iterdir()}, {"scripts", "tests"})
            self.assertTrue(all(path.is_dir() or path.suffix == ".py" for path in folder.rglob("*")))
            # Check importability of the trusted files only. Never execute the proposed regression.
            if failures:
                result = subprocess.run(
                    [sys.executable, "-SB", "-c",
                     "import source_registry, update_observations, family_catalog, update_family_source"],
                    env={"PATH": os.environ["PATH"], "LANG": "C.UTF-8"},
                    cwd=folder / "scripts", capture_output=True, timeout=15,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

        with patch.object(repair_sandbox, "sandbox", side_effect=check_tree) as run:
            repair_sandbox.verify(files)
        self.assertEqual(run.call_count, 2)
