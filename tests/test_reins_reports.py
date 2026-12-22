"""Reproducible checks for the additional statistical reports. No live network."""
from contextlib import chdir
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_reins_reports as publish
from regional_reins_pdf import EAST, EAST_INDEX, WEST_PREFIX
from reins_report_activity import CONTRACTS, TYPES, activity_grid
from reins_report_annual import book_locations, checked_houses
from reins_report_archive import parts, subrows
from reins_report_chubu import price_trend
from reins_report_kinki import age_years, monthly_kinki
from reins_report_market import price_columns
from reins_report_pdf_year import AGE, breakdown
import reins_report_sources as sources
from reins_report_sources import Document
from reins_report_topics import registration_days
from reins_report_values import (LOCATION_FIELDS, bands, location, number, prices,
                                 series, validate_series)
from source_registry import REINS_REPORTS, SOURCES
from source_update_errors import ManualReview, RetrySource
from source_update_pr import patch_tree, validate_paths, UpdateError
from statistics_update_policy import check_statistics, git, ManualReview as PolicyReview
import update_reins_reports as update


WEST = "reins-detail-west"


def west_docs(month="2026-01"):
    return {ref: Document(ref, month, WEST_PREFIX + "uploads/2026/02/" + stem + month.replace("-", "") + ".pdf")
            for ref, stem in (("W01", "ken"), ("W02", "summary"), ("W06", "property"))}


def miniature(doc, body):
    return [series("summary", "period stage count priceManYen", [[doc.period, "contract", 8, len(body)]])]


def initial():
    with patch.object(publish, "indicators", miniature):
        return [publish.extract(WEST, doc, doc.slot.encode(), '"known"') for doc in west_docs().values()]


