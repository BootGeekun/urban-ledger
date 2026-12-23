from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from land_release_fixture import Fixture
from land_sources import ROOT
from stage_table_archives import plan, stage_group
from table_archive import credit


class StageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.batches, cls.fingerprint = plan(ROOT)

    def setUp(self):
        target = min(self.batches, key=lambda t: len(self.batches[t]))
        self.rows = self.batches[target]
        self.target = target
        folder = self.enterContext(TemporaryDirectory())
        self.fixture = Fixture(Path(folder) / "assets", target)
        self.fixture.body = credit(ROOT, target)

    def stage(self):
        def client(target, *args):
            self.assertEqual(target, self.target)
            return self.fixture.client(*args)
        stage_group(ROOT, self.target, self.rows, client, pause=lambda _: None)

    def test_no_repost_after_response_loss_or_full_restart(self):
        self.fixture.fault = "timeout"
        self.stage()
        self.fixture.fault = None
        self.stage()
        self.assertEqual(set(self.fixture.writes), self.rows.keys())
        self.assertEqual(len(self.fixture.writes), len(self.rows))
        self.assertEqual(len(self.fixture.downloads), 2 * len(self.rows))

    def test_no_write_after_unexpected_content_or_changed_terms(self):
        self.fixture.body += "changed"
        with self.assertRaises(ValueError):
            self.stage()
        self.fixture.body = credit(ROOT, self.target)
        self.fixture.seed("unknown.csv", "unknown", b"data")
        with self.assertRaises(ValueError):
            self.stage()
        self.assertFalse(self.fixture.writes)

    def test_mid_batch_publication_stops_before_the_second_post(self):
        def promote(_):
            self.fixture.target = replace(self.fixture.target, draft=False)
        with self.assertRaisesRegex(ValueError, "draft identity"):
            stage_group(ROOT, self.target, self.rows, lambda target, *args: self.fixture.client(*args), pause=promote)
        self.assertEqual(len(self.fixture.writes), 1)

    def test_no_immediate_resend_if_server_receipt_is_missing(self):
        self.fixture.fault = "not-sent"
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            self.stage()
        self.assertEqual(len(self.fixture.writes), 1)
        self.assertFalse(self.fixture.assets)
