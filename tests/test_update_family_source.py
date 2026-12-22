"""Exercise scheduled updates with a local one-municipality release and no network."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import family_schools
from family_school_pdfs import CLUB_STAR
from family_school_sources import CFA, CLUB_INDEX
from source_update_errors import LocalUpdateError, ManualReview, RetrySource
import update_family_source as updates


CLUB = "family-after-school"
CARE = "family-childcare"
MEDICAL = "family-medical-aid"
SCHOOLS = "family-schools"
ASSETS = CFA + "/assets/contents/node/basic_page/field_ref_resources/abc/def/"
BULLETIN = f'<a href="{ASSETS}may.pdf">令和8年度放課後児童クラブの実施状況について（速報値）</a>'.encode()
REPORT = f'<a href="{ASSETS}annual.pdf">令和8年（2026年）放課後児童健全育成事業（放課後児童クラブ）の実施状況</a>'.encode()
TABLE = f"""令和8年度放課後児童クラブの実施状況（速報値）
対象：放課後児童クラブを実施している自治体 1 市区町村
調査時点：令和8年5月1日
\f13 東京都 10 0 0 0 0
「ー」表記の市町村は、放課後児童健全育成事業を実施していない市町村である。
「*」表記の市町村は、{CLUB_STAR}
\f各市町村の状況
居場所確保
都道府県名 市町村名 登録児童数 待機児童数
要支援児童数
東京都 足立区 10 0 0
総計 10 0 0
""".encode()


class FamilySourceUpdateTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.stage = self.root / "stage"
        self.enterContext(patch.object(updates, "geography", return_value=({}, {("東京都", "足立区"): "13121"}, {})))
        self.enterContext(patch.object(family_schools, "pdf_text", bytes.decode))
        listing = updates.discover(CLUB, {CLUB_INDEX: BULLETIN}.__getitem__)
        # Exercise migration from the existing listing-only manifest without rewriting it first.
        files = updates.artifacts(CLUB, listing, {ASSETS + "may.pdf": TABLE}.__getitem__, self.root, legacy=True)
        for path, data in files.items():
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        self.manifest = self.root / updates.raw_directory(CLUB) / "manifest.json"
        self.series = self.root / updates.normalized_file(CLUB)
        self.record = updates.read_manifest(CLUB, self.root)
        self.original = self.manifest.parent / self.record["originals"][0]["path"]

    def test_offline_replay_rejects_path_size_hash_and_output_changes(self):
        self.assertEqual(updates.verify_source(CLUB, self.root), json.loads(self.series.read_bytes()))
        for field, value in (("path", "other.pdf"), ("bytes", len(TABLE) + 1)):
            record = deepcopy(self.record)
            record["originals"][0][field] = value
            self.manifest.write_bytes(updates.json_bytes(record))
            with self.subTest(field=field), self.assertRaises(LocalUpdateError):
                updates.verify_source(CLUB, self.root)
        self.manifest.write_bytes(updates.json_bytes(self.record))
        self.original.write_bytes(TABLE.replace(b"10", b"11"))
        with self.assertRaises(LocalUpdateError):
            updates.verify_source(CLUB, self.root)
        self.original.write_bytes(TABLE)
        self.series.write_bytes(b"{}\n")
        with self.assertRaises(LocalUpdateError):
            updates.verify_source(CLUB, self.root)

    def test_invalid_adopted_revision_or_duplicate_origin_stops_before_discovery(self):
        for record in ({**self.record, "revision": "0" * 64},
                       {**self.record, "originals": self.record["originals"] * 2}):
            self.manifest.write_bytes(updates.json_bytes(record))
            with self.assertRaises(LocalUpdateError):
                updates.check(CLUB, self.fail, self.root)

    def test_same_url_same_size_correction_is_bound_to_the_patch_and_replays_offline(self):
        def feed(value):
            return {CLUB_INDEX: BULLETIN, ASSETS + "may.pdf": TABLE.replace(b"10", value)}.__getitem__

        plan = updates.check(CLUB, feed(b"11"), self.root)
        self.assertTrue(plan["changed"])
        self.assertNotEqual(plan["revision"], self.record["revision"])
        self.assertNotEqual(plan["revision"], updates.check(CLUB, feed(b"12"), self.root)["revision"])
        for value in (b"10", b"12", b"broken"):
            with self.subTest(value=value), self.assertRaises(RetrySource):
                updates.prepare(self.root, self.stage, plan, source=CLUB, fetch=feed(value))
            self.assertFalse(self.stage.exists())
        changed = updates.prepare(self.root, self.stage, plan, source=CLUB, fetch=feed(b"11"))
        self.assertEqual(len(changed), 3)
        for path in changed:
            (self.root / path).write_bytes((self.stage / path).read_bytes())
        self.assertEqual(self.original.read_bytes(), TABLE)
        updated = updates.verify_source(CLUB, self.root)
        self.assertEqual(updated["revision"], plan["revision"])
        self.assertEqual(updated["areas"]["13121"]["afterSchool"]["annual"][0]["registered"], 11)
        self.assertFalse(updates.check(CLUB, feed(b"11"), self.root)["changed"])
        manifest = updates.read_manifest(CLUB, self.root)
        manifest["originals"] = self.record["originals"]
        self.manifest.write_bytes(updates.json_bytes(manifest))
        with self.assertRaises(LocalUpdateError):
            updates.check(CLUB, self.fail, self.root)

    def test_medical_pdf_rechecked_but_school_files_use_estat_release_numbers(self):
        for source in (MEDICAL, SCHOOLS):
            prior = updates.read_manifest(source, updates.ROOT)
            stored = updates.retained_reader(updates.ROOT, source, prior)
            calls = []

            def corrected(url):
                calls.append(url)
                return stored(url) + b"correction"

            with patch.object(updates, "discover", return_value=prior["discovery"]):
                plan = updates.check(source, corrected)
            self.assertEqual(plan["changed"], source == MEDICAL)
            self.assertEqual(calls, prior["discovery"]["links"] if source == MEDICAL else [])

    def test_monthly_childcare_visits_all_47_plans_for_each_edition(self):
        prior = updates.read_manifest(CARE, updates.ROOT)
        listing = prior["discovery"]
        self.assertEqual(updates.SOURCES[CARE].interval_hours, 30 * 24)
        stored = updates.retained_reader(updates.ROOT, CARE, prior)
        self.enterContext(patch.object(updates, "discover", return_value=listing))
        books = [entry["workbooks"] for entry in listing["plans"].values()]
        self.assertTrue(all(len(book) == 47 for book in books))
        self.assertGreaterEqual(len(books), 2)
        calls = []
        def fetch(url):
            calls.append(url)
            return stored(url)
        plan = updates.check(CARE, fetch)
        self.assertFalse(plan["changed"])
        self.assertCountEqual(calls, listing["links"])
        for book in books:
            self.assertTrue(set(book.values()).issubset(calls))
        last = books[-1][sorted(books[-1])[-1]]
        changed = updates.check(CARE, lambda url: stored(url) + (b"!" if url == last else b""))
        self.assertTrue(changed["changed"])
        self.assertNotEqual(plan["revision"], changed["revision"])

    def use_weekly_plans(self):
        weekly = replace(updates.SOURCES[CARE], interval_hours=157)
        self.enterContext(patch.object(updates, "SOURCES", {**updates.SOURCES, CARE: weekly}))

    def test_childcare_samples_both_plan_editions_together_and_checks_actuals_each_time(self):
        self.use_weekly_plans()
        prior = updates.read_manifest(CARE, updates.ROOT)
        listing = prior["discovery"]
        stored = updates.retained_reader(updates.ROOT, CARE, prior)
        actuals = {entry["url"] for entry in listing["actual"].values()}
        books = [entry["workbooks"] for entry in listing["plans"].values()]
        seen = set()
        self.enterContext(patch.object(updates, "discover", return_value=listing))
        for interval in range(4):
            calls = []

            def fetch(url):
                calls.append(url)
                return stored(url)

            with patch.object(updates, "time", return_value=interval * 157 * 3600):
                plan = updates.check(CARE, fetch)
                self.assertFalse(plan["changed"])
                self.assertEqual(plan["revision"], prior["revision"])
                self.assertTrue(actuals.issubset(calls))
                selected = [{pref for pref, url in book.items() if url in calls} for book in books]
                self.assertTrue(all(group == selected[0] for group in selected))
                self.assertIn(len(selected[0]), (11, 12))
                self.assertEqual(len(calls), len(actuals) + len(selected[0]) * len(books))
                self.assertFalse(seen & selected[0])
                seen.update(selected[0])
                for target in (min(actuals), books[0][min(selected[0])]):
                    change = updates.check(CARE, lambda u: stored(u) + (b"!" if u == target else b""))
                    self.assertTrue(change["changed"])
        self.assertEqual(seen, set(books[0]))

    def test_corrections_at_the_same_urls_in_different_groups_form_one_complete_revision(self):
        self.use_weekly_plans()
        prior = updates.read_manifest(CARE, updates.ROOT)
        listing = prior["discovery"]
        stored = updates.retained_reader(updates.ROOT, CARE, prior)
        books = listing["plans"][str(max(listing["planYears"]))]["workbooks"]
        first, second = [books[pref] for pref in sorted(books)[:2]]
        changes = {first: b"first", second: b"second"}
        calls = []
        self.enterContext(patch.object(updates, "discover", return_value=listing))

        def fetch(url):
            calls.append(url)
            return stored(url) + changes.get(url, b"")

        def collect(*, fetch, discovery, **_):
            for url in discovery["links"]:
                self.assertEqual(fetch(url), stored(url) + changes.get(url, b""))
            return {"sources": [], "areas": {"13121": {"childcare": {}}}}

        revisions = set()
        for group in (0, 1):
            calls.clear()
            with patch.object(updates, "time", return_value=group * 157 * 3600):
                plan = updates.check(CARE, fetch)
            self.assertTrue(plan["changed"])
            self.assertCountEqual(calls, listing["links"])
            revisions.add(plan["revision"])
        self.assertEqual(len(revisions), 1)
        # A change outside the group that triggered the check also invalidates the proposal.
        with patch.dict(changes, {first: b"revised again"}), self.assertRaises(RetrySource):
            updates.prepare(updates.ROOT, self.stage, plan, source=CARE, fetch=fetch)
        self.assertFalse(self.stage.exists())
        calls.clear()
        with patch.object(updates, "collect_childcare", collect):
            updates.prepare(updates.ROOT, self.stage, plan, source=CARE, fetch=fetch)
        self.assertCountEqual(calls, listing["links"])
        self.assertEqual(updates.read_manifest(CARE, self.stage)["revision"], plan["revision"])

    def test_new_workbook_outside_group_and_group_rollover_during_preparation(self):
        prior = updates.read_manifest(CARE, updates.ROOT)
        listing = deepcopy(prior["discovery"])
        stored = updates.retained_reader(updates.ROOT, CARE, prior)
        books = listing["plans"]["2026"]["workbooks"]
        pref = sorted(books)[1]
        old = books[pref]
        new = old.removesuffix(".xlsx") + "_revised.xlsx"
        listing["links"][listing["links"].index(old)] = books[pref] = new
        self.enterContext(patch.object(updates, "discover", return_value=listing))
        calls = []

        def fetch(url):
            calls.append(url)
            return stored(old) + b"correction" if url == new else stored(url)

        def collect(*, fetch, discovery, **_):
            for url in discovery["links"]:
                self.assertEqual(fetch(url), stored(old) + b"correction" if url == new else stored(url))
            return {"sources": [], "areas": {"13121": {"childcare": {}}}}

        with patch.object(updates, "time", return_value=0):
            plan = updates.check(CARE, fetch)
        self.assertIn(new, calls)
        self.assertNotIn(old, calls)
        self.assertCountEqual(calls, listing["links"])
        calls.clear()
        with patch.object(updates, "time", return_value=157 * 3600), patch.object(updates, "collect_childcare", collect):
            updates.prepare(updates.ROOT, self.stage, plan, source=CARE, fetch=fetch)
        self.assertCountEqual(calls, listing["links"])
        self.assertEqual(updates.read_manifest(CARE, self.stage)["revision"], plan["revision"])

    def test_check_and_prepare_reject_disappearing_survey_or_plan_years(self):
        for source, field in (("family-schools", "years"), ("family-childcare", "planYears")):
            prior = updates.read_manifest(source, updates.ROOT)
            truncated = deepcopy(prior["discovery"])
            truncated[field].pop()
            with self.subTest(source=source), patch.object(updates, "discover", return_value=truncated):
                with self.assertRaises(ManualReview):
                    updates.check(source, self.fail)
                with self.assertRaises(ManualReview):
                    updates.prepare(updates.ROOT, self.stage, {}, source=source, fetch=self.fail)
        self.assertFalse(self.stage.exists())

    def test_same_school_table_id_cannot_roll_back_an_edition_or_date(self):
        prior = updates.read_manifest("family-schools", updates.ROOT)
        current = prior["discovery"]
        for key, newer in (("releaseCount", 100), ("publishedOrUpdated", "2099-12-31")):
            adopted = deepcopy(prior)
            adopted["discovery"]["releases"][0][key] = newer
            with self.subTest(key=key), patch.object(updates, "discover", return_value=current):
                with self.assertRaises(ManualReview):
                    updates.next_listing("family-schools", adopted, self.fail)

    def test_two_annual_urls_cannot_supply_identical_originals(self):
        next_year = BULLETIN.replace("令和8".encode(), "令和9".encode()).replace(b"may.pdf", b"next.pdf")
        fetch = {CLUB_INDEX: BULLETIN + next_year, ASSETS + "may.pdf": TABLE, ASSETS + "next.pdf": TABLE}.__getitem__
        plan = updates.check(CLUB, fetch, self.root)
        with self.assertRaisesRegex(ManualReview, "identical contents"):
            updates.prepare(self.root, self.stage, plan, source=CLUB, fetch=fetch)
        self.assertFalse(self.stage.exists())

    def test_listing_change_during_download_retries_before_staging(self):
        revised = BULLETIN.replace(b"may.pdf", b"corrected.pdf")
        plan = updates.check(CLUB, {CLUB_INDEX: revised, ASSETS + "corrected.pdf": TABLE}.__getitem__, self.root)
        calls = []

        def fetch(url):
            calls.append(url)
            if url == CLUB_INDEX:
                return revised if len(calls) == 1 else REPORT
            return TABLE

        with self.assertRaises(RetrySource):
            updates.prepare(self.root, self.stage, plan, source=CLUB, fetch=fetch)
        self.assertEqual(calls, [CLUB_INDEX, ASSETS + "corrected.pdf", CLUB_INDEX])
        self.assertFalse(self.stage.exists())

    def test_stale_plan_and_disappearance_without_same_year_report_do_not_write(self):
        feed = {CLUB_INDEX: BULLETIN, ASSETS + "may.pdf": TABLE}.__getitem__
        self.assertFalse(updates.check(CLUB, feed, self.root)["changed"])
        wrong_year = REPORT.replace("令和8".encode(), "令和7".encode()).replace(b"2026", b"2025")
        with self.assertRaises(ManualReview):
            updates.check(CLUB, {CLUB_INDEX: wrong_year}.__getitem__, self.root)
        plan = updates.check(CLUB, {CLUB_INDEX: REPORT, ASSETS + "annual.pdf": b"annual report"}.__getitem__, self.root)
        for page in (BULLETIN, REPORT.replace(b"annual.pdf", b"corrected.pdf")):
            with self.assertRaises(RetrySource):
                updates.prepare(self.root, self.stage, plan, source=CLUB, fetch={CLUB_INDEX: page}.__getitem__)
        self.assertFalse(self.stage.exists())

    def test_replaced_bulletin_is_retained_and_the_new_report_is_checked_separately(self):
        # Only the new report, not the replaced bulletin, is still online.
        documents = {CLUB_INDEX: REPORT, ASSETS + "annual.pdf": b"annual report"}
        fetch = documents.__getitem__
        parsed = ({"13121": {"waiting": 9, "note": None}}, 32, 35)
        self.enterContext(patch.object(family_schools, "parse_club_report", return_value=parsed))
        plan = updates.check(CLUB, fetch, self.root)
        self.assertTrue(plan["changed"])
        self.original.write_bytes(TABLE.replace(b"10", b"11"))
        with self.assertRaises(LocalUpdateError):
            updates.prepare(self.root, self.stage, plan, source=CLUB, fetch=fetch)
        self.assertFalse(self.stage.exists())
        self.original.write_bytes(TABLE)
        changed = updates.prepare(self.root, self.stage, plan, source=CLUB, fetch=fetch)
        self.assertEqual(len(changed), 3)
        before = json.loads(self.series.read_bytes())
        for path in changed:
            (self.root / path).write_bytes((self.stage / path).read_bytes())
        after = updates.verify_source(CLUB, self.root)
        self.assertEqual(before["areas"]["13121"]["afterSchool"]["annual"],
                         after["areas"]["13121"]["afterSchool"]["annual"])
        self.assertEqual(after["areas"]["13121"]["afterSchool"]["reportedWaits"][0]["waiting"], 9)
        self.assertEqual(after["sources"][0]["annualReportUrl"], ASSETS + "annual.pdf")
        self.assertFalse(updates.check(CLUB, fetch, self.root)["changed"])
        documents[ASSETS + "annual.pdf"] = b"annual update"
        self.assertTrue(updates.check(CLUB, fetch, self.root)["changed"])
        documents[CLUB_INDEX] = BULLETIN
        with self.assertRaisesRegex(ManualReview, "reportYears"):
            updates.check(CLUB, fetch, self.root)


if __name__ == "__main__":
    unittest.main()
