from pathlib import Path
from subprocess import run
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify_public_data as verifier
from table_sources import TABLES, manifest_paths


class VerificationRoutes(unittest.TestCase):
    def test_table_receipts_inherit_all_checks_of_their_adopted_manifests(self):
        for source in TABLES:
            with self.subTest(source=source):
                ledger = f"data/archive/tables/{source}.json"
                inputs = [p.as_posix() for p in manifest_paths(source)]
                expected = verifier.select_checks(inputs)
                self.assertNotEqual(expected[0], verifier.CHECKS)
                self.assertEqual(verifier.select_checks([ledger]), expected)
                self.assertEqual(verifier.select_checks([ledger, *inputs]), expected)

    def test_unknown_or_ambiguous_receipt_paths_require_full_verification(self):
        path = "data/archive/tables/resident-ages.json"
        for paths in ([path + ".bak"], [path + "/nested.json"], ["data/archive/tables/other.json"],
                      ["data/archive/L01.json.old"], [path, "data/raw/condo-transactions/manifest.json"]):
            with self.subTest(paths=paths):
                self.assertEqual(verifier.select_checks(paths)[0], verifier.CHECKS)

    def test_project_context_statistics_have_offline_rebuilds(self):
        for name in ("population-projections", "economic-census"):
            with self.subTest(name=name), patch.object(verifier, "script") as script:
                for path in ("raw/{}/manifest.json", "published/{}/prefectures/27.json"):
                    self.assertEqual(verifier.select_checks(["data/" + path.format(name)])[0], (name,))
                verifier.verify([name], Path("unused"), base_commit="main")
                script.assert_called_once_with("publish_" + name.replace("-", "_"), "--verify")

    def test_land_and_station_updates_rebuild_the_shared_publications(self):
        shared = "data/published/station-land-areas/current.json"
        land = "data/raw/land-prices/manifest.json"
        station = "data/raw/station-passengers/manifest.json"
        self.assertEqual(verifier.select_checks([shared, land])[0], ("land-prices", "land-station", "appraisal-roads"))
        self.assertEqual(verifier.select_checks([shared, station])[0], ("land-station",))
        self.assertEqual(verifier.select_checks([land, station])[0], verifier.CHECKS)

    def test_appraisal_roads_also_depend_on_the_previous_public_price(self):
        for layer in ("raw", "published"):
            self.assertEqual(verifier.select_checks([f"data/{layer}/appraisal-roads/current.json"])[0],
                             ("appraisal-roads",))
        self.assertEqual(verifier.select_checks(["data/derived/land-prices/points.csv"])[0],
                         ("land-prices", "appraisal-roads"))

    def test_fixed_asset_inputs_and_outputs_rebuild_each_source_independently(self):
        for name in ("property-assessments", "osaka-standard-roads", "property-tax-receipts"):
            with self.subTest(name=name):
                self.assertIn(name, verifier.CHECKS)
                for layer in ("raw", "published"):
                    self.assertEqual(verifier.select_checks([f"data/{layer}/{name}/manifest.json"])[0], (name,))

    def test_city_sale_offer_files_route_to_independent_offline_rebuilds(self):
        stage = Path("stage")
        for name in ("osaka-sale-offers", "shinshiro-sale-offers"):
            with self.subTest(name=name):
                self.assertIn(name, verifier.CHECKS)
                paths = [f"data/raw/{name}/manifest.json", f"data/published/{name}/current.json"]
                self.assertEqual(verifier.select_checks(paths)[0], (name,))
                with patch.object(verifier, "script") as script, patch.object(verifier, "compare_output") as compare:
                    verifier.verify((name,), stage)
                script.assert_called_once_with("publish_sale_offers", "--source", name, "--output", stage / name)
                compare.assert_called_once_with(verifier.PUBLISHED / name, stage / name)

    def test_district_reader_catches_new_editions_before_publication(self):
        current = {"version": "a" * 64, "asOf": "2025-03-31"}
        overlay = {"districtPlansVersion": current["version"], "asOf": current["asOf"],
                   "previousEdition": {"correctedOn": None}, "counts": {"currentOnlyDistrictCount": 0}}
        verifier.verify_district_reader(current, overlay)
        for change in ({"districtPlansVersion": "b" * 64}, {"asOf": "2024-03-31"},
                       {"previousEdition": {"correctedOn": "2025-10-01"}}, {"counts": {"currentOnlyDistrictCount": 1}}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "District comparison|reader"):
                verifier.verify_district_reader(current, {**overlay, **change})
        checks, _ = verifier.select_checks(["data/published/urban-district-plans/current.json"])
        self.assertIn("urban-district-plans-comparison", checks)

    def test_routes_include_shared_inputs_and_census_consistency(self):
        self.assertEqual(
            verifier.select_checks(["data/raw/resident-registry/juki2025.xlsx"])[0],
            ("resident-registry", "housing-starts", "urban-redevelopment", "urban-district-plans",
             "urban-district-plans-comparison", "prefecture-land-price-survey"),
        )
        for census in verifier.CENSUS:
            for layer in ("raw", "published"):
                with self.subTest(census=census, layer=layer):
                    checks, _ = verifier.select_checks([f"data/{layer}/{census}/manifest.json"])
                    self.assertEqual(checks, (census, "census-consistency"))

    def test_daytime_geographies_keep_the_original_census_years(self):
        for layer in ("raw", "published"):
            self.assertEqual(verifier.select_checks([f"data/{layer}/census-daytime/manifest.json"])[0],
                             ("census-daytime",))

    def test_age_migration_is_verified_separately_from_resident_registry(self):
        for layer in ("raw", "published"):
            checks, _ = verifier.select_checks([f"data/{layer}/migration-by-age/manifest.json"])
            self.assertEqual(checks, ("migration-by-age",))

    def test_discovery_archives_and_project_publications_share_a_check(self):
        checks, _ = verifier.select_checks([
            "data/raw/development-discovery/review.json",
            "data/published/project-history/current.json",
            "data/published/project-history-index/osaka-city-eia/current.json",
        ])
        self.assertEqual(checks, ("project-history",))

    def test_append_only_project_history_check_receives_the_resolved_base(self):
        with patch.object(verifier, "script") as script:
            verifier.verify(("project-history",), Path("stage"), base_commit="9" * 40)
        script.assert_called_once_with("verify_project_history", "--base", "9" * 40)

    def test_municipal_withdrawals_always_verify_both_reading_publications(self):
        withdrawal = "data/reference/regional-insights/withdrawals.json"
        regional = "data/published/regional-insights/current.json"
        comparison = "data/published/insight-comparisons/areas/13121.json"
        for paths in ([withdrawal], [withdrawal, regional], [comparison, withdrawal],
                      [regional, withdrawal, comparison]):
            with self.subTest(paths=paths):
                checks, _ = verifier.select_checks(paths)
                self.assertEqual(checks, ("regional-insights", "insight-comparisons"))

    def test_prefecture_withdrawals_verify_only_the_comparison_publication(self):
        withdrawal = "data/reference/insight-comparisons/withdrawals.json"
        removed = "data/published/insight-comparisons/areas/27000.json"
        for paths in ([withdrawal], [withdrawal, removed]):
            self.assertEqual(verifier.select_checks(paths)[0], ("insight-comparisons",))

    def test_monthly_publications_share_a_route_and_verify_only_changed_outputs(self):
        regional = "data/published/regional-insights/current.json"
        family = "data/published/family-services/areas/13121.json"
        comparison = "data/published/insight-comparisons/current.json"
        note = "data/reference/insight-comparisons/areas/13121.json"
        for paths, expected in (
            ([regional], ("regional-insights",)),
            ([family], ("family-services",)),
            ([note], ("insight-comparisons",)),
            ([regional, comparison], ("regional-insights", "insight-comparisons")),
            ([family, comparison, note], ("family-services", "insight-comparisons")),
            ([regional, family], ("regional-insights", "family-services")),
        ):
            with self.subTest(paths=paths):
                checks, _ = verifier.select_checks(paths)
                self.assertEqual(verifier.include_reading_guard(checks), expected)
        checks, _ = verifier.select_checks([comparison, family, regional, note])
        self.assertEqual(checks, ("regional-insights", "family-services", "insight-comparisons"))
        with patch.object(verifier, "script") as script:
            verifier.verify(checks, Path("stage"), base_commit="9" * 40)
            verifier.verify(checks, Path("stage"))
        self.assertEqual(script.call_args_list, [
            call("publish_regional_insights", "--verify-retained", "--base", "9" * 40),
            call("publish_family_services", "--verify-retained", "--base", "9" * 40),
            call("publish_insight_comparisons", "--verify-retained", "--base", "9" * 40),
            call("publish_regional_insights", "--verify-retained"),
            call("publish_family_services", "--verify-retained"),
            call("publish_insight_comparisons", "--verify-retained"),
        ])

    def test_monthly_outputs_mixed_with_independent_sources_still_require_full_rebuild(self):
        monthly = "data/published/family-services/current.json"
        source = "data/derived/family-childcare/series.json"
        self.assertEqual(verifier.select_checks([source])[0], ("family-childcare",))
        self.assertEqual(verifier.select_checks([source, monthly])[0], verifier.CHECKS)

    def test_station_land_areas_use_the_rebuilt_context_and_directory(self):
        stage = Path("stage")
        with patch.object(verifier, "script") as script, patch.object(verifier, "compare_output") as compare:
            verifier.verify_land_station(stage)
        self.assertEqual(script.call_args_list, [
            call("publish_land_points", "--output", stage / "land-points"),
            call("publish_land_station_context", "--land", stage / "land-points",
                 "--output", stage / "land-station-context", "--pilot-output", stage / "station-passengers",
                 "--directory-output", stage / "station-directory"),
            call("publish_station_land_areas", "--context", stage / "land-station-context",
                 "--directory", stage / "station-directory", "--output", stage / "station-land-areas"),
        ])
        self.assertEqual(compare.call_args_list, [
            call(verifier.PUBLISHED / name, stage / name) for name in verifier.STATION_OUTPUTS
        ])

    def test_comparison_reports_extra_files_and_equal_size_content_changes(self):
        with TemporaryDirectory() as folder:
            retained, rebuilt = (Path(folder) / name for name in ("retained", "rebuilt"))
            retained.mkdir()
            rebuilt.mkdir()
            (retained / "one.json").write_bytes(b"1")
            (rebuilt / "one.json").write_bytes(b"2")
            with self.assertRaisesRegex(ValueError, "one.json"):
                verifier.compare_output(retained, rebuilt)
            (rebuilt / "one.json").write_bytes(b"1")
            (rebuilt / "two.json").touch()
            with self.assertRaisesRegex(ValueError, "extra.*two.json"):
                verifier.compare_output(retained, rebuilt)
            (rebuilt / "two.json").unlink()
            verifier.compare_output(retained, rebuilt)


