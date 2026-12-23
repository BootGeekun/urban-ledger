from contextlib import redirect_stderr
from datetime import date, timedelta
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import annual_osaka_standard_roads as annual
import fetch_osaka_standard_roads as acquisition
import publish_osaka_standard_roads as roads
from source_update_errors import ManualReview, RetrySource


TODAY = date(2026, 12, 13)


def listing_body(urls, originals, year, updated):
    links = []
    for name, url in urls.items():
        size = len(originals[url]) / 1024
        city_link = url.replace(acquisition.CITY_BASE, "./")
        links.append(f'<li><a href="{city_link}"><img src="images/pdf.gif" alt="" />'
                     f'{name}(PDF形式, {size:.2f}KB)</a></li>')
    return f'''
        <meta property="og:title" content="固定資産税路線価及び標準宅地一覧表" />
        <div class="page_day01"><p>{updated.year}年{updated.month}月{updated.day}日</p></div>
        <h2>令和{year - 2018}基準年度分</h2>
        <div class="mol_attachfileblock"><strong>区別の標準宅地一覧</strong>
          <ul>{''.join(links)}</ul>
          <ul class="mol_ccbytop"><li><a href="{roads.LICENSE}">CC BY 4.0</a></li></ul>
        </div>
    '''.encode()


def documents_for(years, urls):
    # Exercise the existing extracted text layout with future fiscal-year columns.
    years_text = [roads.fiscal_year_label(year) for year in years]
    initials = {}
    texts = {}
    for name, url in urls.items():
        marker = b"%PDF-1.7\n" + f"{name} {years}".encode()
        initials[url] = marker
        if name == acquisition.GUIDE:
            texts[marker] = "\n".join([
                acquisition.GUIDE,
                "主要な街路の路線価を千円単位で表示しています。",
                *[f"「{label}修正率」欄" for label in years_text],
            ])
        else:
            texts[marker] = "\n".join([
                f"{years_text[0]}標準宅地一覧表", name,
                "標準宅地 用途地区 路線価 " + " ".join(years_text),
                "所在", "番号 区分 (千円) " + " ".join(["修正率"] * len(years)),
                f"1 普住 見本通1番 400 {' '.join(['100.0'] * len(years))}",
                roads.NOTE,
            ])
    return initials, texts


def historian_files(root):
    return {entry.relative_to(root): entry.read_bytes() for entry in root.rglob("*") if entry.is_file()}


class StandardRoadCollectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed = roads.read_manifest(roads.RAW)
        attachments = annual.attachments(cls.seed)
        cls.urls = {name: entry["url"] for name, entry in attachments.items()}
        cls.originals = {entry["url"]: (roads.RAW / entry["file"]).read_bytes() for entry in attachments.values()}
        cls.updated = date.fromisoformat(cls.seed["siteUpdatedOn"])

    def setUp(self):
        # Keep tests independent of future changes to the retained active release.
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.workspace = Path(self.directory.name)
        self.repo = self.workspace / "repo"
        seed = self.repo / annual.ARCHIVE / roads.SEED
        seed.mkdir(parents=True)
        for entry in roads.RAW.iterdir():
            if entry.is_file():
                (seed / entry.name).write_bytes(entry.read_bytes())
        roads.publish_archive(self.repo / annual.ARCHIVE, self.repo / annual.PUBLISHED)
        self.day = TODAY
        self.base = self.seed["baseFiscalYear"]
        self.source_urls = self.urls.copy()
        self.source_pdfs = self.originals.copy()
        self.site_day = self.updated
        self.live_page = None
        self.requests = []
        mock = patch.object(acquisition, "fetch", side_effect=self.fetch)
        mock.start()
        self.addCleanup(mock.stop)

    def fetch(self, url, content_type, limit):
        self.requests.append(url)
        if url == roads.SOURCE:
            self.assertEqual((content_type, limit), ("text/html", acquisition.MAX_HTML_BYTES))
            if self.live_page is not None:
                return self.live_page
            return listing_body(self.source_urls, self.source_pdfs, self.base, self.site_day)
        self.assertEqual((content_type, limit), ("application/pdf", roads.MAX_PDF_BYTES))
        return self.source_pdfs[url]

    def plan(self, repo=None):
        return annual.check(self.repo if repo is None else repo, today=self.day)

    def test_unchanged_monthly_check_audits_every_pdf_once(self):
        self.assertIsNone(self.plan())
        self.assertEqual(set(self.requests), {roads.SOURCE, *self.urls.values()})
        self.assertEqual(len(self.requests), 26)
        self.assertEqual(set((self.repo / annual.ARCHIVE).iterdir()), {self.repo / annual.ARCHIVE / roads.SEED})

    def test_same_url_same_size_replacement_keeps_the_original(self):
        name = annual.WARDS[-1]
        url = self.urls[name]
        original = self.originals[url]
        self.assertIn(b"%\xb5\xb5\xb5\xb5", original[:20])
        self.source_pdfs[url] = original.replace(b"%\xb5\xb5\xb5\xb5", b"%\xb6\xb5\xb5\xb5", 1)
        plan = self.plan()
        self.assertEqual(plan["changedUrls"], [])
        self.assertEqual(plan["changedPdfs"], [name])
        self.assertFalse(plan["listingDateChanged"])
        self.assertEqual(len(self.requests), 27)

        stage = self.workspace / "stage"
        annual.prepare(self.repo, stage, json.loads(json.dumps(plan)), today=self.day)
        old_raw = self.repo / annual.ARCHIVE / roads.SEED
        raw = stage / annual.ARCHIVE
        self.assertEqual(historian_files(raw / roads.SEED), historian_files(old_raw))
        path = raw / "revisions" / str(self.base) / plan["revision"]
        self.assertEqual((path / url.rsplit("/", 1)[-1]).read_bytes(), self.source_pdfs[url])
        manifest = roads.read_manifest(path)
        self.assertRegex(manifest["listingSha256"], r"^[0-9a-f]{64}$")
        roads.publish_archive(raw, stage / annual.PUBLISHED, verify=True)
        self.assertIsNone(self.plan(stage))

    def test_changed_ward_url_reaches_both_compatible_public_records(self):
        name = "北区"
        url = roads.ATTACHMENTS + "50.pdf"
        self.source_urls[name] = url
        self.source_pdfs[url] = self.originals[self.urls[name]]
        plan = self.plan()
        self.assertEqual(plan["changedUrls"], [name])
        self.assertEqual(plan["changedPdfs"], [])
        stage = self.workspace / "stage"
        annual.prepare(self.repo, stage, plan, today=self.day)
        public = stage / annual.PUBLISHED
        code = acquisition.WARD_CODES[name]
        self.assertEqual(json.loads((public / "current.json").read_bytes())["verification"]["wards"][code]["source"], url)
        self.assertEqual(json.loads((public / "areas" / f"{code}.json").read_bytes())["source"], url)

    def test_staged_new_base_keeps_last_release_and_extends_with_next_rate(self):
        previous = historian_files(self.repo / annual.PUBLISHED)
        original_pdf_text = roads.pdf_text
        self.base = 2027
        self.day = self.site_day = date(2027, 4, 1)
        self.source_urls[acquisition.GUIDE] = roads.ATTACHMENTS + "R9.pdf"
        self.source_pdfs, future_texts = documents_for([2027], self.source_urls)
        with patch.object(roads, "pdf_text", side_effect=lambda data: (
            future_texts[data] if data in future_texts else original_pdf_text(data)
        )):
            plan = self.plan()
            self.assertTrue(plan["baseYearChange"])
            self.assertEqual(plan["years"], [2027])
            stage = self.workspace / "next-base"
            annual.prepare(self.repo, stage, plan, today=self.day)
            archive, public = stage / annual.ARCHIVE, stage / annual.PUBLISHED
            active = json.loads((public / "current.json").read_bytes())
            self.assertEqual((active["baseFiscalYear"], active["through"], active["years"]), (2027, 2027, [2027]))
            self.assertNotIn("archive", active)
            historical = historian_files(public / "history" / "2024")
            index_path = Path("current.json")
            self.assertEqual({path: data for path, data in historical.items() if path != index_path},
                             {path: data for path, data in previous.items() if path != index_path})
            history_index = json.loads(historical[index_path])
            prior_index = json.loads(previous[index_path])
            self.assertEqual(history_index["years"], prior_index["years"])
            self.assertEqual(history_index["sha256"], prior_index["sha256"])
            source = history_index["archive"]
            self.assertEqual(set(source["wards"]), set(active["verification"]["wards"]))
            north = acquisition.WARD_CODES["北区"]
            self.assertEqual(history_index["verification"]["wards"][north]["source"],
                             active["verification"]["wards"][north]["source"])
            self.assertEqual(source["wards"][north]["path"], f"{annual.ARCHIVE}/2024/51.pdf")
            for ref in (source["guide"], *source["wards"].values()):
                self.assertEqual(ref["url"], "https://github.com/BootGeekun/urban-ledger/releases/download/"
                                 f"raw-road-values/{ref['sha256']}.pdf")
            self.assertNotIn("url", source["manifest"])
            for ref in (source["manifest"], source["guide"], *source["wards"].values()):
                self.assertEqual(sha256((stage / ref["path"]).read_bytes()).hexdigest(), ref["sha256"])
            self.assertNotEqual(source["wards"][north]["sha256"], active["verification"]["wards"][north]["sourceSha256"])
            self.assertEqual(historian_files(archive / "2024"), historian_files(self.repo / annual.ARCHIVE / "2024"))

            self.source_urls[acquisition.GUIDE] = roads.ATTACHMENTS + "R10.pdf"
            self.day = self.site_day = date(2028, 4, 1)
            self.source_pdfs, more_texts = documents_for([2027, 2028], self.source_urls)
            future_texts.update(more_texts)
            extension = self.plan(stage)
            self.assertFalse(extension["baseYearChange"])
            self.assertEqual(extension["years"], [2027, 2028])
            later = self.workspace / "next-rate"
            annual.prepare(stage, later, extension, today=self.day)
            roads.publish_archive(later / annual.ARCHIVE, later / annual.PUBLISHED, verify=True)
            self.assertEqual(historian_files(later / annual.PUBLISHED / "history" / "2024"), historical)
            self.assertEqual(historian_files(later / annual.ARCHIVE / "revisions" / "2027" / plan["revision"]),
                             historian_files(archive / "revisions" / "2027" / plan["revision"]))

    def test_waiting_partial_and_unfamiliar_format_are_distinct(self):
        self.day = date(2027, 4, 1)
        log = StringIO()
        with redirect_stderr(log):
            self.assertIsNone(self.plan())
        self.assertIn("Awaiting Osaka City standard land materials for fiscal year 2027", log.getvalue())

        self.base = 2027
        self.site_day = self.day
        page = listing_body(self.source_urls, self.source_pdfs, self.base, self.site_day)
        self.live_page = page.split(b'<div class="mol_attachfileblock">')[0] + (
            "<h3>標準宅地一覧表</h3><p>資料は掲載予定です。</p>".encode()
        )
        with redirect_stderr(log):
            self.assertIsNone(self.plan())
        self.assertIn("The city lists the tables as pending", log.getvalue())
        self.live_page = None
        with self.assertRaisesRegex(RetrySource, "index base 2027 disagrees with guide years"):
            self.plan()
        self.source_urls.pop("北区")
        with self.assertRaisesRegex(RetrySource, "missing links for 北区"):
            self.plan()
        self.source_urls["北区"] = self.urls["北区"]
        page = listing_body(self.source_urls, self.source_pdfs, self.base, self.site_day)
        self.live_page = page.replace(b"R8.pdf", b"readme-2027.pdf")
        with self.assertRaisesRegex(ManualReview, "guide PDF URL"):
            self.plan()
        self.live_page = page.replace(b"mol_ccbytop", b"elsewhere")
        with self.assertRaisesRegex(ManualReview, "Missing CC BY 4.0"):
            self.plan()

    def test_mixed_old_ward_is_partial_and_unknown_ward_units_need_review(self):
        self.base = 2027
        self.day = self.site_day = date(2027, 4, 1)
        self.source_pdfs, texts = documents_for([2027], self.source_urls)
        original_pdf_text = roads.pdf_text
        with patch.object(roads, "pdf_text", side_effect=lambda data: (
            texts[data] if data in texts else original_pdf_text(data)
        )):
            url = self.source_urls["北区"]
            entry = self.source_pdfs[url]
            self.source_pdfs[url] = self.originals[url]
            with self.assertRaisesRegex(RetrySource, r"北区 PDF page 1.*\[2024, 2025, 2026\]"):
                self.plan()
            self.source_pdfs[url] = entry
            texts[entry] = texts[entry].replace("(千円)", "(円)")
            with self.assertRaisesRegex(ManualReview, r"北区 PDF page 1: unexpected title, columns, units"):
                self.plan()

    def test_changed_after_check_leaves_no_staged_outputs(self):
        self.site_day = self.updated + timedelta(days=1)
        plan = self.plan()
        self.site_day += timedelta(days=1)
        stage = self.workspace / "stage"
        with self.assertRaisesRegex(RetrySource, "changed after the source check"):
            annual.prepare(self.repo, stage, plan, today=self.day)
        self.assertFalse(stage.exists())


class OsakaSourceTransportTest(unittest.TestCase):
    def test_transient_and_redirect_statuses_are_distinct(self):
        for status, error_type in ((503, RetrySource), (302, ManualReview), (404, ManualReview)):
            with self.subTest(status=status), patch.object(acquisition, "build_opener") as opener:
                opener.return_value.open.side_effect = HTTPError(roads.SOURCE, status, "response", None, None)
                with self.assertRaises(error_type):
                    acquisition.fetch(roads.SOURCE, "text/html", acquisition.MAX_HTML_BYTES)

    def test_rejects_attachments_outside_exact_official_pdf_paths(self):
        with patch.object(acquisition, "build_opener") as opener:
            for url in (roads.ATTACHMENTS + "51.pdf?other=1", "https://osaka.example/51.pdf"):
                with self.subTest(url=url), self.assertRaises(ValueError):
                    acquisition.fetch(url, "application/pdf", roads.MAX_PDF_BYTES)
            opener.assert_not_called()


if __name__ == "__main__":
    unittest.main()
