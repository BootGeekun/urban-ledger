"""Verify the retained MLIT transaction release and monthly replacements."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import Path
import re
from shutil import copyfile
from subprocess import run
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_condo_transactions as publish
import update_condo_transactions as update


AUGUST = "transactions-2026-08-cadd4f34924b.xlsx"


def listing(edition, *, month_label=None, repeated=False):
    year, month, day = map(int, edition["releasedOn"].split("-"))
    through = int(edition["through"][-2:])
    period = month_label or f"令和８年{through}月・第２四半期分"
    row = f"""<tr><td>令和{year - 2018}年{month}月{day}日</td><td>{period}</td>
      <td><a href="{edition['releaseSource']}">PDF</a></td></tr>"""
    return f"""<h3>最新データ</h3><table>
      <tr><td>公表資料名</td><td>公表資料</td></tr>
      <tr><td>不動産価格指数（住宅）</td><td><a href="/totikensangyo/content/001473668.xlsx">Excel</a></td></tr>
      <tr><td>不動産取引件数・面積</td><td><a href="{edition['archiveSource']}">Excel</a></td></tr></table>
      <h3>更新情報</h3><table><tr><td>公表日</td><td>対象期間</td><td>公表資料</td></tr>
      {row * (2 if repeated else 1)}</table><h3>関連情報</h3>""".encode()


def rewrite_workbook(archive, replace):
    result = BytesIO()
    with ZipFile(BytesIO(archive)) as before, ZipFile(result, "w", compression=ZIP_DEFLATED) as after:
        for member in before.namelist():
            after.writestr(member, replace(member, before.read(member)))
    return result.getvalue()


def substitute(body, pattern, replacement):
    revised, found = re.subn(pattern, replacement, body, count=1)
    if found != 1:
        raise AssertionError(f"The official test workbook no longer has {pattern!r}")
    return revised


def revise_tokyo(member, body):
    if member == "xl/worksheets/sheet14.xml":
        return substitute(body, rb'(<c r="P11" s="45"><v>)4278</v>', rb"\g<1>4279</v>")
    return body


def add_september(member, body):
    if not re.fullmatch(r"xl/worksheets/sheet[0-9]+\.xml", member):
        return body
    serial = (date(2026, 9, 1) - publish.EXCEL_EPOCH).days
    values = {"A": str(serial).encode()}
    for column in ("P", "W"):
        values[column] = re.search(fr'<c r="{column}231"[^>]*><v>([^<]+)</v>'.encode(), body)[1]
    cells = b"".join(f'<c r="{column}232"><v>'.encode() + value + b"</v></c>" for column, value in values.items())
    return substitute(body, rb'<row r="232"[^>]*>.*?</row>', b'<row r="232">' + cells + b"</row>")


class CondoTransactionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        manifest = publish.read_manifest(publish.RAW)
        edition = next(entry for entry in [*manifest["history"], manifest] if entry["file"] == AUGUST)
        cls.august = {**manifest, **edition, "history": []}
        cls.archive = publish.read_archive(publish.RAW, cls.august)
        cls.release = publish.build_release(cls.august, cls.archive)

    def check(self, adopted, edition, archive, **kwargs):
        return update.check(adopted, fetch_listing=lambda _: listing(edition, **kwargs), fetch_workbook=lambda _: archive)

    def test_retained_release_and_published_hashes(self):
        _, current = publish.verify_release(publish.RAW, publish.PUBLISHED)
        self.assertGreaterEqual(current["through"], "2026-08")
        self.assertEqual((self.release["firstMonth"], self.release["through"], self.release["releasedOn"]),
                         ("2008-04", "2026-08", "2026-12-11"))
        self.assertEqual(len(self.release["series"]), 16)
        self.assertTrue(all(len(region["rows"]) == 221 for region in self.release["series"]))
        national = self.release["series"][0]
        self.assertEqual(national["rows"][0], {"month": "2008-04", "count": 13054, "areaSqm": 772050.64})
        self.assertEqual(national["rows"][1], {"month": "2008-05", "count": 11574, "areaSqm": 655682.68})
        self.assertEqual(national["rows"][-1], {"month": "2026-08", "count": 17536, "areaSqm": 900993.8})
        self.assertEqual(self.release["series"][12]["prefectureCodes"], ["26", "27", "28"])
        self.assertEqual(self.release["revisionWindowMonths"], 3)
        catalog = json.loads((publish.PUBLISHED / "catalog.json").read_bytes())
        self.assertEqual(len(catalog["areas"]), 16)
        for region in current["series"]:
            spec = catalog["areas"][region["code"]]
            body = (publish.PUBLISHED / spec["path"]).read_bytes()
            self.assertEqual(spec["sha256"], sha256(body).hexdigest())
            self.assertEqual(json.loads(body)["rows"], region["rows"])

    def test_check_only_reads_the_manifest(self):
        with TemporaryDirectory() as directory:
            repo = Path(directory)
            (repo / update.RAW).mkdir(parents=True)
            (repo / update.MANIFEST).write_bytes(publish.json_bytes(self.august))
            candidate = {key: self.august[key] for key in publish.EDITION_KEYS}
            with (patch.object(update, "REPO", repo), patch.object(sys, "argv", ["adapter", "--check"]),
                  patch.object(update, "observe", return_value=(candidate, self.archive)),
                  redirect_stdout(StringIO()) as stdout):
                update.main()
            self.assertEqual(json.loads(stdout.getvalue()), {
                "changed": False, "revision": update.revision(candidate), "candidate": candidate,
            })

    def test_pipeline_offline_checks_data_without_writing_a_patch(self):
        with TemporaryDirectory() as directory:
            patch_path = Path(directory) / "unused.patch"
            result = run([sys.executable, "-B", "scripts/source_pipeline.py", "offline", "--source",
                          "condo-transactions", "--patch", str(patch_path)],
                         cwd=update.REPO, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(patch_path.exists())

    def test_offline_rejects_unsafe_patch_paths_before_checking_data(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            repo.mkdir()
            existing = root / "existing.patch"
            existing.write_bytes(b"retained patch")
            dangling = root / "dangling.patch"
            dangling.symlink_to(root / "missing.patch")
            with patch.object(update, "REPO", repo), patch.object(update, "verify_release") as verify:
                for path in (repo / "inside.patch", existing, dangling):
                    with (self.subTest(path=path),
                          patch.object(sys, "argv", ["adapter", "--offline", "--patch", str(path)]),
                          redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit) as caught):
                        update.main()
                    self.assertEqual(caught.exception.code, 1)
                    self.assertIn("Use a new patch path outside the checkout", stderr.getvalue())
                verify.assert_not_called()
            self.assertEqual(existing.read_bytes(), b"retained patch")

    def test_month_range_and_ambiguous_listing(self):
        plan = self.check(self.august, self.august, self.archive, month_label="令和８年5～8月・第２四半期分")
        self.assertFalse(plan["changed"])
        with self.assertRaisesRegex(update.ManualReview, "Ambiguous"):
            self.check(self.august, self.august, self.archive, repeated=True)
        bad_link = {**self.august, "archiveSource": "https://example.org/common/001465569.xlsx"}
        with self.assertRaisesRegex(update.ManualReview, "Excel link"):
            self.check(self.august, bad_link, self.archive)

    def test_same_url_revision_is_retained_and_updates_published_rows(self):
        revised = rewrite_workbook(self.archive, revise_tokyo)
        plan = self.check(self.august, self.august, revised)
        self.assertTrue(plan["changed"])
        self.assertEqual(plan["candidate"]["archiveSource"], self.august["archiveSource"])
        with TemporaryDirectory() as directory:
            repo, stage = Path(directory) / "repo", Path(directory) / "stage"
            raw = repo / update.RAW
            raw.mkdir(parents=True)
            (repo / update.MANIFEST).write_bytes(publish.json_bytes(self.august))
            original = raw / AUGUST
            original.write_bytes(self.archive)
            publish.write_release(repo / update.PUBLISHED, self.release)
            with redirect_stdout(StringIO()) as stdout:
                outputs = update.prepare(repo, stage, plan, fetch_listing=lambda _: listing(self.august),
                                         fetch_workbook=lambda _: revised)
            self.assertIn("訂正 1 地域月", stdout.getvalue())
            self.assertEqual(len(outputs), 20)
            self.assertEqual(original.read_bytes(), self.archive)
            copyfile(original, stage / update.RAW / AUGUST)
            result, published = publish.verify_release(stage / update.RAW, stage / update.PUBLISHED)
            self.assertEqual(result["history"], [{key: self.august[key] for key in publish.ARCHIVE_KEYS}])
            self.assertEqual(published["series"][13]["rows"][0]["count"], 4279)
            self.assertNotEqual(published["version"], self.release["version"])
            with self.assertRaisesRegex(update.ManualReview, "older retained archive"):
                update.build_candidate(result, published, self.check(result, self.august, self.archive)["candidate"],
                                       self.archive)
            with self.assertRaises(update.RetrySource):
                update.prepare(repo, stage, plan, fetch_listing=lambda _: listing(self.august),
                               fetch_workbook=lambda _: self.archive)

    def test_new_month_appends_every_region_and_revises_prior_rows(self):
        revised = rewrite_workbook(self.archive, lambda name, body: add_september(name, revise_tokyo(name, body)))
        september = {**self.august, "through": "2026-09", "releasedOn": "2026-12-25"}
        plan = self.check(self.august, september, revised, month_label="令和８年９月・第３四半期分")
        manifest, release, diff = update.build_candidate(self.august, self.release, plan["candidate"], revised)
        self.assertEqual(diff, {"addedRows": 16, "revisedRows": 1})
        self.assertEqual(release["through"], "2026-09")
        self.assertEqual(manifest["history"][0]["file"], AUGUST)
        self.assertTrue(all(len(region["rows"]) == 222 for region in release["series"]))

    def test_workbook_holds_missing_months_units_and_mismatched_totals(self):
        for member, pattern, replacement, failure in (
            ("xl/worksheets/sheet1.xml", rb'(<c r="A13" s="137"><v>)39600</v>', rb"\g<1>39630</v>",
             "expected transaction month"),
            ("xl/worksheets/sheet1.xml", rb'(<c r="P11" s="45"><v>)13054</v>', rb"\g<1>13055</v>",
             "national transaction count"),
            ("xl/worksheets/sheet1.xml", rb'(<c r="W11" s="45"><v>)772050\.64</v>', rb"\g<1>772050.65</v>",
             "national transaction area"),
            ("xl/sharedStrings.xml", "取引面積（㎡）".encode(), "取引面積（坪）".encode(),
             "unexpected condominium classification or unit"),
        ):
            with self.subTest(member=member, failure=failure):
                revised = rewrite_workbook(self.archive, lambda name, body: substitute(body, pattern, replacement)
                                           if name == member else body)
                plan = self.check(self.august, self.august, revised)
                with self.assertRaisesRegex(update.ManualReview, failure):
                    update.build_candidate(self.august, self.release, plan["candidate"], revised)

    def test_source_transport_failure_is_retryable(self):
        def unavailable(url):
            raise HTTPError(url, 503, "Unavailable", {}, None)

        with self.assertRaises(update.RetrySource):
            update.check(self.august, fetch_listing=unavailable)


if __name__ == "__main__":
    unittest.main()
