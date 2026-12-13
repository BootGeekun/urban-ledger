import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import collect_development_discovery as discovery
import discovery_yokohama as city
from project_history_review import UpdateError, collected_originals, validate_inspection
from project_update_policy import ProjectReviewRequired, check_discovery


TITLE = "１・３・４号試験線に関する都市計画案の縦覧"
PERIOD = "令和８年11月13日（金曜日）から<br>令和８年12月28日（月曜日）まで"
START = datetime(2026, 12, 13, tzinfo=timezone.utc)


def row(link="ic.html", subject=TITLE, period=PERIOD):
    return f'<tr><td><a href="{link}">{subject}</a><br>道路</td><td>{period}</td></tr>'


def page(rows):
    return (
        f'<html><head><meta property="og:url" content="{city.SOURCE_URL}"></head><body>'
        '<main><h1>都市計画案縦覧</h1><div class="contents-area"><h2>都市計画案縦覧のお知らせ</h2>'
        '<table><caption>都市計画案縦覧のお知らせ</caption>'
        f'<tr><th>件名</th><th>縦覧期間</th></tr>{rows}</table></div>'
        '<p>お問合せ　担当者名　電話 000-000-0000</p><a href="notice.pdf">意見書</a>'
        '<nav><a href="./ic.html">別の見出し</a></nav></main></body></html>'
    ).encode()


