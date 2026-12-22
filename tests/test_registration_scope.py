"""An offline trial and an invitation to automate a new publisher are separate decisions."""

from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import collection_schedule as auto
import project_collection_schedule as projects
import statistics_schedule as stats
import source_pipeline
from source_inventory import inventory

NOW = datetime(2026, 12, 22, 7, 0, tzinfo=timezone.utc)
REF = "refs/heads/main"


def select(script, *argv):
    with patch.object(sys, 'argv', ['test', *argv]), redirect_stdout(StringIO()) as output:
        script.main()
        return json.loads(output.getvalue())


class Approval(unittest.TestCase):
    def test_paused_sources_are_visible_but_not_fetched_in_bulk(self):
        status = {r['source']: r['channel'] for r in inventory()}
        self.assertEqual(status['tokyu-project-news'], '定期取得の承認待ち')
        self.assertEqual(status['nakano-north-experts'], '定期取得の承認待ち')
        self.assertNotEqual(status['aichi-eia'], '定期取得の承認待ち')
        monthly = select(stats, '--source', 'all')
        self.assertIn('retail-rent', monthly)
        self.assertNotIn('tokyu-project-news', monthly)
        multiple = select(projects, '--mode', 'force', '--family', 'discovery', '--matrix')
        self.assertIn('aichi-eia', multiple)
        self.assertNotIn('nakano-north-experts', multiple)

    def test_direct_requests_must_not_create_a_success_marker(self):
        for module, args in ((stats, ['--source', 'tokyu-project-news']),
                             (projects, ['--mode','force','--family','discovery','--source','nakano-north-experts'])):
            with self.subTest(args=args), redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit):
                select(module, *args)
            self.assertIn('approval', error.getvalue())
        self.assertFalse(select(stats, '--source','tokyu-project-news','--locked-check','missing','--now', NOW.isoformat()))

    def test_source_pipeline_cannot_call_an_unapproved_adapter_even_with_an_old_plan(self):
        with patch.object(source_pipeline, "run_adapter") as child, redirect_stderr(StringIO()):
            for command in (["check"], ["prepare", "--expected-revision", "1", "--patch", "fake"]):
                with self.assertRaises(SystemExit):
                    source_pipeline.main([*command, "--source", "tokyu-project-news"])
            child.assert_not_called()

    def test_automatic_selection_and_timer_both_exclude_paused_trials(self):
        due = (NOW, {'tokyu-project-news': NOW, 'retail-rent': NOW + timedelta(hours=6)},
               {'nakano-north-experts': NOW}, {})
        with (patch.object(auto, 'read_deadlines', return_value=due),
              patch.object(auto.time, 'time', return_value=NOW.timestamp()),
              patch.object(auto, 'access_holds',return_value=set()), TemporaryDirectory() as out,
              patch.dict(os.environ,GITHUB_REF=REF,GITHUB_OUTPUT=out+'/plan',GITHUB_STEP_SUMMARY=out+'/report')):
            self.assertEqual(auto.next_timer(REF), 373)
            auto.plan()
            self.assertEqual(Path(out,'plan').read_text().splitlines(),['sources=[]','collectors=[]'])

    def test_pending_sites_cannot_consume_an_initial_time_slot(self):
        instant = projects.EPOCH + 8 * projects.TICK
        known = {k:instant-timedelta(days=1) for k,v in projects.BOOTSTRAP_PHASES.items() if v < 7}
        due = auto.project_deadlines(instant, known, set())
        self.assertEqual(set(due) - known.keys(), {k for k,v in projects.BOOTSTRAP_PHASES.items() if v == 7})


class AdditionalOrigins(unittest.TestCase):
    def test_repair_does_not_reopen_a_paused_source(self):
        import repair_replay
        from types import SimpleNamespace
        with patch.object(repair_replay, "TemporaryDirectory", side_effect=AssertionError("must not clone")):
            for source in ("nakano-north-experts", "meguro-childcare", "mitsui-project-news"):
                self.assertIsNone(repair_replay.replay(SimpleNamespace(source=source)))

    def test_approval_applies_to_auxiliary_download_sites_too(self):
        from collection_domains import domain, PENDING_STATS, RECURRING_SCOPES
        from observatory.catalog import FEEDS
        for name, feed in FEEDS.items():
            with self.subTest(code=name):
                roots = {domain(url) for url in (feed.index, *feed.roots)}
                primary = domain(feed.index)
                scope = (primary, *sorted(roots - {primary}))
                self.assertEqual(name not in PENDING_STATS, name in RECURRING_SCOPES.get(scope, ()))