class Discovery(unittest.TestCase):
    def test_all_eight_jobs_scheduled_and_attributed(self):
        self.assertEqual(set(REINS_REPORTS), sources.GROUPS.keys())
        self.assertEqual({ref for ids in sources.GROUPS.values() for ref in ids}, sources.TITLES.keys())
        self.assertEqual(sum(len(sources.slots(s)) for s in REINS_REPORTS), 90)
        for source in REINS_REPORTS:
            self.assertTrue(SOURCES[source].scheduled)
            self.assertEqual(SOURCES[source].interval_hours, 157 if "-detail-" in source else 336)
            current = publish.latest(source, publish.retained(publish.ROOT, source))
            for item in current.values():
                doc = publish.checked_document(source, item)
                meta = publish.header(source, doc)
                self.assertIn("機構", meta["credit"])
                self.assertIn("加工", meta["editing"])
                self.assertTrue(meta["sourceUrl"].startswith("https://"))
                self.assertIn(sources.TITLES[doc.ref], meta["credit"])

    def test_discover_west_rejects_incomplete_or_offsite(self):
        docs = west_docs()
        urls = [sources.WEST_INDEX, sources.WEST_SITE + "summary/", sources.WEST_SITE + "property/"]
        pages = {u: f'<a href="{doc.url}">2026年1月</a>'.encode() for u, doc in zip(urls, docs.values())}
        self.assertEqual(sources.discover(WEST, pages.__getitem__), docs)
        for page in (b"", b'<a href="https://example.invalid/a.pdf">2026&#24180;1&#26376;</a>'):
            pages[urls[1]] = page
            with self.assertRaises(ValueError):
                sources.discover(WEST, pages.__getitem__)

    def test_east_edition_and_publication_month_differ(self):
        self.assertTrue(Document("E08", "2025-12", EAST + "/pdf/trend/rt/rt_202601_2.pdf").valid())
        self.assertTrue(Document("E10", "2025", EAST + "/pdf/trend/rt/rt_202605.pdf").valid())
        self.assertFalse(Document("E10", "2026", EAST + "/pdf/trend/rt/rt_202605.pdf").valid())
        self.assertFalse(Document("E04", "2026-04", EAST + "/sf_202601-03.pdf").valid())
        self.assertFalse(Document("E04", "2026-03", EAST + "/sf_202601-03.pdf?offset=1").valid())
        self.assertTrue(Document("E05", "2018", EAST_INDEX + "2018.html").valid())
        self.assertFalse(Document("E05", "2025", EAST_INDEX + "2025.html").valid())

    def test_west_archive_requires_all_23_tables(self):
        partial = '<a href="report.pdf">2025年度版</a><a href="a.pdf">2025年</a>'.encode()
        with self.assertRaises(RetrySource):
            list(sources.west_reports(False, lambda url: partial))

    def test_chubu_fixed_urls_only_latest_issue_number(self):
        url = sources.CHUBU_TABLES["C01-aichi1"]
        self.assertTrue(Document("C01-aichi1", "2026-01", url).valid())
        self.assertFalse(Document("C01-aichi1", "2026-13", url).valid())
        self.assertFalse(Document("C01-aichi1", "2026-01", url.replace("aichi", "gifu")).valid())
        n = sources.number_at("2026-01", "2009-11")
        self.assertTrue(Document("C03", "2026-01", sources.chubu.ORIGIN + f"/mw{n}.pdf").valid())
        self.assertFalse(Document("C03", "2026-02", sources.chubu.ORIGIN + f"/mw{n}.pdf").valid())

    def test_ambiguous_links_do_not_choose_a_revision(self):
        doc = west_docs()["W01"]
        correction = Document("W01", doc.period, doc.url.replace(".pdf", "-1.pdf"))
        with self.assertRaises(ValueError):
            sources.latest([doc, correction])
        self.assertEqual(sources.latest([west_docs("2026-02")["W01"], doc])["W01"].period, "2026-02")

    def test_historical_editions_require_citations_for_all_ten_tables(self):
        source = "reins-periodic-east"
        entries = publish.retained(publish.ROOT, source)
        archived = [x for x in entries if "parts" in x]
        self.assertEqual([x["period"] for x in archived], ["2016", "2017", "2018", "2019"])
        damaged = deepcopy(archived[0])
        damaged["parts"].pop()
        with self.assertRaises(ValueError):
            publish.checked_document(source, damaged)
        damaged = deepcopy(archived[0])
        damaged["parts"][2]["url"] = "https://example.org/report.pdf"
        damaged["sha256"] = publish.digest(publish.json_bytes(damaged["parts"]))
        with self.assertRaises(ValueError):
            publish.checked_document(source, damaged)


