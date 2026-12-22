"""Register fixtures are synthetic. No host or third-party copy is needed in CI."""

from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collect_development_discovery as collector
import discovery_notice_scope as scope
import discovery_notices as notices
from project_history_review import validate_inspection
from project_update_policy import ProjectReviewRequired, check_discovery


START = datetime(2026, 12, 16, tzinfo=timezone.utc)
NAKANO = scope.START_PAGES[scope.NAKANO][0]
WORKS = scope.START_PAGES[scope.NAKANOSHIMA][0]
NEWS = scope.START_PAGES[scope.HAKOZAKI][0]
PLAN = scope.BLOCK + "assets/business-plan.pdf?20260612"
ARTICLE = NEWS + "45/"
HANDOUT = scope.BLOCK + "manager/wp-content/uploads/2026/09/test.pdf"
UPLOADS = scope.RAIL + "wordpress/wp-content/uploads/"
PDF = b"%PDF-1.7\nfirst"
OTHER = "https://outside.invalid/contact.pdf"


def meeting(count):
    heading = "中野駅新北口駅前エリア拠点施設整備に係る有識者会議"
    links = "".join(f'<a href="yushiki.files/a{i}.pdf">資料{i}</a>' for i in range(count))
    return (f'<h1>{heading}</h1><div class="wysiwyg_wp"><div class="h2bg"><h2>第２回 {heading}</h2></div>'
            f'<p>日時 令和８年11月13日<br>個人名を保存しない{links}</p></div>').encode()


def station(tag="h2", opening="13", label="開業日について"):
    return (f'<div class="wb-contents"><h1>ＪＲ貝塚駅について</h1>'
            f'<{tag}>＜令和８年12月11日＞JR貝塚駅の{label}</{tag}>'
            f'<p>開業日（令和9年3月{opening}日）について<a href="{OTHER}">他社の資料</a></p>'
            '<h2>＜令和7年4月25日＞貝塚駅の名称</h2><p>試験</p></div>').encode()


def works(*urls):
    entries = "".join(f'<li class="icon"><p>2026/11/18<a href="{url}">中之島駅部 合成資料</a></p></li>'
                      for url in urls)
    return f'<div id="top_contens"><h3>中之島駅部</h3><ul>{entries}</ul></div>'.encode()


def bulletin(heading="商業施設の開業", url=ARTICLE, category="お知らせ", day="2026-12-01"):
    return (f'<li class="p-information__item"><a class="p-information__item-link" href="{url}">'
            f'<time datetime="{day}">{day.replace("-", ".")}</time>'
            f'<span class="p-information__tag">{category}</span>'
            f'<p class="p-information__txt">{heading}</p></a></li>')


def listing(items, title="NEWS"):
    return (f'<main><h1>{title}</h1><ul>{items}</ul></main>'
            '<a href="/assets/business-plan.pdf?20260612">計画</a>').encode()


def detail(day="2026-12-01"):
    return (f'<main><article><time datetime="{day}">{day}</time>'
            '<h2 class="news-detail-page-title">掲載情報</h2><div class="article-body">担当者の連絡先'
            f'<a href="{HANDOUT}">資料</a><a href="{OTHER}">連携先</a></div>'
            f'<div class="button-container"><a href="{HANDOUT[:-4]}-nav.pdf">共通部品</a></div>'
            '</article></main>').encode()


