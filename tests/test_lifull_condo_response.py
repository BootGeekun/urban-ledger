"""Exercise the LIFULL collector with invented prices, including a revision and a withdrawal."""

from contextlib import chdir
from copy import deepcopy
from datetime import date
from email.message import Message
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from zipfile import ZipFile, ZipInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import lifull_workbook as work
import publish_lifull_condo_response as publish
from source_registry import LIFULL, SOURCES
from source_update_errors import LocalUpdateError, ManualReview, RetrySource
from source_update_pr import Review, UpdateError, git, validate_paths
import statistics_update_policy as policy
import update_lifull_condo_response as collect


URL = "https://lifull.com/news/12345/"
STORAGE = "https://storage.pardot.com/229832/testVersionTwo/marketreport_monthly.xlsx"
MANIFEST = publish.RAW / "manifest.json"
CURRENT = publish.PUBLISHED / "current.json"
THROUGH = "2026-11"
TAG = '"testTag"'
NOTICE = "".join(collect.DEFINITIONS)


def cell(row, column, value):
    ref = f"{column}{row}"
    if isinstance(value, str):
        return f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>'
    if value is None:
        return f'<c r="{ref}"/>'
    return f'<c r="{ref}"><v>{value}</v></c>'


def row(number, values):
    cells = "".join(cell(number, column, v) for column, v in zip("ABCDEFGHIJ", values, strict=True))
    return f'<row r="{number}">{cells}</row>'


