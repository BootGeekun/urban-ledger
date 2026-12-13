import csv
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import observe_listing_prices as listing


def observation(day, price, *, source="demo-feed", listing_id="demo-1",
                property_type="existing_condominium", region="27127", area="71.50"):
    return source, listing_id, property_type, region, area, day, price


class ListingObservationsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db = self.root / "observations.sqlite3"
        self.csv = self.root / "observations.csv"
        self.report = self.root / "summary.csv"

    def write_csv(self, rows, fields=listing.INPUT_FIELDS):
        with self.csv.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(fields)
            writer.writerows(rows)

    def run_command(self, *args, db=None):
        output = StringIO()
        errors = StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            status = listing.main(["--db", str(db or self.db), *args])
        return status, output.getvalue(), errors.getvalue()

    def import_csv(self, db=None):
        return self.run_command("import", "--csv", str(self.csv), db=db)

    def saved_rows(self):
        with closing(sqlite3.connect(self.db)) as connection:
            return connection.execute(
                "SELECT source, listing_id, observed_on, asking_price_yen FROM observations "
                "ORDER BY source, listing_id, observed_on"
            ).fetchall()

    def test_earlier_observations_and_rerun_use_observation_dates(self):
        self.write_csv([
            observation("2025-02-12", "34000000"),
            observation("2025-01-16", "36000000", area="71.5"),
            observation("2025-01-03", "18000000", source="other-feed",
                        property_type="land", region="27100", area="105"),
        ])
        self.assertEqual(self.import_csv(), (0, "新規観測 3 件、登録済み 0 件\n", ""))
        self.write_csv([
            observation("2025-02-01", "35000000"),
            observation("2025-01-03", "38000000"),
            observation("2025-01-20", "36500000"),
            observation("2025-01-16", "36000000"),
        ])
        self.assertEqual(self.import_csv(), (0, "新規観測 3 件、登録済み 1 件\n", ""))
        self.assertEqual(self.import_csv(), (0, "新規観測 0 件、登録済み 4 件\n", ""))
        status, output, errors = self.run_command("report", "--output", str(self.report))
        self.assertEqual((status, errors), (0, ""))
        self.assertNotIn("demo-1", output)
        with self.report.open(encoding="utf-8", newline="") as stream:
            summary, other_source = csv.DictReader(stream)
        self.assertEqual(summary, {
            "source": "demo-feed", "listing_id": "demo-1", "property_type": "existing_condominium",
            "region_code": "27127", "area_sqm": "71.50", "first_observed_on": "2025-01-03",
            "first_price_yen": "38000000", "last_observed_on": "2025-02-12",
            "latest_price_yen": "34000000", "previous_price_yen": "35000000",
            "latest_change_yen": "-1000000", "decrease_count": "3",
            "total_decrease_yen": "4500000", "increase_count": "1",
            "total_increase_yen": "500000", "observation_count": "5", "elapsed_days": "40",
            "first_to_latest_change_yen": "-4000000", "first_to_latest_change_pct": "-10.5",
            "latest_change_pct": "-2.9",
        })
        self.assertEqual(other_source["latest_price_yen"], "18000000")
        self.assertEqual(other_source["previous_price_yen"], "")
        self.assertEqual(other_source["latest_change_yen"], "")
        self.assertEqual(other_source["elapsed_days"], "0")
        for path in (self.db, self.report):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_missing_dates_and_unchanged_price_are_counted_correctly(self):
        self.write_csv([
            observation("2025-01-03", "38000000"),
            observation("2025-01-16", "38000000"),
        ])
        self.assertEqual(self.import_csv()[0], 0)
        self.assertEqual(self.run_command("report", "--output", str(self.report))[0], 0)
        with self.report.open(encoding="utf-8", newline="") as stream:
            row = next(csv.DictReader(stream))
        self.assertEqual([row[field] for field in (
            "observation_count", "elapsed_days", "previous_price_yen", "latest_change_yen",
            "decrease_count", "increase_count",
        )], ["2", "13", "38000000", "0", "0", "0"])

    def test_does_not_use_a_git_root_as_a_private_store(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / ".git").mkdir()
            with self.assertRaises(ValueError):
                listing.external_path(Path(root))

    def test_conflicts_roll_back_the_entire_import(self):
        original = observation("2025-01-03", "38000000")
        self.write_csv([original])
        self.assertEqual(self.import_csv()[0], 0)
        new = observation("2025-01-03", "40000000", listing_id="demo-2")
        for invalid, message in (
            (observation("2025-01-03", "37500000"), "売出価格が一致しません"),
            (observation("2025-01-16", "36000000", area="72.50"), "面積が一致しません"),
            (observation("2025-01-16", "36000000", region="27"), "地域または面積"),
            (observation("2025-01-16", "36000000", property_type="land"), "種別、地域または面積"),
            (observation("2025-02-31", "36000000"), "observed_on"),
        ):
            with self.subTest(message=message):
                self.write_csv([new, invalid])
                status, output, errors = self.import_csv()
                self.assertEqual((status, output), (2, ""))
                self.assertIn(message, errors)
                self.assertEqual(self.saved_rows(), [
                    ("demo-feed", "demo-1", "2025-01-03", 38000000),
                ])

    def test_duplicate_or_invalid_fields_do_not_create_database(self):
        valid = observation("2025-01-03", "38000000")
        url = "https://example.invalid/private"
        for rows, fields, message in (
            ([valid, valid], listing.INPUT_FIELDS, "重複"),
            ([(*valid, "架空の住所")], (*listing.INPUT_FIELDS, "address"), "指定の7列"),
            ([valid, (*valid, "余分な値")], listing.INPUT_FIELDS, "列数"),
            ([valid, observation("2025-01-03", "38000000", listing_id=url)], listing.INPUT_FIELDS, "listing_id"),
            ([valid, observation("2025-01-03", "38000000", region="大阪市北区1丁目")], listing.INPUT_FIELDS, "region_code"),
            ([valid, observation("2025-01-03", "38000000", region="27999")], listing.INPUT_FIELDS, "region_code"),
            ([valid, observation("2025-01-03", "3800万円")], listing.INPUT_FIELDS, "asking_price_yen"),
            ([valid, observation("2025-01-03", "38000000", area="NaN")], listing.INPUT_FIELDS, "area_sqm"),
            ([], listing.INPUT_FIELDS, "観測行"),
        ):
            with self.subTest(message=message):
                self.write_csv(rows, fields)
                status, output, errors = self.import_csv()
                self.assertEqual((status, output), (2, ""))
                self.assertIn(message, errors)
                self.assertNotIn(url, errors)
                self.assertFalse(self.db.exists())

    def test_rejects_repository_paths_and_symbolic_links(self):
        self.write_csv([observation("2025-01-03", "38000000")])
        in_repo = listing.REPO / "listing-observations-test-database.sqlite3"
        link = self.root / "database-link"
        link.symlink_to(in_repo)
        folder_link = self.root / "directory-link"
        folder_link.symlink_to(listing.REPO, target_is_directory=True)
        for db in (in_repo, link, folder_link / in_repo.name):
            with self.subTest(db=db):
                status, _, errors = self.import_csv(db)
                self.assertEqual(status, 2)
                self.assertIn("Git作業ツリーの外", errors)
        self.assertFalse(in_repo.exists())
        self.assertEqual(self.import_csv()[0], 0)
        status, _, errors = self.run_command("report", "--output", str(link))
        self.assertEqual(status, 2)
        self.assertIn("Git作業ツリーの外", errors)

    def test_rejects_existing_output_and_nonprivate_database(self):
        self.write_csv([observation("2025-01-03", "38000000")])
        self.assertEqual(self.import_csv()[0], 0)
        self.report.write_text("keep", encoding="utf-8")
        self.assertEqual(self.run_command("report", "--output", str(self.report))[0], 2)
        self.assertEqual(self.report.read_text(encoding="utf-8"), "keep")
        self.db.chmod(0o644)
        self.assertIn("本人専用", self.import_csv()[2])


if __name__ == "__main__":
    unittest.main()