class VerificationDiff(unittest.TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(TemporaryDirectory()))
        self.git("init", "--quiet", "--initial-branch=main")
        self.git("config", "user.name", "Verification test")
        self.git("config", "user.email", "test@example.test")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "diff.renames", "true")

    def git(self, *args):
        return run(["git", *args], cwd=self.repo, check=True, capture_output=True)

    def write(self, filename):
        file = self.repo / filename
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("fixture", encoding="utf-8")

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "Fixture")

    def test_moved_path_is_classified_at_both_locations(self):
        path = "scripts/former-input.py"
        dest = "data/raw/station-passengers/table.zip"
        self.write(path)
        self.commit()
        (self.repo / dest).parent.mkdir(parents=True)
        self.git("mv", path, dest)
        self.commit()
        plan = verifier.verification_plan(self.repo, "HEAD^1", "HEAD")
        self.assertEqual(plan.checks, verifier.CHECKS)
        self.assertEqual(plan.base_commit, self.git("rev-parse", "HEAD^1").stdout.decode().strip())
        self.assertIn(path, plan.reason)

    def test_deleted_path_is_included_with_other_changed_source_files(self):
        deleted = "data/raw/resident-ages/table.xlsx"
        self.write(deleted)
        self.commit()
        self.git("rm", deleted)
        self.commit()
        plan = verifier.verification_plan(self.repo, "HEAD^1", "HEAD")
        self.assertEqual(plan.checks, ("resident-ages",))
        self.write("data/raw/housing-rent/other.xlsx")
        self.commit()
        plan = verifier.verification_plan(self.repo, "HEAD~2", "HEAD")
        self.assertEqual(plan.checks, verifier.CHECKS)

    def test_restored_current_and_pinned_tables_do_not_change_the_receipt_diff_scope(self):
        ledger = "data/archive/tables/resident-registry.json"
        (self.repo / ".gitignore").write_bytes((verifier.REPO / ".gitignore").read_bytes())
        self.write(ledger)
        self.commit()
        (self.repo / ledger).write_text("extended")
        self.commit()
        before = verifier.verification_plan(self.repo, "HEAD^1", "HEAD")
        self.assertEqual(before.checks, verifier.select_checks(["data/raw/resident-registry/manifest.json"])[0])
        self.write("data/raw/resident-registry/juki2025.xlsx")
        self.write(f"data/raw/resident-registry/revisions/2025/{'a' * 64}/juki2025.xlsx")
        self.assertEqual(verifier.verification_plan(self.repo, "HEAD^1", "HEAD"), before)

    def test_diff_includes_an_unknown_path_after_more_than_300_known_paths(self):
        self.write("data/raw/housing-rent/manifest.json")
        self.commit()
        for year in range(350):
            self.write(f"data/raw/housing-rent/workbook-{year}.xls")
        self.write("zz-unknown\n::error::example.json")
        self.commit()
        plan = verifier.verification_plan(self.repo, "HEAD^1", "HEAD")
        self.assertEqual(plan.checks, verifier.CHECKS)
        self.assertIn("zz-unknown\\n::error::example.json", plan.reason)
        self.assertNotIn("\n", plan.reason)

    def test_depth_two_checkout_uses_the_test_merge_first_parent(self):
        self.write("README.md")
        self.commit()
        self.git("switch", "-c", "pull-request")
        self.write("data/raw/station-passengers/manifest.json")
        self.commit()
        self.git("switch", "main")
        self.write("scripts/new-on-main.py")
        self.commit()
        self.git("merge", "--no-ff", "pull-request", "-m", "Test merge")
        checkout = Path(self.enterContext(TemporaryDirectory()))
        self.git("clone", "--depth=2", "--no-local", str(self.repo), str(checkout))
        plan = verifier.verification_plan(checkout, "HEAD^1", "HEAD")
        self.assertEqual(plan.checks, ("land-station",))

    def test_missing_base_or_dirty_checkout_cannot_narrow_the_plan(self):
        self.write("data/raw/resident-ages/first.xlsx")
        self.commit()
        self.write("data/raw/resident-ages/second.xlsx")
        self.commit()
        plan = verifier.verification_plan(self.repo, "not-a-ref", "HEAD")
        self.assertEqual(plan.checks, verifier.CHECKS)
        self.assertIsNone(plan.base_commit)
        self.assertIn("complete diff", plan.reason)
        self.write("scripts/local.py")
        plan = verifier.verification_plan(self.repo, "HEAD^1", "HEAD")
        self.assertEqual(plan.checks, verifier.CHECKS)
        self.assertIn("local changes", plan.reason)

    def test_known_base_survives_the_full_plan_fallback(self):
        self.write("first")
        self.commit()
        self.write("second")
        self.commit()
        base = self.git("rev-parse", "HEAD^1").stdout.decode().strip()
        plan = verifier.verification_plan(self.repo, "HEAD^1", "missing-head")
        self.assertEqual(plan.checks, verifier.CHECKS)
        self.assertEqual(plan.base_commit, base)