class Facts(unittest.TestCase):
    def test_twelve_columns_and_missing_change_rates(self):
        row = price_columns("condo", "16 -2 51.7 1.1 -2.4 3,000 0.5 0.9 58.1 0.9 -1.3 23.2".split())
        self.assertEqual(row[:6], [16, 3000, 51.7, None, 58.1, 23.2])
        self.assertEqual(row[6:], [-2, 1.1, -2.4, 0.5, 0.9, 0.9, -1.3])
        row = price_columns("condo", "5 40 2800 70 15".split())
        self.assertEqual(row, [5, 2800, 40, None, 70, 15] + [None] * 7)
        with self.assertRaises(ValueError):
            price_columns("land", "2 18 2200".split())

    def test_suppression_is_never_a_zero_price(self):
        self.assertEqual(prices(0, price=10), [0, None, None, None, None, None])
        self.assertEqual(price_columns("house", ["1", "0", "-", "-"])[1:6], [None] * 5)
        row = location(23, "阪和線", "鳳", "house", 1, [2500, 90, 105, 18])
        self.assertEqual(row[5:], [None] * 5)
        row[5] = 2500
        with self.assertRaises(ValueError):
            validate_series([series("stationSales", LOCATION_FIELDS, [row])])

    def test_kinki_year_month_and_sheet_roster(self):
        self.assertEqual(age_years(22.11), 22.92)
        self.assertEqual(age_years("22.06"), 22.5)
        self.assertIsNone(age_years("-"))
        with self.assertRaises(ValueError):
            age_years("22.12")
        with patch("reins_report_kinki.xlsx_sheets", return_value=[("P2", []), ("P2", [])]):
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                monthly_kinki("2026-01", b"test")

    def test_age_bands_retain_prices_but_do_not_fill_one_sale(self):
        metrics = {"price": [3200]*9, "unit": [50]*9, "floor": [64]*9}
        rows = list(breakdown(12, "西日本", "condo", "contract", [1, 3] + [0]*6 + [4], AGE, "calendar", metrics))
        self.assertEqual(rows[0][-6:], [25, None, None, None, None, None])
        self.assertEqual(rows[1][-6:], [75, 3200, 50, None, 64, None])
        with self.assertRaises(ValueError):
            list(breakdown(12, "西日本", "condo", "contract", [3]*9, AGE, "calendar", metrics))
        with self.assertRaises(ValueError):
            bands("2025-12", "兵庫県", "condo", "contract", (500, None), [2, 3, 4])

    def test_unreconciled_houses_only_held_for_that_station(self):
        rows = [location(30, "A", "甲", "houseAll", 4, [2500, 100, 110, 13]),
                location(31, "A", "甲", "house", 1, []),
                location(29, "A", "甲", "condo", 3, [30, 1500, 50, 18]),
                location(30, "B", "甲", "houseAll", 1, []),
                location(31, "B", "甲", "newHouse", 1, [])]
        ready, held = checked_houses("stationSales", rows, True)
        self.assertFalse(ready["hold"])
        self.assertEqual(ready["rows"], rows[2:])
        self.assertTrue(held["hold"])
        self.assertEqual(held["rows"], rows[:2])
        with self.assertRaises(ValueError):
            checked_houses("municipalitySales", rows, False)

    def test_unknown_line_is_local_to_the_row(self):
        rows = [["", "表23中古マンションの沿線・駅別成約状況[2025年度]", "", "", ""],
                ["", "沿線名", "駅名", "件数", "価格"],
                ["", "A線", "甲", 1], ["", 0.0, "乙", 1], ["", "", "丙", 1]]
        rows.extend(["", "B線", f"駅{i}", 1] for i in range(300))
        actual = book_locations(rows, "2025", False, 23)
        self.assertEqual([r[1:3] for r in actual[:3]], [
            ["A線", "甲"], ["原表0（未特定）", "乙"], ["A線", "丙"]])

    def test_detached_house_columns_in_early_pdfs(self):
        for pos, kind in ((25, "house"), (76, "newHouse")):
            _, values, start = parts("駅".ljust(pos) + "1")
            self.assertEqual(list(subrows("house", values, start)), [(kind, ["1"])])
        self.assertEqual(list(subrows("house", ["1", "1"], 25)), [("house", ["1"]), ("newHouse", ["1"])])
        with self.assertRaises(ValueError):
            list(subrows("house", ["1"], 52))

    def test_chubu_checks_thirteen_months_and_scope(self):
        doc = Document("C01-aichi1", "2026-01", sources.CHUBU_TABLES["C01-aichi1"])
        heading = "中古マンション(愛知県)成約・在庫価格推移\n成約物件 在庫物件 平均価格 平均面積\n"
        months = [f"25年 {i}月" for i in range(1, 13)] + ["26年 1月"]
        body = heading + "\n".join(m + " 23 50 3,500 70 44 60 4,200 70" for m in months)
        rows = price_trend(doc, body)[0]["rows"]
        self.assertEqual(rows[-2][3:7], ["contract", 23, 3500, 50])
        self.assertEqual(rows[-1][3:7], ["inventory", 44, 4200, 60])
        with self.assertRaises(RetrySource):
            price_trend(Document(doc.slot, "2026-02", doc.url), body)
        with self.assertRaises(ValueError):
            price_trend(doc, body.replace("25年 4月", "25年 5月"))

    def test_registration_to_contract_is_separate_by_calendar(self):
        for fiscal in (False, True):
            suffix = "年度" if fiscal else "年"
            slot = "E06-fy" if fiscal else "E06-cal"
            doc = Document(slot, "2025", EAST + sources.east_annual_summary(2025, fiscal)[0])
            self.assertTrue(doc.valid())
            self.assertEqual(publish.credit(doc)["basis"], "fiscalYear" if fiscal else "year")
            lines = [f"首都圏不動産流通市場の動向(2025{suffix})", "■登録から成約に至る日数",
                     "中古マンション 中古戸建住宅 新築戸建住宅 土地", suffix, "(日) 前年比(%) " * 4]
            lines.extend(f"{y} 82.5 -3.3 100.9 3.7 103.4 -0.5 89.8 0.4" for y in range(2015, 2026))
            report = "\n".join(lines)
            rows = registration_days(doc, report)[0]["rows"]
            self.assertEqual(len(rows), 44)
            self.assertEqual(rows[-4], ["fiscal" if fiscal else "calendar", "2025", "首都圏", "condo", 82.5])
            for bad in (report.replace("2017", "2019"), report.replace("中古戸建", "新築戸建"),
                        report.replace("(日)", "(月)"), report.replace("82.5", "-")):
                with self.assertRaises(ValueError):
                    registration_days(doc, bad)

    def test_registration_grids_require_subtotals(self):
        lines = ["2026年1月 近畿 前月末在庫 当月登録 当月成約 当月削除 当月末在庫"]
        for contract in CONTRACTS:
            lines.extend(asset + " 2 1 0 1 2" for asset in TYPES)
            lines.append(contract + "計 10 5 0 5 10")
        lines.append("総合計 20 10 0 10 20")
        self.assertEqual(len(list(activity_grid("\n".join(lines), "会員", ["近畿"], "2026-01"))), 54)
        lines[1] = "土地 1 1 0 1 2"
        with self.assertRaises(ValueError):
            list(activity_grid("\n".join(lines), "会員", ["近畿"], "2026-01"))

    def test_invalid_price_or_injected_label_is_rejected(self):
        for value in ("--1", "10万", "123,45", "nan", "Infinity"):
            with self.assertRaises(ValueError):
                number(value)
        for bad in (["2025-13", "new", 1, 100], ["2025-01", "sold", 2, 100],
                    ["2025-01", "new", 2, "123"], ["2025-01", "new", True, 120],
                    ["2025-01", "new", -1, 80], ["2025-01", "new", 5, -10]):
            with self.assertRaises(ValueError):
                validate_series([series("test", "month stage count priceManYen", [bad])])