def workbook(through=THROUGH, *, change=lambda x: x, listings=lambda x: x, aggregation="平均", copied=False):
    dates = [(date.fromisoformat(d + "-01") - date(1899, 12, 30)).days + 0.25 for d in work.months(through)]
    main, office, package = (ns[1:-1] for ns in (work.MAIN_NS, work.OFFICE_NS, work.PACKAGE_NS))
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        def part(name, text):
            # Use the fixed ZipInfo timestamp so two fetches have the same hash.
            archive.writestr(ZipInfo(name), text)

        sheets, rels, links = [], [], []
        part("xl/sharedStrings.xml", f'<sst xmlns="{main}"/>')
        for segment in ("ファミリー", "シングル"):
            for side in ("掲載", "反響"):
                for metric in ("価格", "専有面積", "築年数"):
                    name = f"{side}{metric}_マンション{segment}"
                    sheet = len(sheets) + 1
                    sheets.append(f'<sheet name="{name}" r:id="rId{sheet}"/>')
                    path = f"worksheets/sheet{sheet}.xml"
                    rels.append(f'<Relationship Id="rId{sheet}" Target="{path}" Type="{office}/worksheet"/>')
                    links.append(f'<hyperlink display="{side}物件{aggregation}{metric}" '
                                 f'location="&apos;{name}&apos;!A1"/>')
                    rows = [row(1, ["都道府県", "エリア1", "エリア2", "エリア3", *dates])]
                    for n, (code, area) in enumerate(work.AREAS.items(), 2):
                        is_city = len(code) == 5
                        place = [work.PARENTS[code[:2]], None if is_city else "全域", area if is_city else None, None]
                        values = {"価格": (2000, 2100 if segment == "ファミリー" else 1800),
                                  "専有面積": (70, 67.5), "築年数": (20, 22)}[metric]
                        series = [values[side == "反響"]] * 6
                        if not copied and code == "14" and metric == "築年数":
                            series = [value + int(day) / 100_000 for value, day in zip(series, dates, strict=True)]
                        rows.append(row(n, place + series))
                    xml = f'<worksheet xmlns="{main}"><sheetData>{"".join(rows)}</sheetData></worksheet>'
                    part("xl/" + path, {1: listings, 4: change}.get(sheet, lambda x: x)(xml))
        sheets.append('<sheet name="目次" r:id="rId13"/>')
        rels.append(f'<Relationship Id="rId13" Target="worksheets/sheet13.xml" Type="{office}/worksheet"/>')
        part("xl/worksheets/sheet13.xml", f'<worksheet xmlns="{main}"><hyperlinks>{"".join(links)}</hyperlinks>'
             '</worksheet>')
        part("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{package}">{"".join(rels)}</Relationships>')
        part("xl/workbook.xml", f'<workbook xmlns="{main}" xmlns:r="{office}">'
             f'<sheets>{"".join(sheets)}</sheets></workbook>')
    return output.getvalue()


def pages(through=THROUGH, url=URL):
    year, month = map(int, through.split("-"))
    title = f"【中古価格動向】新しい月報（LIFULL HOME’S マーケットレポート {year}年{month}月）"
    announcement = date(year + month // 12, month % 12 + 1, 12)
    words = "".join(f"<p>{line}</p>" for line in (collect.TARGET, *collect.LAYOUTS))
    listing = f'<a href="{url}">{title}</a>'
    article = (f'<h1>{title}</h1><p class="day">{announcement:%Y.%m.%d}</p>'
               f'<p>{collect.NOTICE_START}</p>{NOTICE}<a href="{publish.ALIAS}">{publish.ALIAS}</a>'
               f'<p>{collect.NOTICE_END}</p>{words}')
    return listing.encode(), article.encode()


def source(through=THROUGH, *, change=lambda x: x, body=None, storage=STORAGE):
    url = URL if through == THROUGH else URL.replace("12345", "12346")
    listing, article = pages(through, url)
    values = {publish.NEWS: (listing, None), url: (article, None), publish.ALIAS: (storage, None),
              storage: (body if body is not None else workbook(through, change=change), TAG)}
    return Mock(side_effect=lambda url, etag=None: values[url])


def latest_response(value):
    return lambda xml: xml.replace(cell(2, "J", 2100), cell(2, "J", value))


class WorkbookTests(unittest.TestCase):
    def test_price_gap_and_quarterly_change_are_not_discount_rates(self):
        result = work.extract(workbook(change=latest_response(1800)), THROUGH)["areas"]
        self.assertEqual(len(result), 18)
        self.assertNotIn("27140", result)  # No "outside Osaka" assigned to Sakai.
        self.assertEqual(result["28100"]["single"]["rows"][-1]["gapPct"], -10)
        kobe = result["28100"]["family"]
        self.assertEqual(kobe["rows"][-1]["gapPct"], 5)
        self.assertEqual((kobe["sizeGapM2"], kobe["ageGapYears"]), (-2.5, 2))
        family = result["11"]["family"]
        self.assertEqual(family["rows"][-1], {"month": THROUGH, "gapPct": -10})
        self.assertEqual(family["listingChangePct"], 0)
        self.assertEqual(family["responseChangePct"], -4.76)

    def test_an_absent_month_does_not_count_as_zero(self):
        result = work.extract(workbook(change=latest_response(None)), THROUGH)["areas"]
        family = result["11"]["family"]
        self.assertIsNone(family["rows"][-1]["gapPct"])
        self.assertIsNone(family["responseChangePct"])
        self.assertEqual(family["listingChangePct"], 0)

    def test_rejects_wrong_source_or_worksheet_layout(self):
        changes = (
            ("神戸市", "神戸市以外"), ("兵庫県", "大阪府"), ("エリア1", "市区町村"),
            ('r="J2"', 'r="I2"'), ('<row r="2">', '<row r="2" hidden="1">'),
            ("<v>2100</v>", "<v>0</v>"), ("<v>2100</v>", ""), ("<v>2100", "<f>1</f><v>2100"),
            ("<sheetData>", '<cols><col hidden="1"/></cols><sheetData>'),
            ('<t>千葉県</t>', '<t>埼玉県</t>'), ("<worksheet ", "<!DOCTYPE ignored><worksheet "),
        )
        for a, b in changes:
            with self.subTest(source=a), self.assertRaises(ValueError):
                work.extract(workbook(change=lambda x: x.replace(a, b)), THROUGH)
        for body in (workbook("2026-10"), workbook(aggregation="中央値"), b"PK\x03\x04badZip", b"<html>No access</html>"):
            with self.assertRaises(ValueError):
                work.extract(body, THROUGH)


class FixturePages(unittest.TestCase):
    def setUp(self):
        # Pin the same boundary around synthetic notice text as in the live source.
        self.enterContext(patch.object(collect, "NOTICE_HASH", sha256(NOTICE.encode()).hexdigest()))
        self.enterContext(patch.object(publish, "today_jst", return_value=date(2027, 3, 1)))


class SourceTests(FixturePages):
    def test_uses_the_latest_month_and_checks_layouts_and_free_publication(self):
        listing, article = pages()
        self.assertEqual(collect.latest(pages("2026-10")[0] + listing), (THROUGH, URL))
        self.assertEqual(collect.announcement(article, THROUGH), "2026-12-12")
        for target in (URL.replace("lifull.com", "other.example"), URL + "?url=unknown"):
            with self.assertRaises(ValueError):
                collect.latest(listing.replace(URL.encode(), target.encode()))
        with self.assertRaises(ValueError):
            collect.latest(listing + listing.replace(b"12345", b"12346"))
        for old, new in ((publish.ALIAS, "https://unknown.invalid/marketreport_monthly.xlsx"),
                         ("無料", "有料"), ("1LDK、2K", "1LDK、2K、2DK"), ("ダウンロード", "転載禁止"),
                         ("中古区分マンション", "中古区分マンション（駅徒歩5分以内）"),
                         ("ユーザー", "登録業者"), ("中古価格動向", "賃貸価格動向")):
            with self.subTest(text=new), self.assertRaises(ValueError):
                collect.announcement(article.replace(old.encode(), new.encode()), THROUGH)

    def test_hold_new_conditions_even_when_the_download_stays_free(self):
        _, original = pages()
        related = original + '<ul class="relatedNews"><li>申請に不可欠な情報</li></ul>'.encode()
        self.assertEqual(collect.announcement(related, THROUGH), "2026-12-12")
        for text in ("自動取得不可", "再利用は個人の閲覧に限ります", "営業目的での集計・加工は事前に申請してください"):
            with self.subTest(note=text), self.assertRaises(ValueError):
                collect.announcement(original + text.encode(), THROUGH)
        for tag in (b"<a ", b"</a>"):
            modified = original.replace(tag, "掲載前にお問い合わせください".encode() + tag)
            with self.assertRaises(ValueError):
                collect.announcement(modified, THROUGH)

    def test_multiple_months_in_one_title_are_ambiguous(self):
        listing, article = pages()
        extra = "（LIFULL HOME'Sマーケットレポート2026年10月）".encode()
        with self.assertRaises(ValueError):
            collect.latest(listing.replace(b"</a>", extra + b"</a>"))
        with self.assertRaises(ValueError):
            collect.announcement(article.replace(b"</h1>", extra + b"</h1>"), THROUGH)
        with self.assertRaises(ValueError):
            collect.announcement(article.replace(b"</h1>", b"</h1>" + extra), THROUGH)

    def test_only_the_official_alias_can_redirect_once_to_the_expected_storage(self):
        def error(url, locations, code=302):
            headers = Message()
            for loc in locations:
                headers.add_header("Location", loc)
            return HTTPError(url, code, "fixture", headers, BytesIO())

        with patch.object(collect, "build_opener") as opener:
            do_open = opener.return_value.open
            with self.assertRaises(ValueError):
                collect.fetch("https://storage.pardot.com/other/file.xlsx")
            do_open.assert_not_called()
            do_open.side_effect = error(publish.ALIAS, [STORAGE])
            self.assertEqual(collect.fetch(publish.ALIAS), (STORAGE, None))
            for targets in ([], [STORAGE, STORAGE], [STORAGE + "?x"], [STORAGE.replace("229832", "222222")]):
                do_open.side_effect = error(publish.ALIAS, targets)
                with self.assertRaises(ValueError):
                    collect.fetch(publish.ALIAS)
            do_open.side_effect = error(STORAGE, [STORAGE])
            with self.assertRaises(HTTPError):
                collect.fetch(STORAGE)
            do_open.side_effect = error(STORAGE, [], code=304)
            self.assertEqual(collect.fetch(STORAGE, TAG), (None, TAG))
            self.assertEqual(do_open.call_args[0][0].get_header("If-none-match"), TAG)

    def test_source_failure_is_distinct_from_an_unchanged_release(self):
        fetch = source(body=b"no file")
        with self.assertRaises(ManualReview):
            collect.observe(None, fetch, bootstrap=True)
        with self.assertRaises(RetrySource):
            collect.observe(None, Mock(side_effect=TimeoutError), bootstrap=True)
        for invalid in (None, [], {}, {"withdrawn": True}):
            with self.assertRaises(ValueError):
                collect.observe(invalid, fetch)

    def test_duplicating_a_whole_month_under_a_new_label_is_held(self):
        with self.assertRaisesRegex(ManualReview, "exactly duplicates"):
            collect.observe(None, source(body=workbook(copied=True)), bootstrap=True)


class LedgerTests(FixturePages):
    def setUp(self):
        super().setUp()
        self.repo = Path(self.enterContext(TemporaryDirectory())).resolve()
        _, self.files = collect.observe(None, source(), bootstrap=True)
        publish.write(self.repo, self.files)
        self.prior = json.loads(self.files[MANIFEST])
        self.entry = self.prior["editions"][-1]
        self.observation = json.loads(self.files[publish.observation_path(self.entry)])

    def test_registered_derived_release_is_reproducible_without_the_excel(self):
        self.assertEqual(SOURCES[LIFULL].interval_hours, 157)
        self.assertTrue(SOURCES[LIFULL].scheduled and SOURCES[LIFULL].offline)
        self.assertEqual(len(self.files), 21)
        self.assertTrue(all(p.suffix == ".json" for p in self.files))
        index = json.loads(self.files[CURRENT])
        self.assertEqual(set(index["areas"]), set(work.AREAS))
        self.assertEqual(index["through"], THROUGH)
        self.assertFalse(index["withdrawn"])
        for code, meta in index["areas"].items():
            body = self.files[publish.PUBLISHED / meta["path"]]
            data = json.loads(body)
            self.assertEqual(meta["sha256"], sha256(body).hexdigest())
            self.assertEqual((data["code"], data["name"]), (code, meta["name"]))
            self.assertEqual(data["credit"], publish.CREDIT)
            self.assertEqual(data["sourceUrl"], URL)
            self.assertEqual(data["sourceSha256"], self.entry["sourceSha256"])
            self.assertEqual(set(data["segments"]["family"]),
                             {"rows", "listingChangePct", "responseChangePct", "ageGapYears", "sizeGapM2"})
            self.assertEqual(set(data["segments"]["single"]["rows"][0]), {"month", "gapPct"})
        collect.verify(self.repo)
        (self.repo / CURRENT).write_text("{}", encoding="utf-8")
        with self.assertRaises(LocalUpdateError):
            collect.verify(self.repo)
        (self.repo / publish.RAW / "original.xlsx").write_bytes(b"forbidden")
        with self.assertRaises(ValueError):
            publish.rebuild(self.repo)

    def test_revalidation_and_no_network_after_withdrawal(self):
        fetch = source()
        plan, files = collect.observe(self.prior, fetch)
        self.assertEqual(plan, {"changed": False, "revision": publish.digest(self.prior)})
        self.assertEqual(fetch.call_args[0], (STORAGE, TAG))
        self.assertIsNone(files)
        cached = source()
        def not_modified(url, etag=None):
            return (None, TAG) if url == STORAGE else cached(url, etag)
        self.assertEqual((plan, None), collect.observe(self.prior, not_modified))
        moved = source(storage=STORAGE.replace("VersionTwo", "VersionThree"))
        self.assertEqual((plan, None), collect.observe(self.prior, moved))
        self.assertIsNone(moved.call_args[0][1])
        self.prior["withdrawn"] = True
        stopped = Mock()
        plan, files = collect.observe(self.prior, stopped)
        self.assertFalse(plan["changed"])
        self.assertTrue(plan["withdrawn"])
        self.assertIsNone(files)
        stopped.assert_not_called()
        withdrawn = publish.release(self.prior, self.observation)
        self.assertEqual(list(withdrawn), ["current.json"])
        index = json.loads(withdrawn["current.json"])
        self.assertTrue(index["withdrawn"])
        self.assertEqual(index["areas"], {})
        self.assertEqual(index["credit"], publish.CREDIT)

    def test_revisions_cannot_displace_or_overwrite_the_original(self):
        _, files = collect.observe(self.prior, source(change=latest_response(2150)))
        revised = json.loads(files[MANIFEST])
        self.assertEqual(revised["editions"][:-1], self.prior["editions"])
        self.assertNotIn(publish.observation_path(self.entry), files)
        with self.assertRaises(ManualReview):
            collect.observe(revised, source())
        with self.assertRaises(ManualReview):
            collect.observe(self.prior, source("2026-10"))
        with self.assertRaises(RetrySource):
            collect.observe(self.prior, source("2026-12", body=workbook(THROUGH)))
        with self.assertRaises(LocalUpdateError):
            collect.observe(self.prior, source(), bootstrap=True)

    def test_ledger_rejects_rewritten_hashes_and_missing_data_disguised_as_zero(self):
        modified = deepcopy(self.observation)
        modified["areas"]["28100"]["family"]["rows"][0]["gapPct"] = None
        with self.assertRaises(ValueError):
            publish.release(self.prior, modified)
        self.entry["observationSha256"] = publish.digest(modified)
        with self.assertRaisesRegex(ValueError, "Missing"):
            publish.release(self.prior, modified)
        self.entry["storageUrl"] = "https://unapproved.example/fake"
        with self.assertRaises(ValueError):
            publish.validate(self.prior)

    def test_shared_workbook_can_roll_over_before_the_resale_article(self):
        with self.assertRaises(RetrySource):
            collect.observe(self.prior, source(body=workbook("2026-12")))
        with self.assertRaises(ManualReview):
            collect.observe(self.prior, source(body=workbook("2027-01")))

    def test_future_release_is_rejected_before_download_and_at_admission(self):
        fetch = source("2026-12")
        _, proposed = collect.observe(self.prior, fetch)
        fetch.reset_mock()
        with patch.object(publish, "today_jst", return_value=date(2027, 1, 11)):
            with self.assertRaises(ManualReview):
                collect.observe(self.prior, fetch)
            self.assertEqual(fetch.call_count, 2)
            with self.assertRaises(ValueError):
                publish.validate(json.loads(proposed[MANIFEST]))
        with patch.object(publish, "today_jst", return_value=date(2027, 1, 12)):
            self.assertTrue(collect.observe(self.prior, fetch)[0]["changed"])

    def test_equally_revised_prices_have_same_gap_but_change_the_input_hash(self):
        altered = workbook("2026-12",
                           listings=lambda xml: xml.replace(cell(2, "E", 2000), cell(2, "E", 2400)),
                           change=lambda xml: xml.replace(cell(2, "E", 2100), cell(2, "E", 2520)))
        _, proposed = collect.observe(self.prior, source("2026-12", body=altered))
        latest = json.loads(proposed[MANIFEST])["editions"][-1]
        updated = json.loads(proposed[publish.observation_path(latest)])
        previous = self.observation["areas"]["11"]["family"]
        current = updated["areas"]["11"]["family"]
        self.assertEqual(previous["rows"][1:], current["rows"][:-1])
        self.assertNotEqual(previous["responseChangePct"], current["responseChangePct"])
        self.assertNotEqual(self.observation["monthSha256"]["2026-07"], updated["monthSha256"]["2026-07"])
        changes = {str(path): "M" if path in self.files else "A" for path in proposed}
        def lookup(commit, path):
            return json.loads((self.files if commit == "old" else proposed)[Path(path)])
        with patch.object(policy, "read_json", lookup), self.assertRaisesRegex(policy.ManualReview, "inputs"):
            policy.check_lifull("old", "new", changes)

    def test_inconsistent_retrieval_between_check_and_prepare_is_retryable(self):
        plan, _ = collect.observe(self.prior, source("2026-12"))
        with self.assertRaises(RetrySource):
            collect.prepare(self.repo, self.repo / "stage", plan, get=source("2026-12", change=latest_response(2199)))
        self.assertFalse((self.repo / "stage").exists())

    def local_proposal(self):
        # A disposable local Git fixture, never the checkout running this test.
        tmp = self.enterContext(TemporaryDirectory())
        self.enterContext(chdir(self.repo))
        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "fixture@example.invalid")
        git("add", ".")
        git("commit", "-qm", "initial test fixture")
        base = git("rev-parse", "HEAD").decode().strip()
        patch_path = Path(tmp).resolve() / "proposal.patch"
        get = source("2026-12", change=latest_response(2200))
        plan, _ = collect.observe(self.prior, get)
        collect.make_patch(self.repo, plan, patch_path, prepare_source=collect.prepare, get=get)
        self.assertFalse(git("status", "--porcelain"))
        return base, patch_path, plan

    def test_routine_month_builds_a_scoped_patch_and_passes_existing_admission(self):
        base, patch_path, _ = self.local_proposal()
        git("apply", "--index", str(patch_path))
        collect.verify(self.repo)
        head = git("write-tree").decode().strip()
        policy.check_statistics(LIFULL, base, head)
        self.assertEqual(len(validate_paths(LIFULL, base, head)), 21)
        self.assertEqual(len(publish.read_json(MANIFEST)["editions"]), 2)
        for forbidden in (publish.observation_path(self.entry), publish.PUBLISHED / "areas/27140.json",
                          publish.RAW / "original.xlsx"):
            forbidden.write_bytes(b"unapproved")
            git("add", str(forbidden))
            with self.assertRaises(UpdateError):
                validate_paths(LIFULL, head, git("write-tree").decode().strip())
            git("read-tree", head)

    def offline_review(self, revision):
        with patch.dict(os.environ, {"GITHUB_REPOSITORY": "owner/fixture", "BASE_BRANCH": "main"}):
            review = Review(LIFULL, revision)
        review.open_pr = Mock(return_value=None)
        review.branch_tip = Mock(return_value=None)
        review.held_review = Mock(return_value=None)
        review.verify_base = Mock()
        review.remote_git = Mock()
        review.api = Mock()
        return review

    def test_submission_checks_the_patched_manifest_against_the_selected_revision(self):
        base, patch_path, plan = self.local_proposal()
        other, _ = collect.observe(self.prior, source("2026-12", change=latest_response(2250)))
        self.assertNotEqual(plan["revision"], other["revision"])
        review = self.offline_review(other["revision"])
        with self.assertRaisesRegex(UpdateError, "checked manifest revision"):
            review.publish(base, patch_path)
        review.remote_git.assert_not_called()
        review.api.assert_not_called()

    def test_matching_manifest_allows_one_pr_describing_the_retained_indicators(self):
        base, patch_path, plan = self.local_proposal()
        review = self.offline_review(plan["revision"])

        def record_tip(action, *args):
            self.assertEqual(action, "push")
            tip = args[-1].split(":")[0]
            review.branch_tip.return_value = tip
            review.api.return_value = {"head": {"sha": tip}, "html_url": "https://example.invalid/2"}

        with patch("source_update_pr.report"):
            review.remote_git.side_effect = record_tip
            review.publish(base, patch_path)
        review.api.assert_called_once()
        summary = next(s for s in review.api.call_args.args if s.startswith("body="))
        self.assertIn("派生指標と原本ハッシュ", summary)
        self.assertIn("Excel原本や価格一覧は保存しません", summary)
        self.assertNotIn("公式統計の原本", summary)
        self.assertNotIn("原本・加工値", summary)

    def test_same_month_corrections_gaps_and_revised_history_need_review(self):
        for month, change, reason in (
                (THROUGH, latest_response(2101), "one month"),
                ("2027-01", latest_response(2101), "one month"),
                ("2026-12", latest_response(None), "Missing"),
                ("2026-12", latest_response(5100), "Large"),
                ("2026-12", lambda x: x.replace(cell(2, "I", 2100), cell(2, "I", 2101)), "revised")):
            with self.subTest(month=month, reason=reason):
                _, proposed = collect.observe(self.prior, source(month, change=change))
                changes = {str(path): "M" if path in self.files else "A" for path in proposed}
                def lookup(commit, path):
                    return json.loads((self.files if commit == "old" else proposed)[Path(path)])
                with patch.object(policy, "read_json", lookup), self.assertRaisesRegex(policy.ManualReview, reason):
                    policy.check_lifull("old", "new", changes)
