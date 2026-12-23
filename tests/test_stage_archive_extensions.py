"""Exercise the limited batch against the offline GitHub transport."""
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from land_release_fixture import Fixture
from land_sources import ROOT
from release_assets import Blob
import stage_archive_extensions as staging


class StageExtensionsTest(unittest.TestCase):
    def test_only_the_reviewed_inputs_can_be_posted_and_retried(self):
        groups, fingerprint = staging.plan(ROOT)
        workflow = ROOT / ".github/workflows/stage-archive-extensions.yml"
        self.assertIn("--review " + fingerprint, workflow.read_text(encoding="utf-8"))
        self.assertEqual({t.tag for t in groups}, set(staging.SOURCES))
        self.assertEqual(sum(map(len, groups.values())), 30)
        self.assertEqual(sum(b.size for group in groups.values() for b, *_ in group), 17622041)
        for target, files in groups.items():
            with self.subTest(tag=target.tag), TemporaryDirectory() as folder:
                fake = Fixture(Path(folder) / "test", target)
                fake.body = staging.credit(ROOT, target)

                def connect(t, *permit):
                    self.assertEqual(target, t)
                    return fake.client(*permit)

                def run():
                    staging.copy(ROOT, target, files, connect, lambda: None)

                prior = []
                if not target.draft:
                    blob = Blob(sha256(b"preserved").hexdigest(), 9, ".csv")
                    fake.seed(blob.name, "earlier", b"preserved")
                    prior.append((blob, 2001, "earlier"))
                self.enterContext(patch.object(staging, "previous", return_value=prior))
                fake.fault = "timeout"
                run()
                run()
                self.assertCountEqual(fake.writes, [b.name for b, *_ in files])
                self.assertEqual(len(fake.downloads), 2 * len(files))
                if not target.draft:
                    self.assertEqual((fake.folder / "2001").read_bytes(), b"preserved")
                    fake.assets[0]["id"] = 7801
                    with self.assertRaisesRegex(ValueError, "inconsistent asset"):
                        run()
                    fake.assets[0]["id"] = 2001
                else:
                    fake.seed("unrelated.csv", "earlier", b"unexpected")
                    with self.assertRaisesRegex(ValueError, "inventory"):
                        run()
                fake.body += " altered"
                with self.assertRaisesRegex(ValueError, "credits"):
                    run()
                self.assertEqual(len(fake.writes), len(files))