class RegisteredNotices(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.visited = []
        self.pages = {
            NEWS: listing(bulletin() + bulletin("一般的なお知らせ", OTHER)),
            scope.CONSTRUCTION: listing(bulletin("工事の案内", OTHER, "工事情報"), "工事情報"),
            PLAN: PDF, ARTICLE: detail(), HANDOUT: PDF,
        }

    def get(self, url):
        self.assertTrue(scope.approved(self.source, url), "Unexpected fetch outside the project")
        self.visited.append(url)
        page = self.pages[url]
        if isinstance(page, Exception):
            raise page
        return page

    def read(self, source, days=0):
        self.visited.clear()
        self.source = source
        self.coverage = collector.ObservationCoverage()
        with redirect_stderr(StringIO()):
            path = collector.collect(source, self.folder / "records", self.folder / "raw",
                                     START + timedelta(days=days), self.get, self.coverage)
        self.assertFalse((self.folder / "raw").exists())
        if path:
            self.snapshot = path
            validate_inspection(source, path.read_bytes(), path.name)
            self.assertNotIn("担当者", path.read_text())
            self.assertNotIn(OTHER, path.read_text())
            return json.loads(path.read_bytes())

    def test_new_meeting_rotates_unchecked_pdfs_and_keeps_date(self):
        self.pages[NAKANO] = meeting(8)
        for i in range(8):
            self.pages[scope.NAKANO_DIR + f"yushiki.files/a{i}.pdf"] = PDF
        first = self.read(scope.NAKANO)
        self.assertEqual(len(first["pdfFingerprints"]), 6)
        self.assertEqual(first["projects"][0]["meetingOn"], "2026-11-13")
        self.assertNotIn("個人名", self.snapshot.read_text())
        second = self.read(scope.NAKANO, 7)
        self.assertEqual(len(second["pdfFingerprints"]), 8)
        self.assertTrue(check_discovery(scope.NAKANO, first, second, "www.city.tokyo-nakano.lg.jp"))
        self.assertIsNone(self.read(scope.NAKANO, 14))
        self.pages[NAKANO] = meeting(2).replace(b"yushiki.files/a1.pdf", OTHER.encode())
        with self.assertRaises(ValueError):
            self.read(scope.NAKANO, 21)
        self.assertEqual(self.visited, [NAKANO])

    def test_future_opening_has_a_separate_announcement_and_no_third_party_fetch(self):
        self.pages[scope.STATION] = station()
        first = self.read(scope.KAIZUKA)
        self.assertEqual(self.visited, [scope.STATION])
        self.assertEqual(first["url"], scope.FUKUOKA)
        self.assertNotIn(scope.STATION, self.snapshot.read_text())
        opening = next(row for row in first["projects"] if row["kind"] == "opening")
        self.assertEqual((opening["announcedOn"], opening["plannedOpeningOn"]), ("2026-12-11", "2027-03-13"))
        self.assertIsNone(self.read(scope.KAIZUKA, 7))
        self.pages[scope.STATION] = station(opening="14")
        correction = self.read(scope.KAIZUKA, 14)
        with self.assertRaises(ProjectReviewRequired):
            check_discovery(scope.KAIZUKA, first, correction, "www.city.fukuoka.lg.jp")
        for malformed in (station("h3"), station("p"), station(opening="32"),
                          station().replace("令和9年3月13日".encode(), b"2027/3/13")):
            self.pages[scope.STATION] = malformed
            with self.assertRaises(ValueError):
                self.read(scope.KAIZUKA, 21)

    def test_opening_announcement_date_formats_corrections_and_cancellation(self):
        for phrase in ("開業日：令和９年３月１３日", "開業日は2027年3月13日"):
            data = station().decode().replace("開業日（令和9年3月13日）", phrase).encode()
            items = notices.collect(scope.KAIZUKA, lambda _: data)
            self.assertEqual(items[0]["plannedOpeningOn"], "2027-03-13")
        self.pages[scope.STATION] = station(label="開業日の変更")
        self.assertNotIn("plannedOpeningOn", self.read(scope.KAIZUKA)["projects"][-1])

    def test_correcting_only_the_listing_date_invalidates_the_old_detail(self):
        self.read(scope.HAKOZAKI)
        self.pages[NEWS] = listing(bulletin(day="2026-12-03"))
        self.pages[ARTICLE] = OSError("offline")
        later = self.read(scope.HAKOZAKI, 7)
        item = next(p for p in later["projects"] if p["id"] == "news-45")
        self.assertEqual(item["announcedOn"], "2026-12-03")
        self.assertNotIn("detail", item)
        self.assertNotIn(HANDOUT, self.visited)

    def test_archive_allowlist_disappearance_and_renewed_pdf(self):
        old = UPLOADS + "2024/12/240910.pdf"
        next_url = UPLOADS + "2026/10/" + quote("工事（中之島駅部）.pdf")
        self.pages.update({WORKS: works(old, next_url, UPLOADS + "2026/10/other.pdf"), old: PDF, next_url: PDF})
        first = self.read(scope.NAKANOSHIMA)
        self.assertCountEqual(self.visited, [WORKS, old, next_url])
        self.assertEqual(sum(row.get("linkNeedsReview", False) for row in first["projects"]), 1)
        self.pages[next_url] = PDF + b"updated"
        updated = self.read(scope.NAKANOSHIMA, 7)
        self.assertNotEqual(first["pdfFingerprints"][next_url], updated["pdfFingerprints"][next_url])
        with self.assertRaises(ProjectReviewRequired):
            check_discovery(scope.NAKANOSHIMA, first, updated, "www.kr-railway.co.jp")
        self.pages[WORKS] = works(next_url)
        after = self.read(scope.NAKANOSHIMA, 14)
        self.assertEqual(self.visited, [WORKS, next_url])
        self.assertEqual([r["listed"] for r in after["projects"]].count(False), 2)
        self.assertIn(old, after["pdfFingerprints"])
        self.pages[WORKS] = works()
        with self.assertRaises(ValueError):
            self.read(scope.NAKANOSHIMA, 21)

    def test_construction_is_independent_and_details_cannot_extend_the_host_registry(self):
        first = self.read(scope.HAKOZAKI)
        self.assertCountEqual(self.visited, [NEWS, scope.CONSTRUCTION, PLAN, ARTICLE, HANDOUT])
        self.assertCountEqual([p["kind"] for p in first["projects"]], ["plan", "retail", "construction"])
        self.assertIsNone(self.read(scope.HAKOZAKI, 7))
        self.pages[scope.CONSTRUCTION] = listing("", "工事情報")
        with self.assertRaises(ValueError):
            self.read(scope.HAKOZAKI, 14)
        self.assertEqual(self.coverage.register.failed, 1)

    def test_reject_mismatching_dates_and_untrusted_prior_links(self):
        self.read(scope.HAKOZAKI)
        for i, body in enumerate((OSError("offline"), detail("2026-11-30")), 1):
            self.pages[ARTICLE] = body
            self.assertIsNone(self.read(scope.HAKOZAKI, 7 * i))
            self.assertEqual(self.coverage.details.failed, 1)
            self.assertNotIn(HANDOUT, self.visited)
        self.pages[NEWS] = listing(bulletin("商業施設の開業延期", day="2026-12-10"))
        later = self.read(scope.HAKOZAKI, 21)
        item = next(p for p in later["projects"] if p["id"] == "news-45")
        self.assertEqual(item["kind"], "schedule")
        self.assertNotIn("detail", item)
        self.assertNotIn(HANDOUT, self.visited)
        self.pages[ARTICLE] = detail("2026-12-10")
        recovered = self.read(scope.HAKOZAKI, 28)
        facts = next(p["detail"]["facts"] for p in recovered["projects"] if p["id"] == "news-45")
        self.assertEqual(facts["publishedOn"], "2026-12-10")

    def test_pending_corruption_is_rejected_before_transport_and_publication(self):
        self.read(scope.HAKOZAKI)
        original = self.snapshot.read_bytes()
        for change in ("contact", "wrong-date", "offsite", "tracking", "unsafe-validator"):
            record = json.loads(original)
            item = next(p for p in record["projects"] if p["id"] == "news-45")
            if change == "contact":
                item["body"] = "非公開"
            elif change == "wrong-date":
                item["detail"]["facts"]["publishedOn"] = "2026-12-10"
            elif change == "offsite":
                item["detail"]["facts"]["documents"][0]["url"] = OTHER
            elif change == "tracking":
                item["trackUrl"] += "?key=unexpected"
            else:
                record["pdfFingerprints"][PLAN]["etag"] = "bad\nheader"
            data = (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode()
            self.snapshot.write_bytes(data)
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    validate_inspection(scope.HAKOZAKI, data, self.snapshot.name)
                with self.assertRaises(ValueError):
                    self.read(scope.HAKOZAKI, 7)
                self.assertEqual(self.visited, [])

    def test_redirects_and_encoded_traversal_are_rejected(self):
        transport = collector.transport(scope.HAKOZAKI)
        self.assertEqual(transport._approved(ARTICLE), ARTICLE)
        for link in (OTHER, PLAN + "1", ARTICLE + "sibling", HANDOUT.replace("test", "%2E%2E%2Ftest"),
                     HANDOUT.replace("test", "sub%2Ftest"), HANDOUT + "?query", scope.BLOCK + "admin/"):
            with self.subTest(url=link), self.assertRaises(ValueError):
                transport._approved(link)
        with self.assertRaises(ValueError):
            transport._redirect(PLAN)
        self.assertFalse(scope.approved(scope.NAKANOSHIMA, UPLOADS + "2024/12/240911.pdf"))
        self.assertFalse(scope.approved(scope.KAIZUKA, scope.FUKUOKA))

    def test_duplicate_detail_must_agree_on_date_and_kind(self):
        self.pages[NEWS] = listing(bulletin() + bulletin("工事の案内", OTHER, "工事情報"))
        self.assertEqual(len(self.read(scope.HAKOZAKI)["projects"]), 3)
        self.pages[NEWS] = listing(bulletin() + bulletin("別件", OTHER, "工事情報"))
        with self.assertRaises(ValueError):
            self.read(scope.HAKOZAKI, 7)
