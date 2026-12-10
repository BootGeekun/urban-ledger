from datetime import date
from html import escape
from pathlib import Path
import sys
import unittest
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_census_small_areas_catalog import QUERY, TITLE, check_catalog
from source_update_errors import ManualReview, RetrySource


OSAKA = {"prefecture_code": "27", "prefecture_name": "大阪府",
         "statistical_table_id": "000040527992", "catalog_release_or_updated_date": "2026-12-01",
         "catalog_file_id": "000011034454", "catalog_release_count": 1}
KANAGAWA = {"prefecture_code": "14", "prefecture_name": "神奈川県",
            "statistical_table_id": "000040527784", "catalog_release_or_updated_date": "2026-12-01",
            "catalog_file_id": "000011034441", "catalog_release_count": 1}


def card(entry, *, table="1-2", stat_id=None, published=None, download_id=None, file_id=None, release_count=None):
    stat_id = stat_id or entry["statistical_table_id"]
    published = published or entry["catalog_release_or_updated_date"]
    download_id = download_id or stat_id
    file_id = entry["catalog_file_id"] if file_id is None else file_id
    release_count = entry["catalog_release_count"] if release_count is None else release_count
    detail = escape(urlencode({**QUERY, "stat_infid": stat_id}))
    return f"""
<article class="stat-resource_list-item stat-resource_list-item-dataset">
  <ul>
    <li class="stat-resource_list-detail-item">国勢調査</li>
    <li class="stat-resource_list-detail-item">
      令和７年国勢調査 / 集計結果（原数値） / 小地域集計（主な内容：基本単位区別、町丁・字別人口など）
      / {entry["prefecture_code"]}：{entry["prefecture_name"]}
    </li>
    <li class="stat-resource_list-detail-item"><span>調査年月</span> 2025年10月</li>
    <li class="stat-resource_list-detail-item"><span>公開（更新）日</span> {published}</li>
    <li class="stat-resource_list-detail-item">
      <a data-file_type="CSV" href="/stat-search/file-download?statInfId={download_id}&amp;fileKind=1"
        data-file_id="{file_id}" data-release_count="{release_count}">CSV</a>
    </li>
  </ul>
  <span class="stat-separator">人口等基本集計に関する集計</span>
  <span class="stat-separator">{table}</span>
  <span class="stat-separator">{TITLE}</span>
  <a href="/stat-search/files?{detail}" data-key="uid" data-value="{stat_id}">表の詳細</a>
</article>
"""