class VerifyReadingGuard(unittest.TestCase):
    def test_cli_runs_retained_readings_guard_for_every_published_input(self):
        from insights.inputs import DATASETS

        base = "9" * 40
        for dataset in DATASETS:
            with self.subTest(dataset=dataset):
                checks, reason = verifier.select_checks([f"data/published/{dataset}/current.json"])
                plan = verifier.Plan(checks, reason, base)
                with (patch.object(sys, "argv", ["verify_public_data.py", "--base", "HEAD^1"]),
                      patch.object(verifier, "verification_plan", return_value=plan),
                      patch.object(verifier, "verify") as verify,
                      patch("builtins.print")):
                    verifier.main()
                verify.assert_called_once()
                selected = verify.call_args.args[0]
                self.assertEqual(selected.count("regional-insights"), 1)
                self.assertLessEqual(set(checks), set(selected))
                self.assertEqual(verify.call_args.kwargs, {"base_commit": base})

    def test_guard_keeps_unrelated_and_already_guarded_plans_unchanged(self):
        for paths in (["data/published/project-history/current.json"],
                      ["data/published/regional-insights/current.json"],
                      ["data/published/retail-rent/current.json", "data/published/regional-insights/current.json"]):
            with self.subTest(paths=paths):
                checks, _ = verifier.select_checks(paths)
                self.assertEqual(verifier.include_reading_guard(checks), checks)


if __name__ == "__main__":
    unittest.main()
