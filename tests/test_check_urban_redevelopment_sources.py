from hashlib import sha256
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_urban_redevelopment_sources as checker


ARCHIVE = b"accepted workbook"
CORRECTION = "（R8.8.13修正）"
TABLE = "[1]市街地再開発事業"
ENTRIES = tuple({
    "asOf": f"{year}-03-31",
    "source": checker.MLIT + f"toshi_tosiko_tk_{year:06}.html",
    "archiveSource": checker.MLIT + f"content/{year:09}.xls",
    "correctedOn": "2026-08-13",
    "archiveSha256": sha256(ARCHIVE).hexdigest(),
} for year in (2025, 2024))
CURRENT = ENTRIES[0]


def index(years=(2025, 2024)):
    entries = "".join(f'<a href="toshi_tosiko_tk_{year:06}.html">令和{year-2018}年調査結果</a><br>' for year in years)
    return f"<p>【調査結果】<br>{entries}</p>".encode()


def catalogue(entry, *, table=True, duplicate=False, label=CORRECTION, url=None):
    era = int(entry["asOf"][:4]) - 2018
    row = f'<a href="{url or entry["archiveSource"]}">{TABLE}</a>{label}<br>'
    distractor = f'<a href="content/123456789.xls">{TABLE}</a><br>'
    return (f'<p>○令和{era}年調査結果（令和{era}年３月３１日現在）<br>'
            f'・№8 その他<br>（4）市街地再開発事業<br>{distractor}'
            '<a href="content/123456789.zip">一括ダウンロード</a><br>'
            '・№9 市街地開発事業<br>（4）市街地再開発事業<br>'
            f'{row * (1 + duplicate) if table else ""}（5）別表<br>{distractor}</p>').encode()


class AuditRedevelopmentSources(unittest.TestCase):
    def setUp(self):
        self.responses = {checker.INDEX: index()}
        for entry in ENTRIES:
            self.responses[entry["source"]] = catalogue(entry)
            self.responses[entry["archiveSource"]] = ARCHIVE
        self.request = Mock(side_effect=self.respond)

    def respond(self, url, **options):
        response = self.responses[url]
        if isinstance(response, Exception):
            raise response
        return response

    def run_audit(self):
        return checker.audit(ENTRIES, self.request)

    def test_every_run_hashes_both_sources_via_five_requests(self):
        for _ in range(2):
            self.request.reset_mock()
            report = self.run_audit()
            self.assertEqual(report["status"], "unchanged")
            self.assertEqual(self.request.call_count, 5)
            for entry, result in zip(ENTRIES, report["editions"]):
                self.assertEqual(result["status"], "same_sha256")
                self.assertEqual(result["observedArchiveSha256"], entry["archiveSha256"])
                self.assertEqual(result["observedArchiveBytes"], len(ARCHIVE))
                self.request.assert_any_call(entry["archiveSource"], xls=True)

    def test_new_year_and_correction_date_do_not_imply_changed_bytes(self):
        self.responses[checker.INDEX] = index((2026, 2025, 2024))
        self.responses[CURRENT["source"]] = catalogue(CURRENT, label="（R8.12.1訂正）")
        report = self.run_audit()
        self.assertEqual(report["status"], "review")
        self.assertEqual(report["index"]["status"], "new_year")
        self.assertEqual([entry["year"] for entry in report["index"]["newYears"]], [2026])
        self.assertEqual(report["editions"][0]["status"], "correction_date_only")
        self.assertEqual(report["editions"][0]["correctedOn"], "2026-12-01")
        self.assertEqual(self.request.call_count, 5)

    def test_changed_bytes_are_detected_with_same_or_changed_correction_date(self):
        self.responses[CURRENT["archiveSource"]] = b"changed workbook"
        for label, expected in ((CORRECTION, "same_day_content_change"), ("（R8.12.1修正）", "content_change")):
            with self.subTest(label=label):
                self.responses[CURRENT["source"]] = catalogue(CURRENT, label=label)
                report = self.run_audit()
                self.assertEqual(report["status"], "review")
                result = report["editions"][0]
                self.assertEqual(result["status"], expected)
                self.assertEqual(result["observedArchiveSha256"], sha256(b"changed workbook").hexdigest())

    def test_checks_the_new_archive_when_official_file_url_changes(self):
        replacement = checker.MLIT + "content/777777777.xls"
        self.responses[CURRENT["source"]] = catalogue(CURRENT, url=replacement)
        self.responses[replacement] = ARCHIVE
        report = self.run_audit()
        self.assertEqual(report["status"], "review")
        self.assertEqual(report["editions"][0]["status"], "locator_changed")
        self.request.assert_any_call(replacement, xls=True)

    def test_wrong_section_csv_and_ambiguous_tables_are_not_fetched(self):
        for options in ({"table": False}, {"duplicate": True}, {"url": "content/123456789.zip"}):
            with self.subTest(options=options):
                self.request.reset_mock()
                self.responses[CURRENT["source"]] = catalogue(CURRENT, **options)
                report = self.run_audit()
                self.assertEqual(report["status"], "incomplete")
                self.assertEqual(report["editions"][0]["status"], "table_unknown")
                self.assertEqual(report["editions"][1]["status"], "same_sha256")
                self.assertEqual(self.request.call_count, 4)

    def test_http_errors_are_incomplete_and_do_not_stop_other_checks(self):
        self.responses[checker.INDEX] = HTTPError(checker.INDEX, 503, "Unavailable", {}, None)
        self.responses[CURRENT["archiveSource"]] = HTTPError(CURRENT["archiveSource"], 404, "Not found", {}, None)
        report = self.run_audit()
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(report["index"], {"status": "http_failed", "detail": "HTTP 503"})
        self.assertEqual(report["editions"][0]["status"], "http_failed")
        self.assertEqual(report["editions"][0]["stage"], "archive")
        self.assertEqual(report["editions"][0]["detail"], "HTTP 404")
        self.assertEqual(report["editions"][1]["status"], "same_sha256")


