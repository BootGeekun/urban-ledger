from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from insights.project_survey import _plan_rows, collect, main
from publish_urban_district_plans_comparison import SurveyPair


DISTRICT_PLANS = "urban-district-plans"
REDEVELOPMENT = "urban-redevelopment"


class ProjectSurveyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reports = {dataset: collect(ROOT, dataset) for dataset in (DISTRICT_PLANS, REDEVELOPMENT)}

    def test_retained_archive_provenance_and_national_candidate_counts(self):
        expected_counts = {
            DISTRICT_PLANS: {"fields_changed": 197, "previous_details_missing": 166, "previous_only": 5},
            REDEVELOPMENT: {"fields_changed": 47},
        }
        for dataset, report in self.reports.items():
            with self.subTest(dataset=dataset):
                self.assertEqual(report["visibility"], "private_review")
                self.assertEqual(report["dataset"], dataset)
                for edition, as_of in (("current", "2025-03-31"), ("previous", "2024-03-31")):
                    manifest_path = ROOT / "data" / "raw" / dataset / as_of / "manifest.json"
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                    self.assertEqual(report["source"][edition]["asOf"], as_of)
                    for field in ("archiveSha256", "archiveSource"):
                        self.assertEqual(report["source"][edition][field], manifest[field])

                candidates = report["candidates"]
                self.assertEqual(Counter(row["status"] for row in candidates), expected_counts[dataset])
                for row_field in ("previousRow", "currentRow"):
                    rows = [row[row_field] for row in candidates if row[row_field] is not None]
                    self.assertEqual(len(set(rows)), len(rows))
                for row in candidates:
                    self.assertTrue(row["areaCodes"])
                    self.assertEqual(len(row["areaCodes"]), len(set(row["areaCodes"])))
                    for area_code in row["areaCodes"]:
                        self.assertRegex(area_code, r"^\d{5}$")
                        self.assertNotEqual(area_code, "00000")

    def test_blank_cells_and_zero_area_in_the_old_district_plan_remain_distinct(self):
        rows = self.reports[DISTRICT_PLANS]["candidates"]
        namba, = (row for row in rows if row["currentRow"] == 6563)
        self.assertEqual(namba["name"], "難波千日前地区")
        self.assertEqual(namba["areaCodes"], ["27100"])
        self.assertEqual(namba["previousRow"], 6566)
        self.assertEqual(namba["status"], "previous_details_missing")
        self.assertEqual(namba["changes"]["areaHa"], {"before": 0, "after": 1})
        self.assertEqual(namba["changes"]["decisionDateText"], {"before": "", "after": "R6.4.12"})

    def test_previous_only_district_keeps_the_original_name_and_row(self):
        rows = self.reports[DISTRICT_PLANS]["candidates"]
        previous_only = [row for row in rows if row["status"] == "previous_only"]
        self.assertEqual({row["previousRow"] for row in previous_only}, {514, 2694, 3007, 7962, 8674})
        for row in previous_only:
            self.assertIsNone(row["currentRow"])
            self.assertEqual(row["changes"], {})
        wakaba, = (row for row in previous_only if row["previousRow"] == 3007)
        self.assertEqual(wakaba["name"], "若葉地区※令和7年3月6日廃止")
        self.assertEqual(wakaba["areaCodes"], ["13104"])

    def test_same_initial_decision_date_does_not_mix_distinct_districts(self):
        path = ROOT / "data" / "published" / REDEVELOPMENT / "areas" / "00000.json"
        adopted = {row["sourceRow"]: row for row in json.loads(path.read_text(encoding="utf-8"))["rows"]}
        current, neighbor = adopted[516], adopted[517]
        self.assertEqual(current["sourceCity"], neighbor["sourceCity"])
        self.assertEqual(current["initialDecision"], neighbor["initialDecision"])
        self.assertNotEqual(current["name"], neighbor["name"])

        rows = self.reports[REDEVELOPMENT]["candidates"]
        candidate, = (row for row in rows if row["currentRow"] == current["sourceRow"])
        self.assertEqual(candidate["name"], current["name"])
        self.assertEqual(candidate["areaCodes"], current["areaCodes"])
        self.assertEqual(candidate["previousRow"], 517)
        self.assertEqual(candidate["changes"], {"remarks": {"before": "", "after": current["remarks"]}})
        self.assertNotIn(neighbor["sourceRow"], {row["currentRow"] for row in rows})


