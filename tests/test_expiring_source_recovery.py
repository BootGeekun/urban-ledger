"""A cache outage must not reactivate an expired listing."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collection_schedule as batch
import statistics_schedule as stats


class ExpiryRecoveryTest(TestCase):
    def test_fallback_filters_expired_offers_in_both_planners(self):
        ref = "refs/heads/main"
        listing, active = "osaka-sale-offers", "shinshiro-sale-offers"
        end = datetime.fromisoformat(stats.sale_offer_application_through(listing))
        cutoff = end.replace(tzinfo=timezone(timedelta(hours=9))) + timedelta(days=1)
        for when, eligible in ((cutoff - timedelta(seconds=1), True), (cutoff, False)):
            with (
                self.subTest(when=when),
                patch.dict(os.environ, COLLECTION_CLOCKS=""),
                patch.object(batch.projects, "read_cache_pages", side_effect=[[], OSError()]),
                patch.object(batch, "datetime") as clock,
                patch.object(stats, "read_cache_pages", side_effect=OSError()),
                patch.object(stats, "access_holds", return_value=set()),
                patch.object(sys, "argv", ["schedule", "--due-only", "--ref", ref, "--now", when.isoformat()]),
                patch("builtins.print") as output,
            ):
                clock.now.return_value = when.astimezone(timezone.utc)
                _, deadlines, _, _ = batch.read_deadlines(ref)
                stats.main()
                for selection in (deadlines, json.loads(output.call_args.args[0])):
                    self.assertEqual(listing in selection, eligible)
                    self.assertIn(active, selection)