DISTRICT = {**CURRENT, "dataset": checker.DISTRICT_DATASET, "correctedOn": None}
DISTRICT_TABLE = "（1）地区計画"


def district_catalogue(*, url=DISTRICT["archiveSource"], heading="・№11 地区計画等", table=True, ambiguous=False,
                       label="", era=7):
    row = f'<a href="{url}">{DISTRICT_TABLE}</a>{label}<br>'
    distractor = f'<a href="content/999999999.xls">{DISTRICT_TABLE}</a><br>'
    return (f'<p>○令和{era}年調査結果（令和{era}年３月３１日現在）<br>・№10 その他<br>{distractor}'
            f'{heading}<br>{row if table else ""}{"別リンク" + distractor if ambiguous else ""}'
            '<a href="content/123456789.xls">（2）防災街区整備地区計画</a><br>'
            f'・№12 その他<br>{distractor}</p>').encode()


class AuditDistrictPlanSources(unittest.TestCase):
    def setUp(self):
        self.responses = {
            checker.INDEX: index(),
            DISTRICT["source"]: district_catalogue(),
            DISTRICT["archiveSource"]: ARCHIVE,
        }
        self.request = Mock(side_effect=lambda url, xls=False: self.responses[url])

    def run_audit(self):
        return checker.audit((DISTRICT,), self.request)

    def test_current_edition_has_no_official_correction_and_needs_three_requests(self):
        report = self.run_audit()
        self.assertEqual(report["status"], "unchanged")
        row, = report["editions"]
        self.assertEqual(row["status"], "same_sha256")
        self.assertIsNone(row["accepted"]["correctedOn"])
        self.assertIsNone(row["correctedOn"])
        self.assertEqual(row["observedArchiveSha256"], DISTRICT["archiveSha256"])
        self.assertEqual(self.request.call_count, 3)
        self.request.assert_any_call(DISTRICT["archiveSource"], xls=True)

    def test_reports_new_year_and_first_correction_independently(self):
        self.responses[checker.INDEX] = index((2026, 2025, 2024))
        self.responses[DISTRICT["source"]] = district_catalogue(label=CORRECTION)
        report = self.run_audit()
        self.assertEqual(report["status"], "review")
        self.assertEqual(report["index"]["status"], "new_year")
        self.assertEqual([entry["year"] for entry in report["index"]["newYears"]], [2026])
        row, = report["editions"]
        self.assertEqual(row["correctedOn"], "2026-08-13")
        self.assertEqual(row["status"], "correction_date_only")
        self.assertEqual(self.request.call_count, 3)

    def test_requires_one_matching_xls_anchor_in_the_official_chapter(self):
        for options in ({"table": False}, {"ambiguous": True}, {"heading": "・№11 別表"},
                        {"url": "content/123456789.zip"}, {"url": "https://example.org/content/123456789.xls"}):
            with self.subTest(options=options):
                self.request.reset_mock()
                self.responses[DISTRICT["source"]] = district_catalogue(**options)
                report = self.run_audit()
                self.assertEqual(report["status"], "incomplete")
                self.assertEqual(report["editions"][0]["status"], "table_unknown")
                self.assertEqual(self.request.call_count, 2)

    def test_distinguishes_changed_url_from_changed_undated_content(self):
        self.responses[DISTRICT["archiveSource"]] = b"changed workbook"
        report = self.run_audit()
        row, = report["editions"]
        self.assertEqual(report["status"], "review")
        self.assertEqual(row["status"], "content_change")
        self.assertIsNone(row["correctedOn"])
        self.assertEqual(row["observedArchiveSha256"], sha256(b"changed workbook").hexdigest())
        replacement = checker.MLIT + "content/777777777.xls"
        self.responses[DISTRICT["source"]] = district_catalogue(url=replacement)
        self.responses[replacement] = ARCHIVE
        report = self.run_audit()
        row, = report["editions"]
        self.assertEqual(report["status"], "review")
        self.assertEqual(row["status"], "locator_changed")
        self.request.assert_any_call(replacement, xls=True)

    def test_incomplete_http_response_does_not_report_a_content_change(self):
        self.request.side_effect = (index(), district_catalogue(),
                                    checker.SourceReadError("Response body length differs from Content-Length"))
        report = self.run_audit()
        row, = report["editions"]
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual((row["status"], row["stage"]), ("http_failed", "archive"))
        self.assertNotIn("observedArchiveSha256", row)


    def test_previous_district_workbook_change_is_detected_with_one_index_request(self):
        current, previous = checker.accepted_district_editions(checker.DISTRICT_RAW, True)
        self.assertEqual(previous["asOf"], "2024-03-31")
        self.assertIsNone(previous["correctedOn"])
        self.assertEqual(checker.accepted_district_editions(checker.DISTRICT_RAW, False), (current,))
        self.responses = {
            checker.INDEX: (f'<p>【調査結果】<br><a href="{current["source"]}">令和7年調査結果</a><br>'
                            f'<a href="{previous["source"]}">令和6年調査結果</a></p>').encode(),
            current["source"]: district_catalogue(url=current["archiveSource"]),
            previous["source"]: district_catalogue(url=previous["archiveSource"], era=6),
            current["archiveSource"]: (checker.DISTRICT_RAW / current["file"]).read_bytes(),
            previous["archiveSource"]: b"changed previous workbook",
        }
        report = checker.audit((current, previous), self.request)
        self.assertEqual(report["status"], "review")
        self.assertEqual([row["status"] for row in report["editions"]], ["same_sha256", "content_change"])
        self.assertEqual(report["editions"][1]["observedArchiveSha256"],
                         sha256(b"changed previous workbook").hexdigest())
        self.assertEqual(self.request.call_count, 5)
        self.assertEqual(sum(call.args == (checker.INDEX,) for call in self.request.call_args_list), 1)
