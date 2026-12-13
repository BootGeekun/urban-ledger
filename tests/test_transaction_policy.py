"""Replay monthly adoption in a disposable repository, after data verification."""

from contextlib import chdir
from copy import deepcopy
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
        for entry in (earlier, latest):
            write(raw / "manifest.json", entry)
            (raw / entry["file"]).write_bytes(entry["through"].encode())
            snap = {**current, **{key: entry[key] for key in ARCHIVE_KEYS}, "series": deepcopy(current["series"])}
            for area in snap["series"]:
                # Isolate the test from revisions to later published editions.
                area["rows"] = [{"month": month, "count": 20, "areaSqm": 1300}
                                for month in ("2026-07", "2026-08") if month <= entry["through"]]
            write_release(published, snap)
            commits.append(commit())
        check_statistics(source, *commits)
        self.assertEqual(len(regional_files(snap)), 17)
        (raw / earlier["file"]).write_bytes(b"replaced")
        with self.assertRaises(UpdateError):
            validate_paths(source, commits[0], commit())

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
        entry = {"year": year, "file": f"workbooks/{year}-{month.replace('-', '')}aaaaaa.xls"}
        manifest = {"editions": [], "history": []}
        if previous:
            manifest = json.loads((raw / "manifest.json").read_bytes())
            if not month.endswith("-01"):
                manifest["history"].append(manifest["editions"].pop())
        manifest["editions"].append(entry)
        write(raw / "manifest.json", manifest)
        write(raw / entry["file"], entry)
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
            validate_paths(LAND_COUNTS, base, commit())


if __name__ == "__main__":
    unittest.main()