def serialized(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()


class YokohamaInspectionTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.history = root / "history"
        self.raw = root / "raw"

    def observe(self, rows, days=0):
        get = Mock(return_value=page(rows))
        coverage = discovery.ObservationCoverage()
        path = discovery.collect(city.SOURCE_ID, self.history, self.raw, START + timedelta(days=days),
                                 get, coverage)
        get.assert_called_once_with(city.SOURCE_URL)
        self.assertEqual((coverage.details.targeted, coverage.pdfs.targeted, coverage.originals.targeted), (0, 0, 0))
        self.assertFalse(self.raw.exists())
        if path:
            validate_inspection(city.SOURCE_ID, path.read_bytes(), path.name)
        return path

    def test_only_public_table_fields_no_detail_or_pdf(self):
        first = self.observe(row(city.DIRECTORY + "ic.html"))
        record = json.loads(first.read_bytes())
        self.assertEqual(record["projects"], [{
            "id": "ic-2026-11-13", "title": TITLE, "noticeUrl": city.ORIGIN + city.DIRECTORY + "ic.html",
            "inspectionStartsOn": "2026-11-13", "inspectionEndsOn": "2026-12-28",
            "listed": True, "firstObservedAt": record["observedAt"],
        }])
        self.assertEqual(record["areaCodes"], ["14100"])
        self.assertNotIn("お問合せ", first.read_text())
        self.assertIsNone(self.observe(row("./ic.html"), 1))
        self.assertIsNone(self.observe(row(city.ORIGIN + city.DIRECTORY + "ic.html"), 2))

    def test_extension_and_subsequent_reuse_of_notice_url(self):
        first = self.observe(row())
        old = json.loads(first.read_bytes())
        later = row(subject="試験線の都市計画案の縦覧（期間延長）", period="2026年11月13日から2027年1月8日まで")
        update = json.loads(self.observe(later, 1).read_bytes())
        before, after = old["projects"][0], update["projects"][0]
        for key in ("id", "firstObservedAt"):
            self.assertEqual(before[key], after[key])
        self.assertEqual(after["inspectionEndsOn"], "2027-01-08")
        with self.assertRaisesRegex(ProjectReviewRequired, "facts or archive"):
            check_discovery(city.SOURCE_ID, old, update, "www.city.yokohama.lg.jp")
        next_notice = row(period="令和９年1月15日から令和９年1月29日まで")
        new = json.loads(self.observe(next_notice, 37).read_bytes())
        self.assertEqual(new["projects"][0], dict(after, listed=False))
        self.assertEqual(new["projects"][1]["id"], "ic-2027-01-15")
        self.assertEqual(new["projects"][1]["firstObservedAt"], new["observedAt"])
        self.assertEqual(json.loads(first.read_bytes()), old)

    def test_reordering_does_not_append_and_an_unreadable_row_preserves_all_notices(self):
        first = self.observe(row() + row("park.html"))
        self.assertIsNone(self.observe(row("park.html") + row(), 1))
        for other in ("", row() + row(), row() + row("park.html", period="日程変更"),
                      row().replace("<td>", '<td rowspan="2">', 1)):
            with self.subTest(other=other), self.assertRaises(ValueError):
                self.observe(other, 2)
        self.assertEqual(list(first.parent.iterdir()), [first])
        record = json.loads(self.observe(row("park.html"), 3).read_bytes())
        self.assertEqual([entry["listed"] for entry in record["projects"]], [False, True])

    def test_only_explicit_empty_message_can_end_the_last_listing(self):
        first = self.observe(row())
        template = page("")
        empty = (template[:template.index(b"<table>")]
                 + "<p>・現在、縦覧を行っている案件はありません。</p>".encode()
                 + template[template.index(b"</div>"):])
        initial = discovery.collect(city.SOURCE_ID, self.history / "separate", self.raw, START, lambda _: empty)
        self.assertEqual(json.loads(initial.read_bytes())["projects"], [])
        for body in (empty.replace("ありません".encode(), "未確認です".encode()),
                     empty.replace(b"<p>", b'<a href="new.html">new</a><p>'),
                     empty.replace("都市計画案".encode(), "都市計画原案".encode())):
            with self.assertRaises(ValueError):
                city.collect(city.SOURCE_ID, lambda _: body)
        end = discovery.collect(city.SOURCE_ID, self.history, self.raw, START + timedelta(days=30), lambda _: empty)
        validate_inspection(city.SOURCE_ID, end.read_bytes(), end.name)
        original = json.loads(first.read_bytes())["projects"][0]
        self.assertEqual(json.loads(end.read_bytes())["projects"], [dict(original, listed=False)])
        self.assertIsNone(discovery.collect(city.SOURCE_ID, self.history, self.raw,
                                            START + timedelta(days=31), lambda _: empty))

    def test_original_documents_cannot_be_added_by_the_artifact(self):
        folder = self.history / "originals" / city.SOURCE_ID
        folder.mkdir(parents=True)
        with self.assertRaisesRegex(UpdateError, "does not permit"):
            collected_originals(city.SOURCE_ID, self.history, "unexpected", {})

    def test_unparsed_notice_rows_cannot_mark_a_previous_notice_as_removed(self):
        first = self.observe(row())
        good = page(row("new.html"))
        for tail in ("<tfoot>" + row() + "</tfoot></table>",
                     '</table><a href="ic.html">試験線の都市計画案の縦覧</a>',
                     '</table><p>掲載場所を変更しました</p>'):
            body = good.replace(b"</table>", tail.encode())
            with self.subTest(tail=tail), self.assertRaises(ValueError):
                discovery.collect(city.SOURCE_ID, self.history, self.raw, START + timedelta(days=1), lambda _: body)
        self.assertEqual(list(first.parent.iterdir()), [first])

    def test_invalid_interval_link_contact_or_missing_table(self):
        valid = page(row())
        bad = [valid.replace(part.encode(), b"?") for part in
               ("<h1>", "<caption>", "縦覧期間", "houteijyuurann.html")]
        bad.extend([valid.partition(b"</main>")[0], valid.replace(b"</table>", b"</table><table></table>")])
        bad += [page(row(link)) for link in ("../outside.html", "index.html", "houteijyuurann.html",
                "https://other.example/plan.html", "ic.pdf", "ic.html?ref=1", "ic.html#fragment", "")]
        bad += [page(row(period=period)) for period in ("令和8年2月29日から令和8年3月2日まで",
                "令和8年12月29日から令和8年12月28日まで", PERIOD.replace("金曜日", "木曜日"))]
        bad += [page(row(subject=subject)) for subject in
                ("詳細", "都市計画案の縦覧 ０４５－０００－００００", "都市計画案 user@example.org", "都市計画案 代表者氏名")]
        for i, body in enumerate(bad):
            with self.subTest(i=i), self.assertRaises(ValueError):
                city.collect(city.SOURCE_ID, lambda url: body)

    def test_candidate_validation_also_applies_before_using_pending_project_links(self):
        path = self.observe(row())
        raw = path.read_bytes()
        original = json.loads(raw)
        invalid = [raw.replace(b'"id":', b'"id": "ignored", "id":')]
        for change in ({"trackUrl": city.SOURCE_URL}, {"detail": {}}, {"noticeUrl": "https://example.org"},
                       {"id": "unexpected"}, {"inspectionEndsOn": "2026-02-30"}, {"listed": False},
                       {"title": TITLE + " 045-000-0000"}, {"firstObservedAt": "2029-04-01T00:00:00Z"}):
            item = copy.deepcopy(original)
            item["projects"][0].update(change)
            invalid.append(serialized(item))
        for change in ({"originals": [{}]}, {"pdfFingerprints": {"test": {}}}, {"areaCodes": ["14101"]},
                       {"projects": original["projects"] * 2}, {"source": "yokohama-eia"}, {"schemaVersion": True}):
            invalid.append(serialized(dict(original, **change)))
        for i, payload in enumerate(invalid):
            with self.subTest(i=i), self.assertRaisesRegex(ValueError, "Yokohama"):
                validate_inspection(city.SOURCE_ID, payload, path.name)
        path.write_bytes(invalid[1])
        get = Mock()
        with self.assertRaisesRegex(ValueError, "Yokohama"):
            discovery.collect(city.SOURCE_ID, self.history, self.raw, START + timedelta(days=1), get)
        get.assert_not_called()
