"""The scheduler, binary patch publisher and admission policy must agree on the same edition."""

from contextlib import chdir, redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from annual_property_paths import permitted
from find_source_patch import PRODUCERS
from publish_property_assessments import LAND_USES, MEASURES, missing_land_counts
from source_registry import ANNUAL_PROPERTY
from source_update_errors import LocalUpdateError, PublicationPending
from source_update_pr import git, patch_tree, review_commit, validate_paths, UpdateError
from statistics_update_policy import check_statistics, ManualReview
import update_annual_property as pipeline


SOURCE = "property-assessments"
RAW = Path("data/raw") / SOURCE
PUBLIC = Path("data/published") / SOURCE


def write(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")


class AnnualPropertyPipeline(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory()))
        self.repo = self.temp / "checkout"
        self.repo.mkdir()
        self.patch = self.temp / "update.patch"
        self.file = self.temp / "plan.json"
        self.enterContext(chdir(self.repo))
        self.enterContext(patch.object(pipeline, "REPO", self.repo))
        self.enterContext(patch.dict(os.environ, {"REINFOLIB_API_KEY": "test-credential"}))
        self.plan = pipeline.plan_for(SOURCE, {"year": 2026})
        write(self.file, self.plan)

    def prepare(self, adapter):
        with patch.object(pipeline, "import_module", return_value=adapter):
            pipeline.main(["--source", SOURCE, "--expected-revision", self.plan["revision"],
                           "--plan", str(self.file), "--patch", str(self.patch)])

    def test_candidate_requires_the_checked_revision_and_same_source(self):
        for candidate in (pipeline.plan_for("appraisal-roads", {"year": 2026}),
                          {**self.plan, "candidate": {"year": 2027}}, pipeline.plan_for(SOURCE, None)):
            write(self.file, candidate)
            with self.assertRaises(SystemExit) as error, redirect_stderr(StringIO()) as message:
                self.prepare(None)
            self.assertEqual(error.exception.code, 1)
            self.assertIn("checked revision", message.getvalue())
        self.assertFalse(self.patch.exists())

    def test_incomplete_release_leaves_no_plan_to_collect_or_patch_to_publish(self):
        def waiting(*args, **kwargs):
            raise PublicationPending("new edition incomplete")
        adapter = SimpleNamespace(check=waiting, prepare=waiting)
        with (patch.object(pipeline, "import_module", return_value=adapter),
              redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as errors):
            pipeline.main(["--check", "--source", SOURCE])
        self.assertIn("公表資料", errors.getvalue())
        self.assertEqual(json.loads(output.getvalue()), pipeline.plan_for(SOURCE, None))
        with patch.object(pipeline, "make_patch", side_effect=waiting), redirect_stdout(StringIO()):
            self.prepare(adapter)
        self.assertFalse(self.patch.exists())

    def test_only_new_archives_can_be_added_by_their_own_collector(self):
        paths = {
            SOURCE: "2026-table-22-national.xlsx", "property-tax-receipts": "2026-form-06.xlsx",
            "appraisal-roads": "2027/47.json.gz",
            "osaka-standard-roads": "revisions/2027/" + "a" * 64 + "/51.pdf",
        }
        for name in ANNUAL_PROPERTY:
            self.assertEqual(PRODUCERS[name], {".github/workflows/check-data-updates.yml"})
            for owner, relative in paths.items():
                path = f"data/raw/{owner}/{relative}"
                self.assertEqual(permitted(name, path, added=True), name == owner)
                self.assertFalse(permitted(name, path, added=False))
            for name_of_file in ("../extra", ".env", "report.html", "script.py", "2026/48.json.gz"):
                self.assertFalse(permitted(name, f"data/raw/{name}/{name_of_file}", added=True))
        self.assertFalse(permitted("nta-road-maps", "data/raw/nta-road-maps/40418.pdf", added=True))
        self.assertFalse(permitted("unknown", "data/published/unknown/current.json", added=True))

    def test_drop_replacement_or_symlink_cannot_produce_a_patch(self):
        retained = RAW / "2025-table-2.xlsx"
        write(retained, 2025)
        stage = self.temp / "stage"
        write(stage / PUBLIC / "current.json", {})
        for invalid in ("removed", "replaced", "link"):
            if invalid == "replaced":
                write(stage / retained, 2026)
            if invalid == "link":
                (stage / retained).unlink()
                (stage / retained).symlink_to(self.repo / retained)
            with self.subTest(invalid=invalid), self.assertRaises(LocalUpdateError):
                pipeline.changed_files(self.repo, stage, SOURCE)

    def test_annual_patch_and_manually_reviewed_exceptions_on_real_git_objects(self):
        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")
        old = {"year": 2025, "areaCount": 1, "zeroAreaCount": 0}
        index = {"dataset": SOURCE, "years": [2025], "through": 2025, "yearlyVerification": [old],
                 "areas": {"27100": "old"}, "sha256": {"27100": "a" * 64}}
        write(RAW / "manifest.json", {"sources": [old]})
        write(PUBLIC / "current.json", index)
        area = PUBLIC / "areas/27100.json"
        write(area, [2025])
        git("add", "data")
        git("commit", "-qm", "initial")
        base = git("rev-parse", "HEAD").decode().strip()
        land = dict.fromkeys(MEASURES, 0)
        row = {**land, "byUse": {name: land.copy() for name in LAND_USES.values()}}
        new = {**old, "year": 2026, "missingCount": missing_land_counts({"27100": row}),
               "archive": "2026-table-2.xlsx",
               "archiveSha256": "1" * 64, "buildings": {"archive": "2026-table-22.xlsx",
               "areaCount": 1, "archiveSha256": "2" * 64, "nationalVerification": {
                   "archive": "2026-table-22-national.xlsx", "archiveSha256": "3" * 64}}}
        updated = {**index, "years": [2025, 2026], "through": 2026, "sha256": {"27100": "b" * 64},
                   "yearlyVerification": [old, new]}

        def stage(repo, folder, candidate):
            self.assertNotIn("REINFOLIB_API_KEY", os.environ)
            self.assertEqual(candidate, {"year": 2026})
            shutil.copytree(repo / "data", folder / "data")
            write(folder / RAW / "manifest.json", {"sources": [old, new]})
            for book in (new, new["buildings"], new["buildings"]["nationalVerification"]):
                (folder / RAW / book["archive"]).write_bytes(b"PK\x00\x01")
            write(folder / PUBLIC / "current.json", updated)
            write(folder / area, [2025, 2026])

        self.prepare(SimpleNamespace(prepare=stage))
        self.assertEqual(git("status", "--porcelain"), b"")
        tree, paths = patch_tree(SOURCE, base, self.patch)
        self.assertEqual(len(paths), 6)
        head = review_commit(base, tree, "Add the next year")
        check_statistics(SOURCE, base, head)
        for name in ("osaka-standard-roads", "nta-road-maps"):
            with self.assertRaises(ManualReview):
                check_statistics(name, base, head)
        git("reset", "--hard", head)
        for invalid in ("replacement", "missing", "missing-use", "missing-field", "jump", "roster"):
            altered = deepcopy(updated)
            if invalid == "replacement":
                altered["yearlyVerification"][0]["year"] = 2023
            elif invalid == "missing":
                altered["yearlyVerification"][1]["missingCount"]["areaM2"] = 1
            elif invalid == "missing-use":
                incomplete = deepcopy(row)
                incomplete["byUse"]["smallResidential"]["assessedThousandYen"] = None
                altered["yearlyVerification"][1]["missingCount"] = missing_land_counts({"27100": incomplete})
            elif invalid == "missing-field":
                del altered["yearlyVerification"][1]["missingCount"]["taxableThousandYen"]
            elif invalid == "jump":
                altered["through"] = 2027
            else:
                altered["areas"]["27101"] = "other"
            write(PUBLIC / "current.json", altered)
            git("add", "data")
            invalid_head = review_commit(base, git("write-tree").decode().strip(), "Hold")
            with self.subTest(invalid=invalid), self.assertRaises(ManualReview):
                check_statistics(SOURCE, base, invalid_head)
        write(RAW / "other.py", {})
        git("add", "data")
        with self.assertRaises(UpdateError):
            validate_paths(SOURCE, base, git("write-tree").decode().strip())
