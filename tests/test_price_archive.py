"""Check MLIT price workbook proposals independently of the monthly adoption gate."""
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from land_sources import ROOT
from publish_retail_rent import json_bytes
from source_update_errors import ManualReview
import table_archive as archive
from table_proposal import authorizations, proposed
from table_sources import PRICE, adopted, ledger


def edition(month, content, date):
    digest = sha256(content).hexdigest()
    return dict(dataset=PRICE, schemaVersion=1, through=month, releasedOn=date,
                file=f"residential-{month}-{digest[:12]}.xlsx",
                releaseSource=f"https://www.mlit.go.jp/totikensangyo/content/0020000{month[-2:]}.pdf",
                archiveSource="https://www.mlit.go.jp/totikensangyo/content/001473668.xlsx",
                archiveSha256=digest, archiveBytes=len(content))


def plan_for(entry):
    fields = ("through", "releasedOn", "releaseSource", "archiveSource", "archiveSha256")
    candidate = {key: entry[key] for key in fields}
    return dict(changed=True, candidate=candidate, revision=sha256(json_bytes(candidate)).hexdigest())


def items(entry):
    return adopted(PRICE, lambda _: entry)


def receipt(row, number):
    return row | dict(assetId=number, bytes=row["sourceBytes"], sha256=row["sourceSha256"])


class PriceArchiveTests(unittest.TestCase):
    def setUp(self):
        clock = self.enterContext(patch("release_calendar.datetime"))
        clock.now.return_value = datetime(2026, 12, 28)
        self.august = edition("2026-08", b"original", "2026-12-11")
        self.before = items(self.august)
        first, = self.before.values()
        self.doc = {"records": [receipt(first | {"revision": 1}, 101)]}

    def checked_row(self, manifest, content):
        row, = proposed(PRICE, self.doc, self.before, items(manifest))
        row.update(sha256=sha256(content).hexdigest(), bytes=len(content), assetId=None)
        archive.validate(PRICE, row)
        return row

    def test_price_ledger_keeps_the_first_two_snapshots_but_adopts_only_one(self):
        doc = archive.read(ROOT, ledger(PRICE))
        april, august = doc["records"][:2]
        self.assertEqual([(r["period"], r["part"], r["revision"]) for r in (april, august)],
                         [("2026-04", "", 1), ("2026-08", "", 1)])
        self.assertEqual(april["url"], august["url"])
        self.assertNotEqual(april["sourceSha256"], august["sourceSha256"])
        active = adopted(PRICE, archive.local_reader(ROOT))
        self.assertEqual(len(active), 1)
        archive.reconcile(PRICE, doc, active)

    def test_next_month_can_replace_the_current_pointer_at_the_same_official_url(self):
        next_month = edition("2026-09", b"next", "2026-12-28")
        row = self.checked_row(next_month, b"next")
        self.assertEqual((archive.slot(row), row["revision"]), (("2026-09", ""), 1))
        self.assertEqual(row["name"], "001473668.xlsx")
        self.assertEqual(authorizations(PRICE, plan_for(next_month), next_month, [row], before=self.august), [])
        with self.assertRaises(ValueError):
            authorizations(PRICE, plan_for(self.august), next_month, [row], before=self.august)

    def test_even_a_matching_manifest_cannot_archive_tomorrows_edition(self):
        future = edition("2026-09", b"next", "2026-12-29")
        row = self.checked_row(future, b"next")
        with self.assertRaisesRegex(ValueError, "future residential"):
            authorizations(PRICE, plan_for(future), future, [row], before=self.august)

    def test_publication_checks_the_complete_price_manifest_before_upload(self):
        next_month = edition("2026-09", b"next", "2026-12-28")
        plan = plan_for(next_month)
        for change in ({"catalog_release_or_updated_date": "1999-01-01"}, {"retrievedAt": "2999-01-01"},
                       {"file": "residential-2011-03-aaaaaaaaaaaa.xlsx"}, {"schemaVersion": True},
                       {"releasedOn": "2026-12-29"}, {"releaseSource": self.august["releaseSource"]}):
            with self.subTest(change=change):
                manifest = next_month | change
                row = self.checked_row(manifest, b"next")
                with self.assertRaisesRegex(ValueError, "price manifest"):
                    authorizations(PRICE, plan, manifest, [row], before=self.august)
        row = self.checked_row(next_month, b"next")
        for changed in (row | {"bytes": 99}, row | {"notice": None}, row | {"retrieved": "2999-01-01"}):
            with self.assertRaises(ValueError):
                authorizations(PRICE, plan, next_month, [changed], before=self.august)
        extra = plan | {"candidate": next_month, "revision": sha256(json_bytes(next_month)).hexdigest()}
        for changed in (plan | {"revision": "0" * 64}, extra):
            with self.assertRaisesRegex(ValueError, "price candidate"):
                authorizations(PRICE, changed, next_month, [row], before=self.august)
        with self.assertRaises(ValueError):
            authorizations(PRICE, plan, next_month, [], before=self.august)

    def test_missing_multiple_or_earlier_price_editions_cannot_replace_the_current_one(self):
        prior = items(edition("2026-07", b"prior", "2026-12-11"))
        correction = items(edition("2026-08", b"correction", "2026-12-12"))
        for after in ({}, prior, prior | self.before, self.before | correction):
            with self.subTest(paths=list(after)), self.assertRaises(ValueError):
                proposed(PRICE, self.doc, self.before, after)

    def test_other_market_series_must_keep_the_previous_month_adopted(self):
        source = "condo-transactions"

        def monthly(entry):
            name = entry["file"].replace("residential-", "transactions-")
            return adopted(source, lambda _: entry | {"file": name, "history": []})

        before = monthly(self.august)
        first, = before.values()
        doc = {"records": [receipt(first | {"revision": 1}, 101)]}
        following = monthly(edition("2026-09", b"next", "2026-12-28"))
        with self.assertRaisesRegex(ValueError, "withdrawn"):
            proposed(source, doc, before, following)

    def test_moved_url_or_corrected_notice_preserves_the_original_size_without_an_upload(self):
        for change in ({"archiveSource": "https://www.mlit.go.jp/common/001473669.xlsx"},
                       {"releasedOn": "2026-12-12"}):
            updated = self.august | change
            plan = plan_for(updated)
            with self.subTest(change=change):
                self.assertEqual(proposed(PRICE, self.doc, self.before, items(updated)), [])
                self.assertEqual(authorizations(PRICE, plan, updated, [], before=self.august), [])
                with self.assertRaisesRegex(ValueError, "price manifest"):
                    authorizations(PRICE, plan, updated | {"archiveBytes": 99}, [], before=self.august)

    def test_same_month_corrections_increment_revision_and_a_returning_original_is_held(self):
        manifest = edition("2026-08", b"corrected", "2026-12-12")
        corrected = items(manifest)
        row = self.checked_row(manifest, b"corrected")
        self.assertEqual(authorizations(PRICE, plan_for(manifest), manifest, [row], before=self.august), [])
        self.assertEqual((archive.slot(row), row["revision"]), (("2026-08", ""), 2))
        self.doc["records"].append(receipt(row, 102))
        third = items(edition("2026-08", b"corrected again", "2026-12-13"))
        new, = proposed(PRICE, self.doc, corrected, third)
        self.assertEqual(new["revision"], 3)
        moved = self.august | {"archiveSource": "https://www.mlit.go.jp/common/001473669.xlsx"}
        for original in (self.before, items(moved)):
            with self.assertRaisesRegex(ManualReview, "previous original reappeared"):
                proposed(PRICE, self.doc, corrected, original)


if __name__ == "__main__":
    unittest.main()