class Rechecks(unittest.TestCase):
    def setUp(self):
        self.entries = [item for item, _ in initial()]
        self.docs = west_docs()
        self.client = Mock()
        self.client.get.return_value = None
        self.discover = self.enterContext(patch.object(update, "discover", return_value=self.docs))

    def check(self):
        return update.observe(WEST, self.entries, client=self.client)

    def test_304_and_identical_full_responses(self):
        plan, content = self.check()
        self.assertFalse(plan["changed"])
        self.assertEqual(content, {})
        self.assertEqual(self.client.get.call_count, 3)
        self.assertTrue(all(call.kwargs["etag"] == '"known"' for call in self.client.get.call_args_list))
        self.client.get.side_effect = [(doc.slot.encode(), '"different"') for doc in self.docs.values()]
        self.assertEqual(self.check(), (plan, {}))

    def test_no_reuse_of_a_validator_for_the_next_month(self):
        self.docs["W01"] = west_docs("2026-02")["W01"]
        with self.assertRaises(ManualReview):
            self.check()
        self.client.get.assert_called_once_with(self.docs["W01"].url, etag="")
        self.client.get.return_value = (b"W01", "")
        with self.assertRaises(RetrySource):
            self.check()
        self.docs["W01"] = west_docs("2025-12")["W01"]
        with self.assertRaises(RetrySource):
            self.check()

    def test_verified_body_must_match_the_plan(self):
        self.client.get.side_effect = [(b"correction", ""), None, None, (b"second", ""), None, None]
        plan, content = self.check()
        self.assertEqual(set(content), {"W01"})
        self.assertTrue(plan["changed"])
        with patch.object(update, "retained", return_value=self.entries), self.assertRaises(RetrySource):
            update.prepare(None, None, plan, source=WEST, client=self.client)

    def test_pinned_intermediate_client_only_on_east(self):
        for source in REINS_REPORTS:
            entries = publish.retained(publish.ROOT, source)
            current = publish.latest(source, entries)
            entries = [{**item, "etag": '"same"'} if item == current[item["slot"]] else item for item in entries]
            self.discover.return_value = {k: publish.checked_document(source, v) for k, v in current.items()}
            with patch.object(update, "Client", return_value=self.client) as constructor:
                self.assertFalse(update.observe(source, entries)[0]["changed"])
                constructor.assert_called_once_with(update.EAST_ID if source.endswith("-east") else source)

    def test_stale_and_duplicate_inventory(self):
        for broken in (self.entries[:-1], self.entries + [self.entries[0]],
                       [{**self.entries[0], "etag": '"a"\r\nInjected: yes'}, *self.entries[1:]]):
            with self.assertRaises(ValueError):
                publish.latest(WEST, broken)
        with self.assertRaises(ValueError):
            publish.public_files(WEST, self.entries, lambda item: b"corrupted")


