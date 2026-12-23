"""Osaka valuation receipts and offline reconstruction. All candidate PDFs are synthetic."""
from copy import deepcopy
from datetime import date
from unittest.mock import patch
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import annual_osaka_standard_roads as annual
import publish_osaka_standard_roads as roads
from publish_retail_rent import json_bytes
import road_archive as adapter
from source_update_errors import ManualReview
import table_archive as archive
import table_restore as restore
from table_sources import ROADS, adopted
from update_annual_property import plan_for


def store(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


class RoadArchiveTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(adapter, "japan_today", return_value=date(2027, 4, 5)))
        self.temp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.temp / "repo"
        self.cache = self.temp / "cache"
        seed = adapter.RAW / roads.SEED / "manifest.json"
        self.meta = json.loads((ROOT / seed).read_bytes())
        self.content = {}
        for entry in annual.attachments(self.meta).values():
            self.pdf(entry, b"%PDF-1.7 " + entry["file"].encode())
        store(self.root / seed, json_bytes(self.meta))
        self.state = {"current": roads.SEED, "history": {}}
        self.read = archive.local_reader(self.root)
        self.doc = dict(source=ROADS, terms=adapter.TERMS, tag="raw-road-values", records=[])
        self.remember([item | dict(revision=1, sha256=item["sourceSha256"], bytes=item["sourceBytes"])
                       for item in adopted(ROADS, self.read).values()])

    def pdf(self, entry, data):
        digest = sha256(data).hexdigest()
        entry.update(sha256=digest, bytes=len(data))
        self.content[digest] = data

    def remember(self, rows):
        for row in rows:
            digest = row["sha256"]
            number = list(self.content).index(digest) + 1
            self.doc["records"].append(row | {"assetId": number})
            store(self.cache / archive.blob(row).name, self.content[digest])
        archive.validate_ledger(ROADS, self.doc["tag"], self.doc)

    def edition(self, day="2026-12-14", year=2024):
        meta = deepcopy(self.meta)
        meta.update(siteUpdatedOn=day, retrievedOn=day, listingSha256="7" * 64, baseFiscalYear=year)
        if year != self.meta["baseFiscalYear"]:
            meta.update(years=[year])
        return meta

    def propose(self, meta):
        base = meta["baseFiscalYear"]
        relative = f"revisions/{base}/{roads.snapshot_revision(meta)}"
        pointer = deepcopy(self.state)
        if base != self.meta["baseFiscalYear"]:
            pointer["history"][str(self.meta["baseFiscalYear"])] = pointer["current"]
        pointer["current"] = relative
        folder = adapter.RAW / relative
        self.tree = {str(adapter.CURRENT): json_bytes(pointer), str(folder / "manifest.json"): json_bytes(meta)}
        for entry in annual.attachments(meta).values():
            self.tree[str(folder / entry["file"])] = self.content[entry["sha256"]]
        self.paths = list(self.tree)
        self.plan = plan_for(ROADS, annual.describe(self.meta, meta))
        return folder

    def git(self, *args):
        if args[:4] == ("ls-tree", "-z", "proposed", "--"):
            return b"found" if args[4] in self.tree else b""
        self.assertEqual(args[:2], ("cat-file", "blob"))
        tree, name = args[2].split(":", 1)
        self.assertEqual(tree, "proposed")
        return self.tree[name]

    def changes(self):
        return adapter.changes(self.root, "proposed", self.paths, self.git, self.doc)

    def verify(self, rows):
        return adapter.verify_official(self.root, "proposed", self.paths, self.git, self.plan, rows)

    def accept(self, meta):
        folder = self.propose(meta)
        rows, removed = self.changes()
        self.assertEqual(self.verify(rows), 0)
        self.assertEqual(set(removed), {p for p in self.tree if p.endswith(".pdf")})
        self.assertEqual(len(removed), 25)
        self.remember(rows)
        for path in self.tree.keys() - set(removed):
            store(self.root / path, self.tree[path])
        self.meta = meta
        self.state = self.read(adapter.CURRENT)
        return folder, rows

    def restored(self):
        docs = {ROADS: self.doc}
        files = list(restore.selection(self.root, docs, {ROADS}))
        plan = restore.resolve(self.root, files, cache=self.cache, offline=True)
        restore.install(self.root, plan, {}, cache=self.cache)
        return {row["path"]: row["assetId"] for _, row in files}

    def test_seed_and_source_constraints(self):
        self.assertEqual(len(self.restored()), 25)
        row = self.doc["records"][0]
        self.assertTrue(adapter.valid_origin(row["url"]))
        for url in (row["url"] + "?x", row["url"].replace(".jp/", ".jp.example/"), roads.ATTACHMENTS + "../51.pdf"):
            self.assertFalse(adapter.valid_origin(url))
        for fields in (dict(period="2027"), dict(part="27127"), dict(path=row["path"] + ".pdf"),
                       dict(name="other.pdf"), dict(sourceBytes=roads.MAX_PDF_BYTES + 1)):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                adapter.validate(row | fields)

    def test_relocation_including_renamed_pdf_and_next_valuation_cycle(self):
        same = self.edition()
        ward = same["wards"][0]
        old_name = ward["file"]
        ward.update(file="90.pdf", url=roads.ATTACHMENTS + "90.pdf")
        interim, rows = self.accept(same)
        self.assertEqual(rows, [])
        revised = self.edition("2026-12-15")
        self.pdf(revised["guide"], b"%PDF-1.7 revised guide")
        final, rows = self.accept(revised)
        self.assertEqual([(r["part"], r["revision"]) for r in rows], [(adapter.GUIDE, 2)])
        upcoming = self.edition("2027-04-01", 2027)
        current, rows = self.accept(upcoming)
        self.assertEqual(len(rows), 25)
        self.assertEqual({r["revision"] for r in rows}, {1})
        self.assertEqual(self.state["history"], {"2024": str(final.relative_to(adapter.RAW))})
        # No PDF was written into our simulated Git checkout before the restore.
        self.assertFalse(list(self.root.rglob("*.pdf")))
        ids = self.restored()
        self.assertEqual(len(ids), 100)
        self.assertEqual(len(set(ids.values())), 26)
        previous = adapter.RAW / roads.SEED / old_name
        for folder in (interim, final, current):
            path = folder / "90.pdf"
            self.assertEqual(ids[str(path)], ids[str(previous)])
            self.assertEqual((self.root / path).read_bytes(), (self.root / previous).read_bytes())
        self.assertEqual(roads.read_archive_state(self.root / adapter.RAW), (self.state, upcoming))

    def test_reversion_needs_manual_review(self):
        old = self.meta["wards"][0]
        revised = self.edition()
        self.pdf(revised["wards"][0], b"%PDF-1.7 corrected")
        self.accept(revised)
        rollback = self.edition("2026-12-16")
        rollback["wards"][0] = old
        self.propose(rollback)
        with self.assertRaises(ManualReview):
            self.changes()

    def test_unadopted_correction_stays_out_of_the_worktree(self):
        proposed = self.edition()
        self.pdf(proposed["guide"], b"%PDF-1.7 proposal")
        folder = self.propose(proposed)
        rows, _ = self.changes()
        self.remember(rows)
        paths = self.restored()
        self.assertEqual(sum(p.startswith("archive-only/") for p in paths), 1)
        self.assertFalse((self.root / folder).exists())
        self.assertFalse((self.root / "archive-only").exists())

    def test_every_staged_pdf_is_required_and_checked_even_when_reused(self):
        folder = self.propose(self.edition())
        target = str(folder / self.meta["guide"]["file"])
        for path in (target, str(folder / "manifest.json"), str(adapter.CURRENT)):
            self.paths = list(self.tree.keys() - {path})
            with self.assertRaises(ValueError):
                self.changes()
        self.paths = list(self.tree)
        self.tree[target] += b"extra"
        with self.assertRaises(ValueError):
            self.changes()
        for data in (b"bad signature", b"%PDF-1.7 " + b"x" * roads.MAX_PDF_BYTES):
            meta = self.edition()
            self.pdf(meta["guide"], data)
            self.propose(meta)
            with self.assertRaises(ValueError):
                self.changes()

    def test_official_plan_identifies_every_new_receipt(self):
        revised = self.edition()
        self.pdf(revised["guide"], b"%PDF-1.7 guide")
        self.propose(revised)
        rows, _ = self.changes()
        row, = rows
        for wrong in ([], rows + rows, [row | {"sha256": "a" * 64}], [row | {"bytes": 1}]):
            with self.subTest(rows=len(wrong)), self.assertRaises(ValueError):
                self.verify(wrong)

    def test_ward_coverage_and_revision_are_checked_before_reading_pdfs(self):
        for issue in ("missing ward", "duplicate filename", "incorrect license", "tampered manifest"):
            meta = self.edition()
            if issue == "missing ward":
                meta["wards"].pop()
            elif issue == "duplicate filename":
                ward = meta["wards"][0]
                meta["wards"][1].update(file=ward["file"], url=ward["url"])
            elif issue == "incorrect license":
                meta["license"] = "https://example.com/"
            relative = f"revisions/2024/{roads.snapshot_revision(meta)}"
            if issue == "tampered manifest":
                meta["siteUpdatedOn"] = "2026-12-13"
            store(self.root / adapter.CURRENT, json_bytes(dict(current=relative, history={})))
            store(self.root / adapter.RAW / relative / "manifest.json", json_bytes(meta))
            with self.subTest(issue=issue), self.assertRaises(ValueError):
                adapter.adopted(self.read)

    def test_manifest_dates_and_index_are_bound_before_upload(self):
        candidate = self.edition()
        self.pdf(candidate["wards"][0], b"%PDF-1.7 new value")
        folder = self.propose(candidate)
        self.assertEqual(self.verify(self.changes()[0]), 0)
        for fields in ({"listingSha256": "b" * 64}, {"retrievedOn": "2027-04-06"}):
            self.tree[str(folder / "manifest.json")] = json_bytes(candidate | fields)
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.verify(self.changes()[0])
        self.assertIsNone(annual.describe(candidate, candidate | {"listingSha256": "a" * 64}))

    def test_plan_substitution_and_incomplete_history(self):
        revised = self.edition()
        self.pdf(revised["wards"][0], b"%PDF-1.7 candidate")
        self.propose(revised)
        plan = self.plan
        self.pdf(revised["wards"][0], b"%PDF-1.7 substituted")
        self.propose(revised)
        self.plan = plan
        with self.assertRaises(ValueError):
            self.verify(self.changes()[0])
        self.propose(self.edition("2027-04-01", 2027))
        pointer = json.loads(self.tree[str(adapter.CURRENT)])
        self.tree[str(adapter.CURRENT)] = json_bytes(pointer | {"history": {}})
        with self.assertRaises(ValueError):
            self.changes()

    def test_missing_receipt_or_bad_manifest_cannot_fall_back_to_seed(self):
        items = adapter.adopted(self.read)
        with self.assertRaises(ValueError):
            adapter.reconcile({"records": self.doc["records"][1:]}, items)
        store(self.root / adapter.CURRENT, json_bytes(dict(current="../2024", history={})))
        with self.assertRaises(ValueError):
            adapter.adopted(self.read)
