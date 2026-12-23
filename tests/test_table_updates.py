"""Rehearse discovery → read-only validation → publisher → future restore in a disposable Git."""
from contextlib import chdir, redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
import io
import os
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from land_release_fixture import Fixture
from land_sources import ROOT
from prepare_housing_starts_update import make_patch
from publish_retail_rent import json_bytes
from source_update_errors import ManualReview, RetrySource
from source_update_pr import UpdateError, git, patch_tree, sha, validate_paths
import table_archive as archive
import table_proposal as proposal
from table_restore import placements, previous_path
from table_sources import TABLES, adopted, ledger, manifest_paths, table_path
import table_updates as updates


SOURCE = "resident-registry"
URL = "https://www.e-stat.go.jp/stat-search/file-download?statInfId=000040479049&fileKind=0"


def workbook(content):
    return dict(file="juki2026.xlsx", reference_date="2026-01-01", statistical_table_id="000040479049",
                upstream_filename="26ssjin.xlsx", source_url=URL, catalog_release_or_updated_date="2026-07-29",
                sha256=sha256(content).hexdigest(), size_bytes=len(content))


def store(base, path, content):
    target = base / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)


class UpdatedTable(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.temp / "repo"
        self.enterContext(patch.dict(TABLES, {SOURCE: TABLES[SOURCE]}, clear=True))
        self.target = archive.targets(ROOT)[SOURCE]
        self.server = Fixture(self.temp / "server", self.target)
        self.server.body = archive.credit(ROOT, self.target)
        store(self.root, "data/archive/groups.json", (ROOT / "data/archive/groups.json").read_bytes())
        store(self.root, archive.CREDITS / (self.target.tag + ".md"), self.server.body.encode())
        store(self.root, ".gitignore", (ROOT / ".gitignore").read_bytes())
        self.manifest, = manifest_paths(SOURCE)
        self.old, self.new = b"first", b"revised"
        self.doc = {"files": [workbook(self.old)]}
        original = adopted(SOURCE, lambda _: self.doc)
        self.path, = original
        row = original[self.path]
        row.update(sha256=row["sourceSha256"], bytes=row["sourceBytes"], revision=1)
        row["assetId"] = self.server.seed(archive.blob(row).name, archive.label(SOURCE, row), self.old)["id"]
        self.receipts = dict(source=SOURCE, tag=self.target.tag, terms=TABLES[SOURCE][1], records=[row])
        store(self.root, ledger(SOURCE), json_bytes(self.receipts))
        store(self.root, self.manifest, json_bytes(self.doc))
        self.enterContext(chdir(self.root))
        git("init", "-q")
        git("add", "-A")
        git("-c", "user.name=Fixture", "-c", "user.email=test@invalid.local", "-c", "commit.gpgsign=false",
            "commit", "-qm", "Before correction")
        self.base = sha(git("rev-parse", "HEAD"))
        self.candidate = dict(year=2026, statisticalTableId="000040479049", publishedOrUpdated="2026-07-29")
        self.plan = {"revision": "review", "changed": True, "candidates": [self.candidate],
                     "observation": {"files": [self.candidate]}}
        self.folder = self.temp / "verified-tables"
        self.patch = self.temp / "data.patch"
        self.archived = Path(previous_path(SOURCE, row))
        self.enterContext(redirect_stdout(io.StringIO()))

    def prepare(self, *, retained=None):
        def stage(root, work, plan):
            files = {self.manifest.with_name("listing-observation.json"): json_bytes(self.plan["observation"]),
                     self.manifest: json_bytes({"files": [workbook(self.new)]}),
                     self.archived: self.old if retained is None else retained,
                     self.archived.with_name("manifest.json"): json_bytes(workbook(self.old)),
                     self.path: self.new}
            for path, content in files.items():
                store(work, path, content)
            return files.keys()

        make_patch(self.root, self.plan, self.patch, prepare_source=stage)
        self.tree, self.paths = patch_tree(SOURCE, self.base, self.patch)

    def verify(self, *, fetch=None):
        fetch = fetch or Mock(return_value=self.new)
        updates.verify(self.root, SOURCE, self.base, self.patch, self.folder, self.plan, "review", fetch=fetch)
        fetch.assert_called_once_with(URL, archive.MAX_TABLE)

    def finalize(self, ref="refs/heads/main"):
        def client(*, token, permit):
            self.assertEqual(token, "fixture")
            if permit is not None:
                self.assertEqual(permit[0], self.target)
            return self.server.client(*permit[1:]) if permit else self.server.client()

        env = {"RUNNER_TEMP": str(self.temp), "GH_TOKEN": "fixture", "GITHUB_REF": ref,
               "GITHUB_REPOSITORY": self.target.repository}
        with patch.dict(os.environ, env), patch.object(updates, "ROOT", self.root), patch.object(updates, "GitHub", client):
            return updates.finalize(SOURCE, self.tree, self.paths, git, sha)

    def test_cli_recognizes_the_imported_publishers_transport_failure(self):
        # Reproduce running source_update_pr.py as a script while the table
        # publisher also imports it as a module. Retry classification survives.
        self.prepare()
        self.verify()
        cli = runpy.run_path(str(ROOT / "scripts/source_update_pr.py"))
        args = ["source_update_pr.py", "publish", "--source", SOURCE, "--revision", "review",
                "--base", self.base, "--patch", str(self.patch)]
        errors = io.StringIO()
        with (
            patch.dict(os.environ, GITHUB_REPOSITORY=self.target.repository, BASE_BRANCH="main"),
            patch("sys.argv", args),
            patch.object(cli["Review"], "publish", side_effect=lambda *_: self.finalize()),
            patch.object(updates, "append", side_effect=OSError("sensitive URL")),
            redirect_stderr(errors),
        ):
            with self.assertRaises(SystemExit) as exit_status:
                cli["main"]()
        self.assertEqual(exit_status.exception.code, 75)
        self.assertIn("can be retried", errors.getvalue())
        self.assertNotIn("sensitive URL", errors.getvalue())
        self.assertFalse(self.server.writes)

    def test_invalid_verification_times_stop_before_upload(self):
        self.prepare()
        self.verify()
        receipt = self.folder / "verified.json"
        checked = archive.read(self.folder, Path("verified.json"))
        for value in (None, "2030-09-01", "2026-03-04T09:00:00+09:00", "2999-01-01T00:00:00+00:00"):
            receipt.write_bytes(json_bytes(checked | {"verifiedAt": value}))
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.finalize()
        self.assertFalse(self.server.writes)

    def test_replaced_filename_previous_edition_restorable_and_no_binaries_in_commit(self):
        self.prepare()
        self.verify()
        with self.assertRaisesRegex(UpdateError, "must not enter"):
            validate_paths(SOURCE, self.base, self.tree, allow_receipt=True)
        with self.assertRaisesRegex(ValueError, "trusted main"):
            self.finalize("refs/heads/other")
        updated = self.finalize()
        self.assertEqual(self.finalize(), updated)
        self.assertEqual(len(self.server.writes), 1)
        self.assertEqual(self.server.downloads, [2002, 2002])
        self.assertEqual((self.server.folder / "2001").read_bytes(), self.old)
        self.assertEqual((self.server.folder / "2002").read_bytes(), self.new)
        self.assertEqual(self.server.assets[1]["label"], self.server.assets[0]["label"] + "|r2")
        paths = validate_paths(SOURCE, self.base, updated, allow_receipt=True)
        self.assertIn(str(ledger(SOURCE)), paths)
        self.assertFalse(any(map(table_path, paths)))
        read = proposal.reader(updated, git)
        receipts = read(ledger(SOURCE))
        self.assertEqual(receipts["records"][:1], self.receipts["records"])
        checked = archive.read(self.folder, Path("verified.json"))
        self.assertEqual(receipts["records"][1]["verifiedAt"], checked["verifiedAt"])
        self.assertEqual(receipts["records"][1]["retrieved"], checked["records"][0]["retrieved"])
        items = adopted(SOURCE, read)
        archive.reconcile(SOURCE, receipts, items)
        store(self.root, self.archived.with_name("manifest.json"), json_bytes(workbook(self.old)))
        self.assertEqual([(r["assetId"], r["path"]) for r in placements(SOURCE, receipts, items, root=self.root)],
                         [(2001, str(self.archived)), (2002, self.path)])
        with self.assertRaisesRegex(ManualReview, "previous original"):
            proposal.proposed(SOURCE, receipts, items, adopted(SOURCE, lambda _: self.doc))

    def test_changed_original_in_the_patch_cannot_overwrite_a_preserved_copy(self):
        self.prepare(retained=b"other")
        with self.assertRaisesRegex(ManualReview, "changed resident revision bytes"):
            self.verify()
        self.assertFalse(self.server.writes)

    def test_catalogue_and_independent_reread_are_required_before_any_post(self):
        self.prepare()
        self.candidate["statisticalTableId"] = "000000000000"
        with self.assertRaisesRegex(ManualReview, "catalogue"):
            self.verify()
        self.candidate["statisticalTableId"] = "000040479049"
        with self.assertRaisesRegex(RetrySource, "changed"):
            self.verify(fetch=Mock(return_value=self.old))
        self.assertFalse((self.folder / "verified.json").exists())
        self.assertFalse(self.server.writes)

    def test_changed_verified_bytes_or_credit_stop_before_upload(self):
        self.prepare()
        self.verify()
        path = next(self.folder.glob("*.xlsx"))
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            self.finalize()
        path.write_bytes(self.new)
        self.server.body = "source missing"
        with self.assertRaisesRegex(ValueError, "attribution"):
            self.finalize()
        self.assertFalse(self.server.writes)

    def test_unresolved_second_edition_under_a_different_name_needs_review(self):
        self.prepare()
        self.verify()
        title = self.server.assets[0]["label"].rsplit("/", 1)[0] + "/renamed.xlsx|r2"
        data = b"pending"
        self.server.seed(sha256(data).hexdigest() + ".xlsx", title, data)
        with self.assertRaisesRegex(ManualReview, "unresolved"):
            self.finalize()
        self.assertFalse(self.server.writes)

    def test_metadata_only_correction_rereads_same_bytes_without_an_upload(self):
        new_id = "000040779001"
        url = URL.replace("000040479049", new_id)
        self.candidate["statisticalTableId"] = new_id
        corrected = workbook(self.old) | {"statistical_table_id": new_id, "source_url": url}

        def stage(root, work, plan):
            files = {self.manifest: json_bytes({"files": [corrected]}),
                     self.manifest.with_name("listing-observation.json"): json_bytes(self.plan["observation"])}
            for path, content in files.items():
                store(work, path, content)
            return files.keys()

        make_patch(self.root, self.plan, self.patch, prepare_source=stage)
        self.tree, self.paths = patch_tree(SOURCE, self.base, self.patch)
        requested = Mock(return_value=self.old)
        self.candidate["statisticalTableId"] = "000040779002"
        with self.assertRaisesRegex(ManualReview, "catalogue"):
            self.verify(fetch=requested)
        self.candidate["statisticalTableId"] = new_id
        with self.assertRaisesRegex(ValueError, "catalogue"):
            proposal.authorizations(SOURCE, self.plan, {"files": [corrected | {"catalog_release_or_updated_date": "2026-07-01"}]},
                                    [], before=self.doc)
        requested.assert_not_called()
        self.assertEqual(updates.verify(self.root, SOURCE, self.base, self.patch, self.folder,
                                        self.plan, "review", fetch=requested), 1)
        requested.assert_called_once_with(url, archive.MAX_TABLE)
        self.assertEqual(self.finalize(), self.tree)
        self.assertFalse(self.server.writes)

    def test_back_to_a_reviewed_edition_allows_a_future_correction(self):
        # A was superseded by B, then a reviewer restored A. Its old metadata remains in Git.
        previous = self.receipts["records"][0]
        retired = b"withdrawn"
        digest = sha256(retired).hexdigest()
        second = previous | dict(sha256=digest, sourceSha256=digest, sourceBytes=len(retired),
                                 bytes=len(retired), revision=2, assetId=2002)
        self.server.seed(archive.blob(second).name, archive.label(SOURCE, second), retired)
        store(self.root, ledger(SOURCE), json_bytes(self.receipts | {"records": [previous, second]}))
        store(self.root, self.archived.with_name("manifest.json"), json_bytes(workbook(self.old)))
        git("add", "data")
        git("-c", "user.name=Fixture", "-c", "user.email=test@invalid.local", "-c", "commit.gpgsign=false",
            "commit", "-qm", "Reviewed restoration")
        self.base = sha(git("rev-parse", "HEAD"))
        self.prepare()
        self.verify()
        third = proposal.reader(self.finalize(), git)(ledger(SOURCE))["records"][-1]
        self.assertEqual((third["revision"], third["assetId"]), (3, 2003))
        self.assertEqual(len(self.server.writes), 1)


class CatalogueEditionTests(unittest.TestCase):
    def test_family_manifest_cannot_supply_unchecked_dates_or_another_source(self):
        from update_family_source import edition

        for source in proposal.FAMILY:
            before = archive.read(ROOT, manifest_paths(source)[0])
            # A legacy receipt may predate the file digests. Every new
            # proposal must identify the entire currently checked survey.
            revision = edition(source, before["discovery"], [r["sha256"] for r in before["originals"]])
            after = before | {"revision": revision}
            plan = {"revision": revision}
            self.assertEqual(proposal.authorizations(source, plan, after, [], before=before), [])
            for injected in ({"retrievedOn": "2999-01-01"}, {"catalog_release_or_updated_date": "1998-01-01"},
                             {"source": "family-after-school"}, {"schemaVersion": True}):
                with self.subTest(source=source, fields=injected), self.assertRaisesRegex(ValueError, "family source"):
                    proposal.authorizations(source, plan, after | injected, [], before=before)

    def test_monthly_workbook_matches_the_checked_archive_and_retained_history(self):
        from publish_existing_home_sales_volume import ARCHIVE_KEYS, EDITION_KEYS

        for source in ("existing-home-sales-volume", "condo-transactions"):
            before = archive.read(ROOT, manifest_paths(source)[0])
            current = {k: before[k] for k in ARCHIVE_KEYS}
            payload = b"correction"
            digest = sha256(payload).hexdigest()
            name = current["file"].rsplit("-", 1)[0] + "-" + digest[:12] + ".xlsx"
            candidate = {k: current[k] for k in EDITION_KEYS} | {"archiveSha256": digest}
            plan = {"revision": sha256(json_bytes(candidate)).hexdigest(), "candidate": candidate}
            after = before | candidate | {"history": [*before["history"], current], "file": name,
                                          "archiveBytes": len(payload)}
            path = f"data/raw/{source}/{name}"
            row = adopted(source, lambda _: after)[path] | {"sha256": digest, "bytes": len(payload)}
            self.assertEqual(proposal.authorizations(source, plan, after, [row], before=before), [])
            for injected in ({"releasedOn": "1998-01-01"}, {"file": "other.xlsx"}, {"retrievedAt": "2999-12-31"},
                             {"history": []}, {"schemaVersion": True}):
                with self.subTest(source=source, fields=injected), self.assertRaisesRegex(ValueError, "price manifest"):
                    proposal.authorizations(source, plan, after | injected, [row], before=before)

    def test_school_revision_number_alone_triggers_one_official_reread(self):
        source = "family-schools"
        before = archive.read(ROOT, manifest_paths(source)[0])
        after = deepcopy(before)
        listing = after["discovery"]
        revision = listing["releases"][-1]
        revision["releaseCount"] += 1
        plan = {"revision": sha256(json_bytes(dict(source=source, discovery=listing))).hexdigest()}
        after["revision"] = plan["revision"]
        reread = proposal.authorizations(source, plan, after, [], before=before)
        self.assertEqual([row["url"] for row in reread], [revision["url"]])
        with TemporaryDirectory() as tmp:
            dest = Path(tmp) / "verification"
            with self.assertRaises(RetrySource):
                proposal.verify_files(source, [], reread, None, None, dest, fetch=lambda *args: b"replaced")
            self.assertFalse((dest / "verified.json").exists())

    def test_checked_housing_observation_dates_can_differ_but_must_be_real(self):
        first = {"observedOn": "2025-03-31", "files": ["a"]}
        second = first | {"observedOn": "2025-04-01"}
        for observed, listing in ((first, second), (second, first)):
            updates.verify_listing("housing-starts", observed, listing)
        for invalid in ({"files": ["a"]}, first | {"files": ["b"]},
                        *(first | {"observedOn": value} for value in
                          (None, "malformed", "2025-02-29", "20250401", "9999-01-01"))):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                updates.verify_listing("housing-starts", invalid, second)

    def test_housing_publication_date_cannot_be_overridden_by_a_different_field(self):
        source = "housing-starts"
        before = archive.read(ROOT, manifest_paths(source)[0])
        after = deepcopy(before)
        change = after["files"][-1]
        candidate = {k: change[k] for k in ("year", "statisticalTableId", "publishedOrUpdated")}
        plan = {"candidates": [candidate]}
        self.assertEqual(len(proposal.authorizations(source, plan, after, [], before=before)), 1)
        candidate["publishedOrUpdated"] = "2030-01-01"
        change["catalog_release_or_updated_date"] = candidate["publishedOrUpdated"]
        with self.assertRaisesRegex(ValueError, "catalogue"):
            proposal.authorizations(source, plan, after, [], before=before)
