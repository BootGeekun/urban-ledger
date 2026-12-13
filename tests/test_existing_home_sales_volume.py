"""Exercise real MLIT releases and the guardrails for monthly volume updates."""

from contextlib import redirect_stdout
from copy import deepcopy
from io import BytesIO, StringIO
import json
from pathlib import Path
from subprocess import run
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_existing_home_sales_volume as publish
import update_existing_home_sales_volume as update


JULY = "volume-2026-07-a102ca582d63.xlsx"
AUGUST = "volume-2026-08-33b85a7a0abe.xlsx"


def listing(entry, *, repeated=False):
    month = int(entry["through"][-2:])
    month_published, day_published = map(int, entry["releasedOn"][5:].split("-"))
    row = f"""<tr><td>令和８年{month_published}月{day_published}日</td><td>令和８年{month}月分</td>
      <td><a href="{entry['releaseSource']}">PDF</a></td></tr>"""
    return f"""<h3>最新データ</h3><table>
      <tr><td>公表資料名</td><td>公表資料</td></tr>
      <tr><td>既存住宅販売量指数</td><td><a href="{entry['archiveSource']}">Excel</a></td></tr></table>
      <h3>更新情報</h3><table><tr><td>公表日</td><td>対象期間</td><td>公表資料</td></tr>
      {row * (2 if repeated else 1)}</table><h3>関連情報</h3>""".encode()


def changed_workbook(archive, member, before, after):
    result = BytesIO()
    with ZipFile(BytesIO(archive)) as original, ZipFile(result, "w", compression=ZIP_DEFLATED) as changed:
        for path in original.namelist():
            body = original.read(path)
            if path == member:
                if before not in body:
                    raise AssertionError(f"The workbook test fixture no longer contains {before!r} at {member}")
                body = body.replace(before, after, 1)
            changed.writestr(path, body)
    return result.getvalue()


class ExistingHomeSalesVolumeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        manifest = publish.read_manifest(publish.RAW)
        editions = {entry["file"]: entry for entry in [*manifest["history"], manifest]}
        cls.july = {**manifest, **editions[JULY], "history": []}
        cls.august = {**manifest, **editions[AUGUST], "history": [editions[JULY]]}
        cls.july_archive = publish.read_archive(publish.RAW, cls.july)
        cls.august_archive = publish.read_archive(publish.RAW, cls.august)
        cls.july_release = publish.build_release(cls.july, cls.july_archive)
        cls.august_release = publish.build_release(cls.august, cls.august_archive)

    def observe(self, adopted, edition, archive, *, repeated=False):
        return update.check(adopted, fetch_listing=lambda _: listing(edition, repeated=repeated),
                            fetch_workbook=lambda _: archive)

    def test_original_workbooks_and_offline_rebuild(self):
        _, current = publish.verify_release(publish.RAW, publish.PUBLISHED)
        self.assertGreaterEqual(current["through"], "2026-08")
        august = self.august_release
        self.assertEqual((august["firstMonth"], august["through"], august["baseYear"]), ("2008-01", "2026-08", 2010))
        self.assertEqual(len(august["series"]), 16)
        self.assertTrue(all(len(region["rows"]) == 224 for region in august["series"]))
        self.assertEqual(len(august["housingTypes"]), 5)
        self.assertEqual(august["publicationStatus"], "試験運用（確報値）")
        self.assertIn("所有権移転登記のうち、個人が購入した既存住宅", august["population"])
        self.assertIn("別荘、セカンドハウス、投資用物件等を含む", august["population"])
        national = august["series"][0]
        self.assertEqual(national["name"], "全国")
        self.assertIsNone(national["rows"][0]["values"]["total"]["monthOverMonthPercent"])
        values = national["rows"][-1]["values"]
        self.assertEqual([round(row["seasonallyAdjustedIndex"], 1) for row in values.values()],
                         [123.2, 112.3, 121.1, 124.2, 101.1])
        self.assertEqual([row["sampleCount"] for row in values.values()], [26014, 22093, 13348, 12666, 8745])

    def test_official_no_change_and_monthly_correction(self):
        unchanged = self.observe(self.august, self.august, self.august_archive)
        self.assertFalse(unchanged["changed"])
        updated = self.observe(self.july, self.august, self.august_archive)
        self.assertTrue(updated["changed"])
        _, _, diff = update.build_candidate(self.july, self.july_release, updated["candidate"], self.august_archive)
        self.assertEqual(diff, {"addedRows": 16, "revisedRows": 3568})
        before = self.july_release["series"][0]["rows"][0]
        after = self.august_release["series"][0]["rows"][0]
        self.assertEqual(before["month"], "2008-01")
        self.assertNotEqual(before["values"]["total"]["seasonallyAdjustedIndex"],
                            after["values"]["total"]["seasonallyAdjustedIndex"])

    def test_same_month_same_url_revision_is_detected(self):
        revised = changed_workbook(self.august_archive, "xl/worksheets/sheet1.xml",
                                   b">91.638007913279296</v>", b">91.634</v>")
        plan = self.observe(self.august, self.august, revised)
        self.assertTrue(plan["changed"])
        self.assertEqual(plan["candidate"]["archiveSource"], self.august["archiveSource"])
        _, _, diff = update.build_candidate(self.august, self.august_release, plan["candidate"], revised)
        self.assertEqual(diff, {"addedRows": 0, "revisedRows": 1})

    def test_prepare_rejects_month_over_month_change_inconsistent_with_index(self):
        archive = changed_workbook(self.august_archive, "xl/worksheets/sheet1.xml",
                                   b'<c r="C232" s="54"><v>-6.75</v>', b'<c r="C232" s="54"><v>999</v>')
        plan = self.observe(self.august, self.august, archive)
        with self.assertRaisesRegex(update.ManualReview, "month-over-month percent differs"):
            update.build_candidate(self.august, self.august_release, plan["candidate"], archive)

    def test_prepare_rejects_national_count_inconsistent_with_nine_blocks(self):
        archive = self.august_archive
        # Increase the detached count and both totals to preserve the national component sums.
        for coordinate, value in (("D232", 26014), ("G232", 22093), ("J232", 13348)):
            prefix = f'<c r="{coordinate}" s="55"><v>'
            archive = changed_workbook(archive, "xl/worksheets/sheet1.xml",
                                       f"{prefix}{value}</v>".encode(), f"{prefix}{value + 1}</v>".encode())
        plan = self.observe(self.august, self.august, archive)
        with self.assertRaisesRegex(update.ManualReview, "national sample count differs from the nine blocks"):
            update.build_candidate(self.august, self.august_release, plan["candidate"], archive)

    def test_prepare_holds_unsafe_source_changes(self):
        def candidate(edition, archive):
            plan = self.observe(self.august, edition, archive)
            return update.build_candidate(self.august, self.august_release, plan["candidate"], archive)

        for member, old, new in (
            ("xl/sharedStrings.xml", b"average of 2010=100", b"average of 2015=100"),
            ("xl/workbook.xml", "大阪府".encode(), "大阪市".encode()),
            ("xl/worksheets/sheet1.xml", b">200802</v>", b">200803</v>"),
            ("xl/worksheets/sheet1.xml", b">19328</v>", b"></v>"),
        ):
            with self.subTest(member=member, value=old), self.assertRaises(update.ManualReview):
                candidate(self.august, changed_workbook(self.august_archive, member, old, new))
        with self.assertRaisesRegex(update.ManualReview, "older edition"):
            candidate(self.july, self.july_archive)
        with self.assertRaisesRegex(update.ManualReview, "older retained archive"):
            candidate(self.august, self.july_archive)

    def test_ambiguous_listing_stops_check(self):
        with self.assertRaisesRegex(update.ManualReview, "Duplicate"):
            self.observe(self.august, self.august, self.august_archive, repeated=True)

    def test_transient_transport_is_retryable(self):
        def unavailable(url):
            raise HTTPError(url, 503, "Unavailable", {}, None)
        with self.assertRaises(update.RetrySource):
            update.check(self.august, fetch_listing=unavailable)

    def test_short_workbook_or_listing_is_retryable_not_a_permanent_hold(self):
        for payload, resource in ((self.august_archive, update.fetch_archive), (listing(self.august), update.fetch)):
            with self.subTest(resource=resource), patch("market_download.build_opener") as opener:
                response = opener.return_value.open.return_value.__enter__.return_value
                response.status = 200
                response.headers = {"Content-Length": str(len(payload))}
                response.read.return_value = payload[:-16]
                with self.assertRaises(update.RetrySource):
                    resource(self.august["archiveSource"] if resource == update.fetch_archive else publish.SOURCE)

    def test_check_needs_only_the_manifest(self):
        with TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / update.RAW).mkdir(parents=True)
            (repo / update.MANIFEST).write_bytes(publish.json_bytes(self.july))
            candidate = {key: self.august[key] for key in publish.EDITION_KEYS}
            with (patch.object(update, "REPO", repo), patch.object(sys, "argv", ["adapter", "--check"]),
                  patch.object(update, "observe", return_value=(candidate, self.august_archive)),
                  redirect_stdout(StringIO()) as stdout):
                update.main()
            self.assertEqual(json.loads(stdout.getvalue()), {
                "changed": True, "revision": update.revision(candidate), "candidate": candidate,
            })

    def test_prepare_patch_updates_data_and_keeps_previous_workbook(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            (repo / update.RAW).mkdir(parents=True)
            (repo / update.PUBLISHED).mkdir(parents=True)
            (repo / update.MANIFEST).write_bytes(publish.json_bytes(self.july))
            publish.write_release(repo / update.PUBLISHED, self.july_release)
            (repo / update.RAW / JULY).write_bytes(self.july_archive)

            def git(*args):
                return run(["git", *args], cwd=repo, capture_output=True, check=True)

            git("init", "--quiet")
            git("add", "data")
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "commit", "--quiet", "-m", "Retain the previous official edition")
            plan = self.observe(self.july, self.august, self.august_archive)
            patch_file = root / "august.patch"
            with self.assertRaises(update.RetrySource):
                update.make_patch(repo, plan, patch_file, prepare_source=update.prepare,
                                  fetch_listing=lambda _: listing(self.august), fetch_workbook=lambda _: self.july_archive)
            self.assertFalse(patch_file.exists())
            with redirect_stdout(StringIO()):
                update.make_patch(repo, plan, patch_file, prepare_source=update.prepare,
                                  fetch_listing=lambda _: listing(self.august), fetch_workbook=lambda _: self.august_archive)
            self.assertEqual(git("status", "--porcelain").stdout, b"")
            git("apply", "--check", str(patch_file))
            git("apply", str(patch_file))
            manifest, release = publish.verify_release(repo / update.RAW, repo / update.PUBLISHED)
            self.assertEqual(release, self.august_release)
            self.assertEqual(manifest["history"], self.august["history"])
            self.assertEqual((repo / update.RAW / JULY).read_bytes(), self.july_archive)

            broken = deepcopy(manifest)
            broken["history"][0]["archiveBytes"] -= 1
            (repo / update.MANIFEST).write_bytes(publish.json_bytes(broken))
            with self.assertRaisesRegex(ValueError, "size differs"):
                publish.verify_release(repo / update.RAW, repo / update.PUBLISHED)


if __name__ == "__main__":
    unittest.main()
