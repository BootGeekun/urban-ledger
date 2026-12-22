"""A shared publisher or file service does not confer approval on other collections."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import collection_domains as policy
from project_sources import COLLECTOR_DOMAINS


class RecurringScope(unittest.TestCase):
    def test_new_ids_and_moving_an_id_to_another_active_publisher_are_held(self):
        changed = {
            "new-osaka-survey": "city.osaka.lg.jp",
            "new-yokohama-collector": "city.yokohama.lg.jp",
            "aichi-eia": "city.osaka.lg.jp",
            "osaka-city-eia": "city.osaka.lg.jp",
        }
        self.assertEqual(policy.pending(changed), set(changed) - {"osaka-city-eia"})

    def test_approving_one_bodik_source_cannot_enable_other_municipalities(self):
        related = {"meguro-childcare", "fukuoka-district-population", "nagoya-childcare-capacity",
                   "osaka-police-directory"}
        for selected in related:
            allowed = policy.STAT_DOMAINS[selected]
            scope = ("metro.tokyo.lg.jp", "data.bodik.jp") if selected == "meguro-childcare" else ("data.bodik.jp",)
            self.assertEqual(allowed, scope[0])
            with self.subTest(selected=selected), patch.dict(policy.RECURRING_SCOPES, {scope: (selected,)}):
                self.assertEqual(policy.pending_statistics(), policy.PENDING_STATS - {selected})
                self.assertEqual(policy.pending_statistics() & related, related - {selected})

    def test_approving_sakai_childcare_leaves_store_filings_pending(self):
        with patch.dict(policy.RECURRING_SCOPES, {("city.sakai.lg.jp",): ("sakai-childcare",)}):
            self.assertEqual(policy.pending_statistics(), policy.PENDING_STATS - {"sakai-childcare"})
            self.assertIn("sakai-store-filings", policy.pending_statistics())

    def test_an_approved_domain_cannot_be_added_as_a_secondary_site(self):
        self.assertNotIn("migration-origins", policy.pending_statistics())
        self.assertNotIn("census-small-areas", policy.pending_statistics())
        for key in ("migration-origins", "census-small-areas"):
            self.assertEqual(policy.DOWNLOAD_DOMAINS[key], {"e-stat.go.jp"})
            with patch.dict(policy.DOWNLOAD_DOMAINS, {key: {"e-stat.go.jp", "mlit.go.jp"}}):
                self.assertEqual(policy.pending_statistics(), policy.PENDING_STATS | {key})

    def test_unmapped_legacy_source_does_not_silently_enter_the_loop(self):
        with patch.dict(policy.STAT_DOMAINS):
            policy.STAT_DOMAINS.pop("family-schools")
            self.assertEqual(policy.pending_statistics(), policy.PENDING_STATS | {"family-schools"})

    def test_permissions_are_unique_and_match_current_registrations(self):
        registered = {**policy.STAT_DOMAINS, **COLLECTOR_DOMAINS}
        self.assertTrue(policy.STAT_DOMAINS.keys().isdisjoint(COLLECTOR_DOMAINS))
        self.assertEqual(policy.SOURCES.keys(), policy.STAT_DOMAINS.keys())
        seen = set()
        for scope, targets in policy.RECURRING_SCOPES.items():
            for key in targets:
                self.assertNotIn(key, seen)
                seen.add(key)
                self.assertEqual(registered[key], scope[0])
                self.assertEqual(tuple(sorted(policy.DOWNLOAD_DOMAINS.get(key, ()))), scope[1:])
        self.assertEqual(seen, registered.keys() - policy.PENDING_STATS - policy.pending(COLLECTOR_DOMAINS))

    def test_aichi_repair_rechecks_approval_before_any_external_access(self):
        import repair_source
        from data_admission import Hold
        with patch.dict(policy.RECURRING_SCOPES), patch.object(
                repair_source, "trusted_run", side_effect=AssertionError("must not fetch evidence")):
            del policy.RECURRING_SCOPES[("pref.aichi.jp",)]
            with self.assertRaises(Hold):
                repair_source.confirm(None, {})

    def test_diagnostic_requires_selection_and_approval_of_the_control(self):
        workflow = (ROOT / ".github/workflows/collect-development-discovery.yml").read_text()
        diagnostic = workflow.split("  aichi-access:", 1)[1].split("    runs-on:", 1)[0]
        self.assertIn("needs: plan", diagnostic)
        self.assertIn("contains(fromJSON(needs.plan.outputs.sources), 'aichi-eia')", diagnostic)
        self.assertIn("contains(fromJSON(needs.plan.outputs.discovery), 'nagoya-eia')", diagnostic)
        self.assertIn('discovery=$(python3 -B scripts/project_collection_schedule.py --mode force --family discovery)', workflow)