class Admission(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(TemporaryDirectory()))
        self.repo = self.work / "test"
        self.repo.mkdir()
        self.enterContext(chdir(self.repo))
        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")
        publish.write_files(self.repo, publish.release_files(self.repo, WEST, [], initial()))
        git("add", "-A")
        git("commit", "-qm", "Initial months")
        self.base = git("rev-parse", "HEAD").decode().strip()

    def candidate(self, month, parser=miniature):
        docs = west_docs()
        docs["W01"] = west_docs(month)["W01"]
        client = Mock()
        client.get.side_effect = [(b"release", '"fresh"'), None, None] * 2
        patchfile = self.work / "candidate.patch"
        with patch.object(update, "discover", return_value=docs), patch.object(publish, "indicators", parser):
            plan, _ = update.observe(WEST, publish.retained(self.repo, WEST), client=client)
            update.make_patch(self.repo, plan, patchfile, prepare_source=update.prepare, source=WEST, client=client)
        self.assertEqual(git("status", "--porcelain"), b"")
        tree, paths = patch_tree(WEST, self.base, patchfile)
        self.assertEqual(len(paths), 3)
        self.assertEqual(len([p for p in paths if "/tables/" in p]), 1)
        git("apply", "--index", str(patchfile))
        self.assertEqual(git("write-tree").decode().strip(), tree)
        git("commit", "-qm", "Next observed release")
        return git("rev-parse", "HEAD").decode().strip()

    def test_verified_single_month_addition(self):
        head = self.candidate("2026-02")
        check_statistics(WEST, self.base, head)
        self.assertEqual(len(publish.retained(self.repo, WEST)), 4)
        current = json.loads((self.repo / "data/published" / WEST / "current.json").read_bytes())
        self.assertEqual(current["reports"]["W01"]["period"], "2026-02")
        self.assertEqual(current["reports"]["W06"]["period"], "2026-01")

    def test_revised_document_requires_review(self):
        with self.assertRaises(PolicyReview):
            check_statistics(WEST, self.base, self.candidate("2026-01"))

    def test_missed_month_requires_review(self):
        with self.assertRaises(PolicyReview):
            check_statistics(WEST, self.base, self.candidate("2026-03"))

    def test_new_hold_requires_review(self):
        def held(doc, body):
            data = miniature(doc, body)
            data[0]["hold"] = "確認待ち"
            return data
        with self.assertRaises(PolicyReview):
            check_statistics(WEST, self.base, self.candidate("2026-02", held))

    def test_change_to_prior_version_not_an_append(self):
        path = next((self.repo / "data/raw" / WEST / "tables").glob("*.json"))
        path.write_bytes(b"{}")
        git("add", "-A")
        with self.assertRaises(UpdateError):
            validate_paths(WEST, self.base, git("write-tree").decode().strip())