class CensusSmallAreaCatalogueTest(unittest.TestCase):
    def check(self, cards, *, scope="all", total=None, pager="", entries=(OSAKA, KANAGAWA)):
        seen = []
        doc = f'<span class="js-total_resource">{len(cards) if total is None else total}</span>' + pager + "".join(cards)

        def fetch(page, *, url):
            seen.append((page, parse_qs(urlsplit(url).query)))
            return doc

        report = check_catalog(entries, scope, fetch=fetch, today=date(2026, 12, 10))
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][0], 1)
        self.assertEqual(seen[0][1]["query"], [f'"{TITLE}"' + (' "大阪府"' if scope == "27" else "")])
        return report

    def test_checks_the_nationwide_or_prefectural_listing_once(self):
        nationwide = self.check([card(KANAGAWA), card(OSAKA)])
        local = self.check([card(OSAKA)], scope="27")
        self.assertEqual(nationwide["checkedPrefectureCount"], 2)
        self.assertEqual(local["checkedPrefectureCount"], 1)
        for result in (nationwide, local):
            self.assertFalse(result["changed"])
            self.assertFalse(result["needsReview"])
        self.assertEqual(nationwide, self.check([card(OSAKA), card(KANAGAWA)]))

    def test_detects_new_id_at_same_date_and_new_date_at_same_id(self):
        report = self.check([card(KANAGAWA, published="2026-12-04"), card(OSAKA, stat_id="000040529999")])
        self.assertTrue(report["changed"])
        self.assertFalse(report["needsReview"])
        changed, replaced = report["changes"]
        self.assertEqual(changed["listed"][0]["publishedOrUpdated"], "2026-12-04")
        self.assertEqual(replaced["retained"]["statisticalTableId"], OSAKA["statistical_table_id"])
        self.assertEqual(replaced["listed"][0]["statisticalTableId"], "000040529999")

    def test_detects_republished_file_and_count_when_the_table_and_date_stay_the_same(self):
        report = self.check([card(OSAKA, release_count=2), card(KANAGAWA, file_id="000011034999")])
        self.assertTrue(report["changed"])
        self.assertFalse(report["needsReview"])
        kanagawa, osaka = report["changes"]
        self.assertEqual(kanagawa["listed"], [{**kanagawa["retained"], "fileId": "000011034999"}])
        self.assertEqual(osaka["listed"], [{**osaka["retained"], "releaseCount": 2}])

    def test_keeps_an_older_retained_manifest_unverified_without_guessing_a_baseline(self):
        old = {key: value for key, value in OSAKA.items() if key not in ("catalog_file_id", "catalog_release_count")}
        report = self.check([card(OSAKA)], entries=(old,), scope="27")
        self.assertFalse(report["changed"])
        self.assertTrue(report["needsReview"])
        issue, = report["issues"]
        self.assertEqual(issue["kind"], "unrecorded_revision")
        self.assertNotIn("releaseCount", issue["retained"])
        self.assertEqual(issue["listed"][0]["releaseCount"], 1)
        replaced = self.check([card(OSAKA, stat_id="000040529999")], entries=(old,), scope="27")
        self.assertTrue(replaced["changed"])
        self.assertTrue(replaced["needsReview"])

    def test_reports_missing_and_multiple_records_without_selecting_old_or_new(self):
        report = self.check([card(OSAKA), card(OSAKA, stat_id="000040529999")])
        self.assertTrue(report["needsReview"])
        self.assertFalse(report["changed"])
        missing, duplicate = report["issues"]
        self.assertEqual((missing["kind"], missing["prefectureCode"]), ("missing", "14"))
        self.assertEqual((duplicate["kind"], duplicate["prefectureCode"]), ("multiple_records", "27"))
        self.assertEqual(len(duplicate["listed"]), 2)
        reversed_report = self.check([card(OSAKA, stat_id="000040529999"), card(OSAKA)])
        self.assertEqual(reversed_report, report)

    def test_rejects_another_table_or_mismatched_download_even_for_a_matching_title(self):
        report = self.check([card(KANAGAWA, table="2"), card(OSAKA, download_id="000040529999")])
        self.assertFalse(report["changed"])
        self.assertEqual([(issue["kind"], issue["prefectureCode"]) for issue in report["issues"]],
                         [("unverified_record", "14"), ("unverified_record", "27")])

    def test_reports_shared_table_id_and_refuses_incomplete_pages(self):
        report = self.check([card(KANAGAWA, stat_id=OSAKA["statistical_table_id"]), card(OSAKA)])
        self.assertEqual([issue["kind"] for issue in report["issues"]], ["duplicate_id", "duplicate_id"])
        with self.assertRaisesRegex(ManualReview, "one complete"):
            self.check([card(OSAKA)], total=2)
        with self.assertRaisesRegex(ManualReview, "one complete"):
            self.check([card(OSAKA)], pager='<span class="stat-paginate-index">1/2ページ</span>')

    def test_reports_repeated_file_ids_and_invalid_revision_metadata(self):
        report = self.check([card(KANAGAWA, file_id=OSAKA["catalog_file_id"]), card(OSAKA)])
        self.assertFalse(report["changed"])
        self.assertEqual([issue["kind"] for issue in report["issues"]], ["duplicate_file_id", "duplicate_file_id"])
        malformed = card(KANAGAWA, release_count=0)
        missing = card(OSAKA).replace(' data-file_id="000011034454"', "")
        report = self.check([malformed, missing])
        self.assertFalse(report["changed"])
        self.assertEqual([issue["kind"] for issue in report["issues"]], ["unverified_record", "unverified_record"])

    def test_reports_transport_failure_separately_from_a_successful_listing(self):
        def fetch_failure(error):
            def fetch(_page, *, url):
                raise error(url)
            return fetch

        for error in (lambda _: URLError("not available"), lambda url: HTTPError(url, 503, "unavailable", {}, None)):
            with self.assertRaises(RetrySource):
                check_catalog([OSAKA], fetch=fetch_failure(error), today=date(2026, 12, 10))
        with self.assertRaises(ManualReview):
            check_catalog([OSAKA], fetch=fetch_failure(lambda url: HTTPError(url, 404, "missing", {}, None)),
                          today=date(2026, 12, 10))
