"""Replay actual monthly tables in a clean repository, without accessing the network."""

from contextlib import chdir
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_existing_home_sales_volume as volume
import publish_reins as publish
from publish_reins import ACTIVITY, CONTRACTS, json_bytes
from reins_listing import ARCHIVE, SOURCE, report_url
from source_update_pr import git, UpdateError, validate_paths
from statistics_update_policy import check_statistics, check_volume_series, ManualReview
from table_policy_fixture import append_receipts
import update_reins as update
from verify_public_data import select_checks


def source_tables(source, until):
    raw = publish.DATA / "raw" / source
    editions = publish.read_manifest(raw, source)["editions"]
    return raw, [item for item in editions if item["month"] <= until]


def listing(source, month):
    title = "成約物件動向" if source == CONTRACTS else "活用状況"
    return (f'<a href="{report_url(source, month)}">指定流通機構の{title}について'
            f'（{month[:4]}年{int(month[-2:])}月）</a>').encode()


class MarketUpdates(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.repo = self.root / "repository"
        self.repo.mkdir()
        self.enterContext(chdir(self.repo))
        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")

    def commit(self):
        git("add", "data")
        git("commit", "-qm", "Retain statistical release")
        return git("rev-parse", "HEAD").decode().strip()

    def setup_reins(self, source, until):
        original, entries = source_tables(source, until)
        raw = Path("data/raw") / source
        (raw / "tables").mkdir(parents=True)
        for entry in entries:
            shutil.copyfile(original / entry["file"], raw / entry["file"])
        adopted = publish.manifest_for(source, entries)
        (raw / "manifest.json").write_bytes(json_bytes(adopted))
        publish.write_files(Path("data/published") / source, publish.release_files(raw, source))
        return adopted, self.commit()

    def apply_reins(self, source, adopted, month):
        original, entries = source_tables(source, month)
        pages = json.loads((original / entries[-1]["file"]).read_bytes())["pages"]
        remote = {SOURCE: listing(source, month), report_url(source, month): b"%PDF sample"}
        # Only the tables are retained in Git. The previous PDF check has its
        # own fixture with a known digest below.
        self.enterContext(patch.object(update, "previous_correction", return_value={}))
        plan = update.check(source, adopted, fetcher=remote.__getitem__)
        self.assertTrue(plan["changed"])
        target = self.root / "update.patch"
        with patch.object(update, "extract_pages", return_value=pages):
            update.make_patch(self.repo, plan, target, prepare_source=update.prepare,
                              dataset=source, fetcher=remote.__getitem__)
        self.assertFalse(git("status", "--porcelain"))
        git("apply", "--index", str(target))
        manifest = publish.read_manifest(Path("data/raw") / source, source)
        self.assertFalse(update.check(source, manifest, fetcher=remote.__getitem__)["changed"])
        return self.commit()

    def test_replay_prefectural_condo_and_house_month_and_preserve_history(self):
        adopted, base = self.setup_reins(CONTRACTS, "2026-10")
        head = self.apply_reins(CONTRACTS, adopted, "2026-11")
        paths = validate_paths(CONTRACTS, base, head)
        self.assertEqual(select_checks(paths)[0], (CONTRACTS,))
        self.assertEqual(sum("/areas/" in f for f in paths), 57)
        self.assertIn("data/published/reins-monthly/2026-11.json", paths)
        check_statistics(CONTRACTS, base, head)
        area = json.loads(Path("data/published/reins-monthly/areas/27.json").read_bytes())
        self.assertEqual(len(area["rows"]), 107)
        self.assertEqual(area["rows"][0]["month"], "2018-01")
        row = area["rows"][-1]
        self.assertEqual(row["existing_condominium"]["contract_count"], 761)
        self.assertEqual(row["existing_condominium"]["average_price_per_sqm_man_yen"], 54.55)
        self.assertEqual(row["existing_detached_house"]["contract_count"], 554)
        path = Path("data/published/reins-monthly/current.json")
        catalog = json.loads(path.read_bytes())
        note, = catalog["areas"]["hokuriku"]["qualityNotes"]
        self.assertEqual(note["field"], "average_age_years")
        self.assertFalse(note["useForComparison"])
        catalog["reportsByMonth"]["2026-01"] = catalog["reportsByMonth"]["2026-11"]
        path.write_bytes(json_bytes(catalog))
        with self.assertRaisesRegex(ManualReview, "REINS history changed"):
            check_statistics(CONTRACTS, base, self.commit())

    def test_year_on_year_changes_must_agree_with_the_underlying_table(self):
        raw, entries = source_tables(CONTRACTS, "2026-11")
        observations, summary = publish.read_tables(raw, CONTRACTS, entries[-1])
        previous = observations["2025-11"]["全国"]["existing_condominium"]
        current = observations["2026-11"]["全国"]["existing_condominium"]
        row = summary["series"]["existing_condominium"]["rows"][0]
        for field in ("average_price_yoy_pct", "contract_count_yoy_pct"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "year-on-year"):
                publish.verify_summary({**row, field: 99999.99}, current, previous)

    def test_replay_both_activity_sides_and_reject_retained_table_edits(self):
        adopted, base = self.setup_reins(ACTIVITY, "2026-09")
        head = self.apply_reins(ACTIVITY, adopted, "2026-10")
        check_statistics(ACTIVITY, base, head)
        area = json.loads(Path("data/published/reins-activity/areas/kinki.json").read_bytes())
        self.assertEqual(len(area["rows"]), 58)
        row = area["rows"][-1]
        for side, values in (("sale", (8954, 1622, 23197)), ("rent", (32353, 8069, 68477))):
            self.assertEqual(row[side]["condominium"], dict(zip(
                ("new_registrations", "contract_reports", "month_end_registrations"), values)))
        path = Path("data/raw") / ACTIVITY / adopted["editions"][0]["file"]
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            publish.release_files(path.parents[1], ACTIVITY)
        with self.assertRaises(UpdateError):
            validate_paths(ACTIVITY, base, self.commit())

    def test_same_month_replacement_is_retained_and_needs_review(self):
        adopted, base = self.setup_reins(ACTIVITY, "2026-10")
        head = self.apply_reins(ACTIVITY, adopted, "2026-10")
        entries = publish.read_manifest(Path("data/raw") / ACTIVITY, ACTIVITY)["editions"]
        self.assertEqual(entries[:-1], adopted["editions"])
        self.assertNotEqual(entries[-2]["pdfSha256"], entries[-1]["pdfSha256"])
        catalog = json.loads(Path("data/published/reins-activity/current.json").read_bytes())
        self.assertEqual(catalog["reportsByMonth"]["2026-10"], entries[-2]["pdfSha256"])
        for entry in entries[-2:]:
            self.assertEqual(catalog["reports"][entry["pdfSha256"]]["month"], "2026-10")
        with self.assertRaisesRegex(ManualReview, "exactly one month"):
            check_statistics(ACTIVITY, base, head)

    def test_check_fills_missing_months_and_rechecks_before_writing(self):
        _, entries = source_tables(ACTIVITY, "2026-08")
        entries[-1]["pdfSha256"] = sha256(b"august").hexdigest()
        adopted = publish.manifest_for(ACTIVITY, entries)
        september, october = (report_url(ACTIVITY, m) for m in ("2026-09", "2026-10"))
        remote = {SOURCE: listing(ACTIVITY, "2026-10"), ARCHIVE + "2026/": b"",
                  report_url(ACTIVITY, "2026-08"): b"august",
                  september: b"september", october: b"october"}
        with self.assertRaisesRegex(update.ManualReview, "official archive"):
            update.check(ACTIVITY, adopted, fetcher=remote.__getitem__)
        remote[ARCHIVE + "2026/"] = f'<a href="{september}">2026年9月</a>'.encode()
        plan = update.check(ACTIVITY, adopted, fetcher=remote.__getitem__)
        self.assertEqual(list(plan["candidate"]["issues"]), ["2026-09", "2026-10"])
        remote[entries[-1]["url"]] = b"revised august"
        corrected = update.check(ACTIVITY, adopted, fetcher=remote.__getitem__)
        self.assertEqual(list(corrected["candidate"]["issues"]), ["2026-08", "2026-09", "2026-10"])
        self.assertNotEqual(plan["revision"], corrected["revision"])
        remote[entries[-1]["url"]] = b"august"
        original, _ = self.setup_reins(ACTIVITY, "2026-08")
        with patch.object(update, "previous_correction", return_value={}):
            checked = update.check(ACTIVITY, original, fetcher=remote.__getitem__)
        remote[october] = b"new edition"
        with patch.object(update, "previous_correction", return_value={}), self.assertRaises(update.RetrySource):
            update.prepare(self.repo, self.root / "stage", checked, dataset=ACTIVITY, fetcher=remote.__getitem__)
        self.assertFalse((self.root / "stage").exists())
        remote[SOURCE] = listing(ACTIVITY, "2026-07")
        with self.assertRaisesRegex(update.ManualReview, "predates"):
            update.check(ACTIVITY, adopted, fetcher=remote.__getitem__)

    def test_volume_allows_seasonal_revisions_but_holds_earlier_sample_corrections(self):
        released = volume.read_manifest(volume.RAW)
        entries = [{key: item[key] for key in volume.ARCHIVE_KEYS} for item in [*released["history"], released]]
        raw, published = Path("data/raw") / volume.DATASET, Path("data/published") / volume.DATASET
        raw.mkdir(parents=True)
        published.mkdir(parents=True)
        (self.repo / ".gitignore").write_text("*.xlsx\n", encoding="utf-8")
        editions = []
        for i in range(2):
            manifest = {**released, **entries[i], "history": entries[:i]}
            shutil.copyfile(volume.RAW / manifest["file"], raw / manifest["file"])
            (raw / "manifest.json").write_bytes(json_bytes(manifest))
            _, release = volume.load_release(raw)
            volume.write_release(published, release)
            append_receipts(volume.DATASET)
            editions.append((self.commit(), release["series"][-1]))
        (base, previous), (head, current) = editions
        check_statistics(volume.DATASET, base, head)
        self.assertEqual(current["name"], "大阪府")
        with patch.dict(current["rows"][-1]["values"]["total"], seasonallyAdjustedIndex=661.0):
            with self.assertRaisesRegex(ManualReview, "Large monthly value"):
                check_volume_series(previous, current)
        (raw / "manifest.json").write_bytes(json_bytes({**manifest, "history": []}))
        with self.assertRaisesRegex(ValueError, "Unexpected or missing retained"):
            volume.load_release(raw)
        current["rows"][0]["values"]["total"]["sampleCount"] += 1
        with self.assertRaisesRegex(ManualReview, "Earlier sales volume"):
            check_volume_series(previous, current)


if __name__ == "__main__":
    unittest.main()
