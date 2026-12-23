"""The scheduler, binary patch publisher and admission policy must agree on the same edition."""

from contextlib import chdir, redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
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
from land_sources import ROOT
from publish_property_assessments import LAND_USES, MEASURES, missing_land_counts, source_page
from publish_property_tax_receipts import source_urls
from source_registry import ANNUAL_PROPERTY
from source_update_errors import LocalUpdateError, PublicationPending
from source_update_pr import git, patch_tree, review_commit, sha, validate_paths, UpdateError
from statistics_update_policy import check_statistics, ManualReview
from table_archive import ledger
from table_policy_fixture import append_receipts
from table_proposal import changes as proposed_tables
from table_updates import receipt_tree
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
        def book(year, table):
            name = f"{year}-table-{table}.xlsx"
            data = b"PK\x00\x01" + name.encode()
            identifier = f"{year}{('2', '22', '22-national').index(table):05d}"
            return dict(year=year, tableNumber=table, archive=name, archiveBytes=len(data),
                        archiveSha256=sha256(data).hexdigest(), source=source_page(year), worksheet="Sheet1",
                        archiveSource=f"https://www.soumu.go.jp/main_content/{identifier}.xlsx")

        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")
        old = {**book(2025, "2"), "buildings": book(2025, "22"), "areaCount": 1, "zeroAreaCount": 0}
        index = {"dataset": SOURCE, "years": [2025], "through": 2025, "yearlyVerification": [old],
                 "areas": {"27100": "old"}, "sha256": {"27100": "a" * 64}}
        write(RAW / "manifest.json", {"sources": [old]})
        receipts = append_receipts(SOURCE)
        shutil.copyfile(ROOT / "data/archive/groups.json", "data/archive/groups.json")
        write(PUBLIC / "current.json", index)
        area = PUBLIC / "areas/27100.json"
        write(area, [2025])
        git("add", "data")
        git("commit", "-qm", "initial")
        base = git("rev-parse", "HEAD").decode().strip()
        land = dict.fromkeys(MEASURES, 0)
        row = {**land, "byUse": {name: land.copy() for name in LAND_USES.values()}}
        new = {**old, **book(2026, "2"), "missingCount": missing_land_counts({"27100": row}),
               "buildings": {**book(2026, "22"), "areaCount": 1, "nationalVerification": book(2026, "22-national")}}
        updated = {**index, "years": [2025, 2026], "through": 2026, "sha256": {"27100": "b" * 64},
                   "yearlyVerification": [old, new]}

        def stage(repo, folder, candidate):
            self.assertNotIn("REINFOLIB_API_KEY", os.environ)
            self.assertEqual(candidate, {"year": 2026})
            shutil.copytree(repo / "data", folder / "data")
            write(folder / RAW / "manifest.json", {"sources": [old, new]})
            for item in (new, new["buildings"], new["buildings"]["nationalVerification"]):
                (folder / RAW / item["archive"]).write_bytes(b"PK\x00\x01" + item["archive"].encode())
            write(folder / PUBLIC / "current.json", updated)
            write(folder / area, [2025, 2026])

        self.prepare(SimpleNamespace(prepare=stage))
        self.assertEqual(git("status", "--porcelain"), b"")
        tree, paths = patch_tree(SOURCE, base, self.patch)
        self.assertEqual(len(paths), 6)
        with self.assertRaises(ValueError):
            check_statistics(SOURCE, base, tree)
        # Only the publisher's receipt and the verified JSON enter the review tree.
        rows, originals = proposed_tables(self.repo, SOURCE, tree, paths, git)
        self.assertEqual(len(rows), 3)
        receipts["records"].extend(row | {"assetId": i} for i, row in enumerate(rows, 2000))
        published = receipt_tree(SOURCE, tree, originals, receipts, git, sha)
        head = review_commit(base, published, "Add the next year")
        self.assertNotIn(b".xlsx", git("ls-tree", "-r", "--name-only", head))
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
            validate_paths(SOURCE, base, git("write-tree").decode().strip(), allow_receipt=True)

    def test_tax_admission_requires_all_three_workbooks_and_both_forms(self):
        def receipt(year, table, part=0):
            name = f"{year}-table-{table}-{part}.xlsx" if part else f"{year}-form-{table}.xlsx"
            identifier = f"{year}00000{table}{part}"
            return dict(archive=name, tableNumber=table, format="xlsx", sourceBytes=len(name),
                        statisticalTableId=identifier, publishedOrUpdated=f"{year + 1}-10-01",
                        sourceSha256=sha256(name.encode()).hexdigest(), **source_urls(identifier, True))

        source = "property-tax-receipts"
        raw = Path("data/raw") / source
        public = Path("data/published") / source
        git("init", "-q")
        entries = []
        revisions = []
        for year in (2025, 2026):
            entry = dict(year=year, areaCount=1, municipalityCount=1, nonApplicableWardCount=0,
                         parts=[dict(receipt(year, t, p), part=p) for t, p in (("06", 1), ("06", 2), ("52", 1))])
            if year == 2026:
                entry["forms"] = [receipt(year, "06"), receipt(year, "52")]
            entries.append(entry)
            write(raw / "manifest.json", {"sources": entries})
            doc = append_receipts(source)
            if year == 2025:
                # The prior year on main reflects a reviewed notice correction.
                entry["parts"][0]["publishedOrUpdated"] = "2026-10-02"
                write(raw / "manifest.json", {"sources": entries})
            index = dict(dataset=source, through=year, yearlyVerification=entries, sha256={"27100": str(year)},
                         years=[item["year"] for item in entries], areas={"27100": "city"})
            write(public / "current.json", index)
            write(public / "areas/27100.json", [year])
            git("add", "data")
            revisions.append(git("write-tree").decode().strip())
        check_statistics(source, *revisions)
        rows = doc["records"]
        self.assertEqual(rows[0]["notice"]["date"], "2026-10-01")
        write(ledger(source), doc | {"records": rows[:3] + rows[3:][::-1]})
        git("add", "data")
        with self.assertRaisesRegex(ManualReview, "archive order"):
            check_statistics(source, revisions[0], git("write-tree").decode().strip())
        for offset in range(3, 8):
            missing = deepcopy(doc)
            missing["records"].pop(offset)
            write(ledger(source), missing)
            git("add", "data")
            with self.subTest(index=offset), self.assertRaises(ValueError):
                check_statistics(source, revisions[0], git("write-tree").decode().strip())

        # Both file names are present, but the form numbers are duplicated or swapped.
        for numbers in (("06", "06"), ("52", "06")):
            forms = entries[-1]["forms"]
            forms[0]["tableNumber"], forms[1]["tableNumber"] = numbers
            write(raw / "manifest.json", {"sources": entries})
            write(public / "current.json", index | {"yearlyVerification": entries})
            write(ledger(source), doc | {"records": rows[:3]})
            append_receipts(source)
            git("add", "data")
            with self.subTest(numbers=numbers), self.assertRaises(ManualReview):
                check_statistics(source, revisions[0], git("write-tree").decode().strip())