class DistrictPlanCandidateTests(unittest.TestCase):
    def test_rejects_a_row_link_to_a_different_edition_or_district(self):
        key = ("試験県", "例市", "東地区", ("12345",))
        old = {"sourceRow": 5, "areaHa": 3, "goal": "計画", "decisionDateText": "R4.5.1", "buildingMatters": ""}
        current = {**old, "sourceRow": 7, "areaHa": 4}
        for ref, back, previous_value in [(8, 5, 3), (7, 6, 3), (7, 5, 0)]:
            with self.subTest(ref=ref, back=back, value=previous_value):
                previous = {"sourceRow": back, "fields": {"areaHa": previous_value}}
                body = json.dumps({"rows": [{"sourceRow": ref, "previous": previous}]}).encode()
                pair = SurveyPair({key: old}, {key: current}, ({}, {}), ({}, {"12345": body}))
                with self.assertRaises(ValueError):
                    list(_plan_rows(pair))

    def test_jointly_listed_change_appears_once_and_current_only_has_no_field_deltas(self):
        codes = ("13108", "13123")
        joint = ("東京都", "江東区・江戸川区", "共同地区", codes)
        current_only = ("東京都", "江東区", "現行掲載地区", ("13108",))
        old = {"sourceRow": 81, "areaHa": 2, "goal": "", "decisionDateText": "R5.9.29", "buildingMatters": ""}
        new = {**old, "sourceRow": 84, "areaHa": 3}
        published = {"rows": [{"sourceRow": 84, "previous": {"sourceRow": 81, "fields": {"areaHa": 2}}}]}
        pair = SurveyPair(
            previous={joint: old},
            current={joint: new, current_only: {**old, "sourceRow": 85}},
            current_release=({}, {}),
            comparison_release=({}, {code: json.dumps(published) for code in codes}),
        )
        rows = list(_plan_rows(pair))
        self.assertEqual(len(rows), 2)
        changed, = (row for row in rows if row["status"] == "fields_changed")
        self.assertEqual(changed["areaCodes"], list(codes))
        self.assertEqual((changed["previousRow"], changed["currentRow"]), (81, 84))
        self.assertEqual(changed["changes"], {"areaHa": {"before": 2, "after": 3}})
        latest, = (row for row in rows if row["status"] == "current_only")
        self.assertEqual((latest["previousRow"], latest["currentRow"]), (None, 85))
        self.assertEqual(latest["changes"], {})


class ProjectSurveyOutputTests(unittest.TestCase):
    def test_cli_writes_private_json_once_and_preserves_the_existing_file(self):
        with TemporaryDirectory() as temporary:
            output = Path(temporary) / "survey.json"
            argv = ["--ledger", str(ROOT), "--dataset", REDEVELOPMENT, "--out", str(output)]
            with redirect_stdout(io.StringIO()):
                main(argv)
            contents = output.read_bytes()
            report = json.loads(contents)
            self.assertEqual(report["visibility"], "private_review")
            self.assertEqual(report["dataset"], REDEVELOPMENT)
            self.assertEqual(len(report["candidates"]), 47)
            self.assertEqual(output.stat().st_mode & 0o077, 0)

            output.write_bytes(b"existing review")
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                main(argv)
            self.assertNotEqual(raised.exception.code, 0)
            self.assertEqual(output.read_bytes(), b"existing review")

    def test_cli_refuses_repository_and_deployment_outputs(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            repository = folder / "repository"
            repository.mkdir()
            (repository / ".git").mkdir()
            deployment = folder / "deployment"
            deployment.mkdir()
            (deployment / "wrangler.jsonc").write_text("{}", encoding="utf-8")
            for root in (repository, deployment):
                with self.subTest(root=root):
                    output = root / "nested" / "survey.json"
                    argv = ["--ledger", str(ROOT), "--dataset", REDEVELOPMENT, "--out", str(output)]
                    with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                        main(argv)
                    self.assertNotEqual(raised.exception.code, 0)
                    self.assertFalse(output.exists())
