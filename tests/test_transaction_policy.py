"""Replay monthly adoption in a disposable repository, after data verification."""

from contextlib import chdir
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from market_region_files import regional_files
from publish_condo_transactions import ARCHIVE_KEYS, RAW, PUBLISHED, json_bytes, write_release
from source_update_pr import LAND_COUNTS, TRANSACTIONS, UpdateError, git, validate_paths
from statistics_update_policy import ManualReview, check_statistics, check_transaction_series
from table_archive import ledger
from table_policy_fixture import append_receipts


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json_bytes(value))


def commit():
    git("add", "data")
    git("commit", "-qm", "Fixture for admission of a verified update")
    return git("rev-parse", "HEAD").decode().strip()


class TransactionPolicyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")

    def test_transaction_patch_uses_all_regions_and_keeps_archived_workbook(self):
        # The verifier checks exact workbook bytes; exercise the independent
        # admission gate here with a preceding month and a synthetic archive.
        source = TRANSACTIONS
        raw = Path("data/raw") / source
        published = Path("data/published") / source
        current = json.loads((PUBLISHED / "current.json").read_bytes())
        archive = json.loads((RAW / "manifest.json").read_bytes())
        edition = next(item for item in [*archive["history"], archive] if item["through"] == "2026-08")
        latest = {**archive, **edition, "history": []}
        earlier = {**latest, "file": "transactions-2026-07-aaaaaaaaaaaa.xlsx",
                   "archiveSha256": "a" * 64, "through": "2026-07", "releasedOn": "2026-11-01"}
        latest["history"] = [{key: earlier[key] for key in ARCHIVE_KEYS}]
        commits = []
        for entry in (earlier | {"releasedOn": "2026-10-31"}, earlier, latest):
            write(raw / "manifest.json", entry)
            append_receipts(source)
            snap = {**current, **{key: entry[key] for key in ARCHIVE_KEYS}, "series": deepcopy(current["series"])}
            for area in snap["series"]:
                # Isolate the test from revisions to later published editions.
                area["rows"] = [{"month": month, "count": 20, "areaSqm": 1300}
                                for month in ("2026-07", "2026-08") if month <= entry["through"]]
            write_release(published, snap)
            commits.append(commit())
        original, corrected, head = commits
        # A reviewed change to the prior release date leaves its receipt intact.
        with self.assertRaises(ManualReview):
            check_statistics(source, original, corrected)
        check_statistics(source, corrected, head)
        self.assertEqual(len(regional_files(snap)), 17)
        # A workbook may enter the collector's patch only as an addition.
        # The eventual review tree must exclude even that addition.
        workbook = raw / earlier["file"]
        workbook.write_bytes(b"original")
        archived = commit()
        with self.assertRaises(UpdateError):
            validate_paths(source, corrected, archived, allow_receipt=True)
        workbook.write_bytes(b"replaced")
        with self.assertRaises(UpdateError):
            validate_paths(source, archived, commit())

    def test_transaction_revisions_must_be_recent_and_small(self):
        rows = [{"month": f"2026-{month:02}", "count": 100, "areaSqm": 6500} for month in range(1, 6)]
        old = {"rows": deepcopy(rows[:-1])}
        rows[1]["count"] += 1
        check_transaction_series(old, {"rows": rows})
        for index, key, value in [(1, "count", 106), (0, "areaSqm", 6501), (3, "month", "2025-02"),
                                  (4, "count", 0), (4, "areaSqm", 500)]:
            changed = deepcopy(rows)
            changed[index][key] = value
            with self.subTest(index=index, key=key), self.assertRaises(ManualReview):
                check_transaction_series(old, {"rows": changed})

    def land_release(self, month, previous=None):
        raw = Path("data/raw") / LAND_COUNTS
        published = Path("data/published") / LAND_COUNTS
        year = int(month[:4])
        digest = sha256(month.encode()).hexdigest()
        entry = {"year": year, "file": f"workbooks/{year}-{digest[:12]}.xls", "sha256": digest, "bytes": 1000,
                 "url": f"https://www.mlit.go.jp/common/{year}.xls"}
        manifest = {"editions": [], "history": []}
        if previous:
            manifest = json.loads((raw / "manifest.json").read_bytes())
            if not month.endswith("-01"):
                manifest["history"].append(manifest["editions"].pop())
        manifest["editions"].append(entry)
        write(raw / "manifest.json", manifest)
        if not previous:
            write(raw / "references/manifest.json", {"sources": []})
        append_receipts(LAND_COUNTS)
        months = [] if not previous else json.loads((published / "current.json").read_bytes())["months"]
        area = {"through": month, "lastReportedMonth": month, "path": "areas/27127.json", "sha256": month}
        index = {"through": month, "months": [*months, {"month": month, "reportedAreas": 1850,
                                                        "totalCount": 100000, "sha256": month}],
                 "areas": {"27127": area}, "catalogs": {"27": {"path": "catalogs/27.json"}}}
        write(published / "current.json", index)
        write(published / "areas/27127.json", area)
        write(published / "catalogs/27.json", index)
        return entry, index, commit()

    def test_land_admission_new_year_monthly_append_and_hold_on_revision(self):
        december, _, first = self.land_release("2025-12")
        january, _, base = self.land_release("2026-01", december)
        check_statistics(LAND_COUNTS, first, base)
        _, update, head = self.land_release("2026-02", january)
        path = Path("data/published") / LAND_COUNTS / "current.json"
        check_statistics(LAND_COUNTS, base, head)
        for key, value in [("sha256", "changed"), ("reportedAreas", 1600), ("totalCount", 32000)]:
            candidate = deepcopy(update)
            candidate["months"][-2 if key == "sha256" else -1][key] = value
            write(path, candidate)
            with self.subTest(key=key), self.assertRaises(ManualReview):
                check_statistics(LAND_COUNTS, base, commit())
        update["areas"]["27127"]["lastReportedMonth"] = "2025-12"
        write(path, update)
        with self.assertRaisesRegex(ManualReview, "municipal month"):
            check_statistics(LAND_COUNTS, base, commit())
        write(path.parent / "areas/27127-unexpected.json", {})
        with self.assertRaises(UpdateError):
            validate_paths(LAND_COUNTS, base, commit(), allow_receipt=True)

    def test_land_receipts_are_strictly_appended_and_checked_against_git_manifests(self):
        previous, _, base = self.land_release("2026-01")
        entry, _, head = self.land_release("2026-02", previous)
        path = ledger(LAND_COUNTS)
        doc = json.loads(path.read_bytes())
        old, added = doc["records"]
        self.assertEqual(added["revision"], 2)
        manifest = Path("data/raw") / LAND_COUNTS / "manifest.json"
        adopted = json.loads(manifest.read_bytes())
        # Only Git blobs from the exact comparison may affect the decision.
        write(path, {})
        write(manifest, {})
        check_statistics(LAND_COUNTS, base, head)
        write(manifest, adopted)
        path.write_bytes(git("show", f"{base}:{path}"))
        with self.assertRaisesRegex(ManualReview, "Missing table archive"):
            check_statistics(LAND_COUNTS, base, commit())
        for change in (
            {"assetId": None}, {"assetId": True}, {"assetId": old["assetId"]},
            {"bytes": 999}, {"sourceBytes": 999, "bytes": 999},
            {"sha256": "0" * 64, "sourceSha256": "0" * 64},
            {"url": previous["url"].replace("2026", "2025")}, {"name": "wrong.xls"},
            {"revision": 1}, {"revision": 2.0}, {"originalName": 1}, {"untrusted": True},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                write(path, doc | {"records": [old, added | change]})
                check_statistics(LAND_COUNTS, base, commit())
        for changed in (
            {"tag": "raw-other"}, {"records": [old | {"assetId": 99}, added]},
            {"records": [added, old]}, {"records": [added | {"revision": 1}]},
            {"records": [old, added, added]}, {"records": [old]},
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                write(path, doc | changed)
                check_statistics(LAND_COUNTS, base, commit())
        write(path, doc)
        for changed in ({"history": []}, {"editions": [entry | {"bytes": 999}]}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                write(manifest, adopted | changed)
                check_statistics(LAND_COUNTS, base, commit())
        # Matching receipts alone must not authorize an arbitrary new file.
        write(manifest, adopted | {"editions": [entry | {"file": "unexpected.xls"}]})
        write(path, doc | {"records": [old, added | {"path": str(manifest.parent / "unexpected.xls")}]})
        with self.assertRaises(ValueError):
            check_statistics(LAND_COUNTS, base, commit())

    def test_land_reviewed_url_change_allows_only_the_following_month(self):
        old, _, original = self.land_release("2026-01")
        manifest = Path("data/raw") / LAND_COUNTS / "manifest.json"
        moved = old | {"url": "https://www.mlit.go.jp/common/002026001.xls"}
        write(manifest, {"history": [], "editions": [moved]})
        corrected = commit()
        with self.assertRaises(ManualReview):
            check_statistics(LAND_COUNTS, original, corrected)
        _, _, head = self.land_release("2026-02", moved)
        check_statistics(LAND_COUNTS, corrected, head)
        with self.assertRaises(ManualReview):
            check_statistics(LAND_COUNTS, original, head)

        # Rewriting the retained receipt to match the new URL would erase provenance.
        path = ledger(LAND_COUNTS)
        doc = json.loads(path.read_bytes())
        self.assertEqual(doc["records"][0]["url"], old["url"])
        doc["records"][0].update(url=moved["url"], name="002026001.xls")
        write(path, doc)
        with self.assertRaisesRegex(ManualReview, "archive history"):
            check_statistics(LAND_COUNTS, corrected, commit())

    def test_land_old_receipt_must_still_identify_the_same_table_and_bytes(self):
        old, _, start = self.land_release("2026-01")
        path = ledger(LAND_COUNTS)
        for change in (
            {"period": "2025"}, {"part": "other"}, {"bytes": 999, "sourceBytes": 999},
            {"sha256": "f" * 64, "sourceSha256": "f" * 64},
            {"path": f"data/raw/{LAND_COUNTS}/workbooks/other.xls"},
        ):
            git("reset", "--hard", start)
            doc = json.loads(path.read_bytes())
            doc["records"][0].update(change)
            write(path, doc)
            base = commit()
            _, _, head = self.land_release("2026-02", old)
            with self.subTest(change=change), self.assertRaises(ValueError):
                check_statistics(LAND_COUNTS, base, head)

    def test_a_reviewed_reference_can_share_the_same_retained_attachment(self):
        old, _, _ = self.land_release("2026-01")
        raw = Path("data/raw") / LAND_COUNTS
        reference = old | {"file": old["file"].replace("workbooks/", "references/")}
        write(raw / "references/manifest.json", {"sources": [reference]})
        doc = append_receipts(LAND_COUNTS)
        inconsistent = commit()
        _, _, candidate = self.land_release("2026-02", old)
        with self.assertRaises(ManualReview):
            check_statistics(LAND_COUNTS, inconsistent, candidate)
        git("reset", "--hard", inconsistent)
        original, reference_record = doc["records"]
        reference_record["assetId"] = original["assetId"]
        write(ledger(LAND_COUNTS), doc)
        base = commit()
        _, _, head = self.land_release("2026-02", old)
        check_statistics(LAND_COUNTS, base, head)

    def test_unadopted_workbook_does_not_block_the_next_verified_month(self):
        previous, _, _ = self.land_release("2026-01")
        path = ledger(LAND_COUNTS)
        doc = json.loads(path.read_bytes())
        original, = doc["records"]
        withdrawn = sha256(b"withdrawn edition").hexdigest()
        doc["records"].append(original | dict(path=original["path"].replace(original["sha256"][:12], withdrawn[:12]),
                                              sourceSha256=withdrawn, sha256=withdrawn, revision=2, assetId=9100))
        write(path, doc)
        rejected = commit()
        _, _, next_month = self.land_release("2026-02", previous)
        current = json.loads(path.read_bytes())
        self.assertEqual(current["records"][-1]["revision"], 3)
        check_statistics(LAND_COUNTS, rejected, next_month)
        current["records"][1]["assetId"] = 9101
        write(path, current)
        with self.assertRaisesRegex(ManualReview, "history"):
            check_statistics(LAND_COUNTS, rejected, commit())


if __name__ == "__main__":
    unittest.main()
