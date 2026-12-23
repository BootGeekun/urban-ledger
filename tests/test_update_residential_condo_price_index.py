"""Verify residential edition detection, source guards, and review patch creation."""

from contextlib import chdir
from datetime import datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from land_release_fixture import Fixture
from land_sources import ROOT
import table_archive as archive
from table_policy_fixture import append_receipts
import table_updates as updates
import update_residential_condo_price_index as update
from source_update_pr import UpdateError, git, patch_tree, sha
from test_publish_residential_condo_price_index import INITIAL_ARCHIVE
from test_source_update_pr import FakeGitHub


def release_row(month, pdf="002048358", date="令和8年11月30日"):
    return f"<tr><td>{date}</td><td>令和8年{month}月・第1四半期分</td><td><a href='/totikensangyo/content/{pdf}.pdf'>PDF</a></td></tr>"


def page(archive, *rows):
    return f"""<h3>最新データ</h3><table>
    <tr><td>不動産価格指数（住宅）</td><td><a href="{archive}">Excel</a></td></tr></table>
    <h3>更新情報</h3><table><tr><td>公表日</td><td>対象期間</td><td>公表資料</td></tr>
    {"".join(rows)}</table><h3>関連情報</h3>""".encode()


class ResidentialUpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.adopted = update.read_json(update.REPO / update.MANIFEST)
        cls.original = (update.REPO / update.RAW / INITIAL_ARCHIVE).read_bytes()
        cls.url = "https://www.mlit.go.jp/totikensangyo/content/001473668.xlsx"
        cls.adopted.update(
            file=INITIAL_ARCHIVE, archiveSource=cls.url, archiveSha256=sha256(cls.original).hexdigest(),
            archiveBytes=len(cls.original), through="2026-04", releasedOn="2026-11-30",
            releaseSource="https://www.mlit.go.jp/totikensangyo/content/002048358.pdf",
        )
        cls.page = page(cls.url, release_row(3, "002048361"), release_row(4))

    def detect(self, archive, page_body=None, observation=None, tag='"body-tag"'):
        return update.check(self.adopted, observation,
                            fetch_listing=Mock(return_value=self.page if page_body is None else page_body),
                            fetch_archive=Mock(return_value=(archive, tag)))

    def test_same_date_multi_month_latest_not_row_order_and_errata_not_release(self):
        erratum = """<tr><td>令和8年12月2日</td><td>（正誤表）季節調整値</td>
                    <td><a href="/totikensangyo/content/002048360.xlsx">Excel</a></td></tr>"""
        plan = self.detect(self.original, page(self.url, erratum, release_row(3, "002048361"), release_row(4)))
        self.assertFalse(plan["changed"])
        self.assertEqual(plan["candidate"]["releasedOn"], "2026-11-30")
        self.assertEqual(plan["candidate"]["releaseSource"], self.adopted["releaseSource"])
        newer = self.detect(self.original, page(self.url, release_row(4), release_row(5, "002048360", "令和8年12月9日")))
        self.assertTrue(newer["changed"])
        self.assertEqual(newer["candidate"]["through"], "2026-05")

    def test_future_listing_waits_until_publication_in_japan(self):
        from release_calendar import JST

        listing = Mock(return_value=page(self.url, release_row(9, "002000009", "令和8年12月28日")))
        download = Mock()
        with patch("release_calendar.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 27, 23, 59, tzinfo=JST)
            with self.assertRaisesRegex(update.RetrySource, "future publication"):
                update.check(self.adopted, fetch_listing=listing, fetch_archive=download)
            download.assert_not_called()
            clock.now.assert_called_once_with(JST)
            clock.now.return_value = datetime(2026, 12, 28, tzinfo=JST)
            self.assertEqual(update.get_listing(listing)["through"], "2026-09")

    def test_unrecognized_or_conflicting_release_rows_stop_check(self):
        for rows in ((release_row(4), release_row(4, "002048360")),
                     (release_row(4).replace("4月・第1四半期分", "新形式"),),
                     (release_row(4).replace("/totikensangyo/content/", "https://example.invalid/"),)):
            with self.subTest(rows=rows), self.assertRaises(update.ManualReview):
                self.detect(self.original, page(self.url, *rows))

    def test_cached_validator_is_bound_to_observed_bytes_and_url(self):
        with TemporaryDirectory() as directory:
            cache = Path(directory) / "observation.json"
            cold = self.detect(self.original, observation=cache)
            self.assertEqual(update.read_json(cache)["archiveSha256"], sha256(self.original).hexdigest())
            probe = Mock(return_value=(None, '"body-tag"'))
            warm = update.check(self.adopted, cache, fetch_listing=Mock(return_value=self.page), fetch_archive=probe)
            self.assertEqual(warm, cold)
            probe.assert_called_once_with(self.url, '"body-tag"')
            changed_url = self.url.replace("001473668", "001473669")
            probe.reset_mock(return_value=True)
            probe.return_value = (self.original, '"other-tag"')
            moved = update.check(self.adopted, cache, fetch_listing=Mock(return_value=page(changed_url, release_row(4))),
                                 fetch_archive=probe)
            probe.assert_called_once_with(changed_url, None)
            self.assertTrue(moved["changed"])

    def test_same_url_correction_keeps_candidate_identity_on_304(self):
        with TemporaryDirectory() as directory:
            cache = Path(directory) / "observation.json"
            corrected = self.detect(b"changed bytes", observation=cache, tag='"corrected"')
            warm = update.check(self.adopted, cache, fetch_listing=Mock(return_value=self.page),
                                fetch_archive=Mock(return_value=(None, '"corrected"')))
            self.assertTrue(warm["changed"])
            self.assertEqual(warm, corrected)
            self.assertNotEqual(warm["candidate"]["archiveSha256"], self.adopted["archiveSha256"])

    def test_http_304_requires_matched_validator_and_handles_unrelated_failure(self):
        with patch.object(update, "build_opener") as build:
            opener = build.return_value
            opener.open.side_effect = HTTPError(self.url, 304, "Not Modified", {"ETag": '"accepted"'}, BytesIO())
            self.assertEqual(update.get_archive(self.url, '"accepted"'), (None, '"accepted"'))
            self.assertEqual(opener.open.call_args.args[0].get_header("If-none-match"), '"accepted"')
            opener.open.side_effect = HTTPError(self.url, 304, "Not Modified", {"ETag": '"other"'}, BytesIO())
            with self.assertRaisesRegex(ValueError, "304"):
                update.get_archive(self.url, '"accepted"')
        with self.assertRaises(update.RetrySource):
            update.check(self.adopted, fetch_listing=Mock(return_value=self.page),
                         fetch_archive=Mock(side_effect=HTTPError(self.url, 503, "Unavailable", {}, None)))

    def test_actual_workbook_same_period_correction_produces_immutable_review_patch(self):
        changed = BytesIO()
        with ZipFile(BytesIO(self.original)) as original, ZipFile(changed, "w", ZIP_DEFLATED) as workbook:
            for name in original.namelist():
                data = original.read(name)
                if name == "xl/worksheets/sheet18.xml":
                    cell = b'<c r="K10" s="23"><v>102.01</v></c>'
                    self.assertIn(cell, data)
                    data = data.replace(cell, cell.replace(b"102.01", b"102.02"), 1)
                workbook.writestr(name, data)
        corrected = changed.getvalue()
        plan = self.detect(corrected)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "work"
            (repo / update.RAW).mkdir(parents=True)
            (repo / update.RAW / INITIAL_ARCHIVE).write_bytes(self.original)
            (repo / update.MANIFEST).write_bytes(update.json_bytes(self.adopted))
            (repo / update.PUBLISHED).parent.mkdir(parents=True)
            (repo / update.PUBLISHED).write_bytes(update.json_bytes(update.build_release(repo / update.RAW)))
            with chdir(repo):
                git("init", "-b", "main")
                # Retain one tracked legacy file here to exercise rejection of
                # an overwrite. All new workbooks go through the fake Release.
                source = update.DATASET
                target = archive.targets(ROOT)[source]
                self.enterContext(patch.dict(archive.TABLES, {source: archive.TABLES[source]}, clear=True))
                server = Fixture(root / "server", target)
                server.body = archive.credit(ROOT, target)
                receipt = append_receipts(source)
                first, = receipt["records"]
                asset = server.seed(archive.blob(first).name, archive.label(source, first), self.original)
                first["assetId"] = asset["id"]
                archive.ledger(source).write_bytes(update.json_bytes(receipt))
                for path in (Path("data/archive/groups.json"), archive.CREDITS / (target.tag + ".md")):
                    path.parent.mkdir(exist_ok=True, parents=True)
                    path.write_bytes((ROOT / path).read_bytes())
                git("add", "data", "docs")
                git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "Accepted index")
                patch_path = root / "candidate.patch"
                update.make_patch(repo, plan, patch_path, prepare_source=update.prepare,
                                  fetch_listing=Mock(return_value=self.page),
                                  fetch_archive=Mock(return_value=(corrected, None)))
                base = sha(git("rev-parse", "HEAD"))
                tree, paths = patch_tree(update.DATASET, base, patch_path)
                filename = f"residential-2026-04-{sha256(corrected).hexdigest()[:12]}.xlsx"
                self.assertCountEqual(paths, map(str, (update.MANIFEST, update.PUBLISHED, update.RAW / filename)))
                self.assertEqual(git("show", f"{tree}:{update.RAW / self.adopted['file']}"), self.original)
                self.assertEqual(git("show", f"{tree}:{update.RAW / filename}"), corrected)
                self.assertFalse(git("status", "--porcelain"))
                remote = str(root / "remote.git")
                git("clone", "--bare", ".", remote)
                host = FakeGitHub(remote, base)
                updates.verify(repo, source, base, patch_path, root / "verified-tables", plan, plan["revision"])

                def client(*, token, permit):
                    self.assertEqual(token, "fixture")
                    return server.client(*permit[1:]) if permit else server.client()

                env = {"GITHUB_REPOSITORY": target.repository, "BASE_BRANCH": "main", "GH_TOKEN": "fixture",
                       "GITHUB_REF": "refs/heads/main", "RUNNER_TEMP": str(root)}
                with patch.dict("os.environ", env), patch.object(updates, "ROOT", repo), patch.object(
                        updates, "GitHub", side_effect=client):
                    review = host.review(plan["revision"], source=update.DATASET)
                    review.publish(base, patch_path)
                    self.assertTrue(review.status()["pending"])
                    review.publish(base, root / "not-regenerated.patch")
                    self.assertEqual(host.pushes, 1)
                    self.assertEqual(server.writes, [sha256(corrected).hexdigest() + ".xlsx"])
                    tip = host.tip(review.ref)
                    self.assertFalse(git("ls-tree", tip, "--", str(update.RAW / filename)))
                    self.assertIn(b'"revision": 2', git("show", f"{tip}:{archive.ledger(source)}"))
                    message = git("--git-dir", remote, "show", "-s", "--format=%B", host.tip(review.ref))
                    self.assertIn(b"Monthly rows added: 0; revised: 1", message)
                retained = update.RAW / self.adopted["file"]
                retained.write_bytes(b"modified old archive")
                git("add", str(retained))
                patch_path.with_name("overwrite.patch").write_bytes(git("diff", "--cached", "--binary"))
                with self.assertRaisesRegex(UpdateError, "Unexpected residential index update path"):
                    patch_tree(update.DATASET, base, patch_path.with_name("overwrite.patch"))

    def test_preparation_refuses_an_invalid_or_moving_edition(self):
        plan = self.detect(b"PK\x03\x04invalid zip")
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(update.RetrySource):
                update.prepare(update.REPO, root, plan, fetch_archive=Mock(return_value=(self.original, None)))
            with self.assertRaises(update.ManualReview):
                update.prepare(update.REPO, root, plan, fetch_listing=Mock(return_value=self.page),
                               fetch_archive=Mock(return_value=(b"PK\x03\x04invalid zip", None)))
            self.assertFalse((root / update.PUBLISHED).exists())
