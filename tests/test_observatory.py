"""Check the retained edition, a simulated subsequent PR, and adversarial source changes."""

from contextlib import chdir
from copy import deepcopy
from datetime import date
from gzip import compress
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from find_source_patch import PRODUCERS
from observatory import address, editions, projects, quality
from observatory.catalog import FEEDS
from observatory.families import summary
from observatory.inputs import Workbook, Reader, allowed, columns, raw_json, digest, number
from observatory.national import PARENTS
from observatory.views import EXPOSED
from source_registry import SOURCES
from source_update_pr import UpdateError, git, validate_paths
from statistics_update_policy import check_statistics
from update_observations import prepare
from source_update_errors import ManualReview, RetrySource, retry_hint, validate_source


class DownloadIntegrity(unittest.TestCase):
    url = "https://example.test/public/report.xlsx"

    def read(self, length, payload):
        with patch("observatory.inputs.build_opener") as opener, validate_source():
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 200
            response.url = self.url
            response.headers = {} if length is None else {"Content-Length": length}
            response.read.return_value = payload
            return Reader([self.url])(self.url, 8)

    def test_short_bounded_read_records_a_transport_retry_without_holding_the_release(self):
        for payload in (b"", b"abc"):
            with self.subTest(count=len(payload)):
                with self.assertRaises(RetrySource) as failure:
                    self.read("8", payload)
                self.assertEqual(failure.exception.exit_status, 75)
                self.assertEqual(retry_hint(failure.exception),
                                 {"kind": "transient", "not_before": 0, "http_status": 0})

    def test_untrusted_lengths_and_excess_data_are_not_transient(self):
        for length, body in (("9", b"abcd"), ("-1", b"x"), ("+3", b"abc"), ("", b"x"),
                             ("2", b"abc"), ("0", b""), (None, b""), (None, b"123456789")):
            with self.subTest(length=length, count=len(body)):
                with self.assertRaises(ManualReview) as bad:
                    self.read(length, body)
                self.assertIsNone(retry_hint(bad.exception))
        for length in (None, "8", "0008"):
            self.assertEqual(self.read(length, b"12345678"), b"12345678")


def retained(source):
    return json.loads((ROOT / "data/published" / source / "current.json").read_bytes())


def press(count=1, title="駅前広場の工事開始", first=1):
    return raw_json(
        {
            "items": [
                {
                    "date_display": f"2026年11月{i}日",
                    "title": title,
                    "url": "/company/news/detail/" + str(i) + ".html",
                }
                for i in range(first, first + count)
            ]
        }
    )


class Archive(unittest.TestCase):
    code = "tokyu-project-news"

    def setUp(self):
        self.dir = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(chdir(self.dir))
        git("init", "-q")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.invalid")

    def commit(self):
        git("add", "-A")
        git("commit", "-qm", "Fixture")
        return git("rev-parse", "HEAD").decode().strip()

    def update(self, body):
        old = editions.manifest(self.dir, self.code)
        plan, proof = editions.compute(self.code, old, lambda url, size: body)
        if plan["changed"]:
            editions.save(
                self.dir, editions.files(self.code, old, plan, proof, "2026-12-03T05:35:21+00:00")
            )
            editions.verify(self.dir, self.code)
        return plan

    def test_next_unchanged_changed_and_tamper(self):
        first = self.update(press())
        start = self.commit()
        self.assertFalse(self.update(press() + b" ")["changed"])
        self.assertTrue(self.update(press(2))["changed"])
        end = self.commit()
        check_statistics(self.code, start, end)
        state = editions.verify(self.dir, self.code)
        self.assertEqual(len(state["history"]), 2)
        path = self.dir / "data/raw" / self.code / "objects" / (first["revision"] + ".json")
        path.write_bytes(b"{}")
        with self.assertRaises((KeyError, ValueError)):
            editions.verify(self.dir, self.code)
        with self.assertRaises(UpdateError):
            validate_paths(self.code, end, self.commit())

    def test_rotation_and_correction_are_not_inferred_as_cancellation(self):
        self.update(press(3))
        previous = self.commit()
        before = retained(self.code)
        self.update(press(1, first=4))
        after = self.commit()
        with self.assertRaises(ValueError):
            check_statistics(self.code, previous, after)
        self.assertTrue(all(r["status"] == "candidate" for r in before["rows"]))
        prior = self.dir / "data/published" / self.code / "current.json"
        old = json.loads(prior.read_bytes())
        self.update(press(1, "工事計画の延期", first=4))
        self.assertEqual(
            quality.turnover(old, json.loads(prior.read_bytes())), {"added": 0, "revised": 1, "absent": 0}
        )
        with self.assertRaises(ValueError):
            check_statistics(self.code, after, self.commit())

    def test_review_summarizes_announcements_without_executing_or_copying_the_title(self):
        from source_update_pr import Review

        self.update(press(1))
        base = self.commit()
        plan = self.update(press(2, title="駅前広場の工事開始 @hidden"))
        head = self.commit()
        with patch.dict("os.environ", GITHUB_REPOSITORY="example/test", BASE_BRANCH="main"):
            review = Review(self.code, plan["revision"])
            message = "\n".join(review.details(base, head, []))
            self.assertIn("2026-11-01 → 2026-11-02", message)
            self.assertIn("追加 1、変更 1、今回の掲載範囲外 0", message)
            self.assertNotIn("Changed area files", message)
            self.assertNotIn("hidden", message)
            self.assertNotIn("https:", message)

    def test_hijacked_or_empty_index_and_regressed_date(self):
        self.update(press(3))
        for data in (
            b"{}",
            press(0),
            press().replace(b"/company/news", b"https://unapproved.invalid"),
            press(1),
        ):
            with self.subTest(data=data[:20]), self.assertRaises((KeyError, ValueError)):
                self.update(data)

    def test_prepare_requires_the_same_plan_and_current_main(self):
        plan = self.update(press())
        with (
            self.assertRaises(RetrySource),
            patch("update_observations.compute", return_value=({"changed": False}, None)),
        ):
            prepare(self.dir, self.dir, plan)

    def test_real_ward_update_rebuilds_just_its_view(self):
        self.code = "sakai-childcare"
        initial = retained(self.code)

        def stage(facts):
            old = editions.manifest(self.dir, self.code)
            base = old["current"] if old else None
            plan = {
                "changed": True,
                "source": self.code,
                "base": base,
                "revision": digest([base, digest(facts), None]),
            }
            records = [{"url": facts["index"], "bytes": 4, "sha256": sha256(b"test").hexdigest()}]
            proof = {"facts": facts, "inputs": records, "listing": None}
            editions.save(
                self.dir, editions.files(self.code, old, plan, proof, "2027-07-01T00:00:00+00:00")
            )
            editions.verify(self.dir, self.code)
            return self.commit()

        def advance(facts):
            item = deepcopy(facts)
            day = date.fromisoformat(item["through"])
            item["through"] = day.replace(year=day.year + int(day.month == 12), month=day.month % 12 + 1).isoformat()
            for row in item["rows"]:
                row.update(observedOn=row["period"], period=item["through"])
            return item

        previous = stage(initial)
        next_edition = advance(initial)
        head = stage(next_edition)
        check_statistics(self.code, previous, head)
        decline = advance(next_edition)
        for row in decline["rows"]:
            if row["vacancyReported"]:
                row.update(withVacancy=0, places=0)
        with self.assertRaisesRegex(ValueError, "large movement"):
            check_statistics(self.code, head, stage(decline))
        (self.dir / "data/published" / self.code / "views" / "27.json").write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "area query"):
            editions.verify(self.dir, self.code)


class Contracts(unittest.TestCase):
    def test_correction_of_coverage_text_cannot_change_an_archive_or_be_reused(self):
        code = "yokohama-childcare"
        original = "21734215d9acb62fc62a9ed92c15e8773cbacc65f1fd9c096900973a9494ed0b"
        raw, public = editions.roots(code)
        old = json.loads((ROOT / raw / "objects" / (original + ".json")).read_bytes())
        latest = json.loads((ROOT / public / "current.json").read_bytes())
        self.assertNotEqual(latest["scope"], old["scope"])
        self.assertIn("空き人数を公表", latest["scope"])
        self.assertIn("両方", latest["scope"])
        editions.validate(code, latest)
        editions.validate(code, old, archived_revision=original)
        for revision in (None, "f" * 64):
            with self.assertRaisesRegex(ValueError, "meaning"):
                editions.validate(code, old, archived_revision=revision)
        for key, value in (("scope", latest["scope"]), ("license", "unknown"), ("rows", [])):
            with self.assertRaises(ValueError):
                editions.validate(code, {**old, key: value}, archived_revision=original)

    def test_registered_retained_admissions(self):
        for code, feed in FEEDS.items():
            with self.subTest(code=code):
                state = editions.verify(ROOT, code)
                self.assertGreater(state["count"], 0)
                self.assertEqual(PRODUCERS[code], {".github/workflows/check-data-updates.yml"})
                self.assertEqual(SOURCES[code].interval_hours, feed.hours)
                self.assertTrue(SOURCES[code].scheduled)
                self.assertTrue(SOURCES[code].offline)
                self.assertFalse(feed.kind in ("discovery", "metadata", "documents") and code in EXPOSED)

    def test_migration_is_not_a_count_of_arrivals_across_the_boundary(self):
        area = retained("migration-origins")
        parent = next(r for r in area["rows"] if r["area"] == "27100")
        self.assertLessEqual(parent["outside"], parent["movers"])
        groups = parent["byAge"]
        self.assertEqual(
            parent["movers"], sum(group["total"] for group in groups.values()) + parent["unknownAge"]
        )
        self.assertTrue(
            all(code not in PARENTS for info in groups.values() for code, n in info["leading"])
        )
        groups["20-29"]["leading"] = [["27100", 10]]
        with self.assertRaises(ValueError):
            editions.validate("migration-origins", area)

    def test_five_year_and_single_year_residency_have_separate_definitions(self):
        census = retained("census-prior-residence")
        one = next(r for r in census["rows"] if r["area"] == "13121")
        self.assertEqual(len(one["byAge"]["age25To29"]), 4)
        one["byAge"]["age25To29"][0] = 0
        with self.assertRaises(ValueError):
            editions.validate("census-prior-residence", census)
        other = retained("migration-age-balance")
        other["rows"][0]["unallocated"] += 1
        with self.assertRaises(ValueError):
            editions.validate("migration-age-balance", other)

    def test_annual_gross_and_net_are_reconciled_independently_of_the_protected_od_table(self):
        data = retained("migration-age-balance")
        editions.validate("migration-age-balance", data)
        target = data["rows"][0]
        for field, index in [("inbound", 0), ("outbound", 5), ("netFiveYearBands", 10)]:
            bad = deepcopy(data)
            bad["rows"][0][field][index] += 1
            with self.assertRaises(ValueError):
                editions.validate("migration-age-balance", bad)
        self.assertEqual(target["area"], "00000")
        self.assertEqual(target["inbound"], target["outbound"])

    def test_null_and_zero_are_distinct(self):
        partial = summary("14100", "2026-12-01", 1, [(None, 9), (0, 0), (0, 2), (1, None)])
        self.assertEqual(
            [
                partial[k]
                for k in ("listed", "vacancyReported", "withVacancy", "matched", "fullWithQueue")
            ],
            [4, 3, 1, 2, 1],
        )
        empty = summary("14100", "2026-12-01", 1, [(None, None)])
        self.assertIsNone(empty["fullWithQueue"])
        self.assertIsNone(empty["places"])
        self.assertEqual(number("0", nullable=True), 0)
        self.assertIsNone(number("-", nullable=True))
        for val in ("-1", "NaN", "900億", "1,00"):
            with self.assertRaises(ValueError):
                number(val)

    def test_facility_denominators_and_same_month(self):
        payload = retained("yokohama-nursery-cohort")
        for primary in (row for row in payload["rows"] if row["area"] == "14100"):
            wards = [
                row for row in payload["rows"] if row["area"] != "14100" and row["age"] == primary["age"]
            ]
            self.assertEqual(primary["matched"], sum(r["matched"] for r in wards))
            self.assertEqual(
                primary["fullWithQueue"], [sum(x) for x in zip(*(r["fullWithQueue"] for r in wards))]
            )
        payload["rows"][0]["periods"][0] = "2000-03-03"
        with self.assertRaises(ValueError):
            editions.validate("yokohama-nursery-cohort", payload)

    def test_announcement_classifier_preserves_identity_and_review(self):
        f = FEEDS["mitsui-project-news"]
        raw = (
            ("2026-04-01", f.index + "2026/0401/", "駅前開発計画の延期"),
            ("2026-04-02", f.index + "2026/0402/", "米国の商業施設が完成"),
            ("2026-04-03", "https://unapproved.invalid/", "新駅開業"),
        )
        when, items = projects.signals(raw, Reader(f.roots))
        self.assertEqual(len(items), 1)
        self.assertIn("delay", items[0]["signals"])
        self.assertEqual(items[0]["status"], "candidate")
        self.assertNotIn("title", items[0])

    def test_heading_relocation_is_allowed_but_unit_change_is_not(self):
        self.assertEqual(columns(["季節", "１歳児", "地域"], ["地域", "1歳児"]), [2, 1])
        for header in (["１歳児", "1歳児"], ["1歳児（%）"], ["0〜2歳児"]):
            with self.assertRaises(ValueError):
                columns(header, ["1歳児"])

    def test_address_declarations_including_grouped_fields_are_complete_and_unique(self):
        rows = [[str(i), field, "", "", ""] for i, field in enumerate(address.NEW, 1)]
        rows[42:] = [["43、44", "rep_lon、rep_lat", "", "", ""]]
        rows[4:16] = [["5から16", "prefからward_roma", "", "", ""]]
        address.review_fields(rows[::-1])
        for bad in [
            rows[:-1],
            rows + [rows[4]],
            rows + [["45", "unknown", "", "", ""]],
            [["43、44", "rep_lat、rep_lon", "", "", ""]] + rows[:-1],
            [],
            rows[:4] + [["5から15", "prefからward_roma", "", "", ""]] + rows[5:],
        ]:
            with self.assertRaises(ValueError):
                address.review_fields(bad)

    def test_helper_changes_require_proposal_reverification(self):
        from source_update_pr import SOURCE_INPUTS

        self.assertIn("scripts/family_school_pdfs.py", SOURCE_INPUTS["osaka-nursery-attachments"])
        self.assertIn("scripts/osaka_city_retail.py", SOURCE_INPUTS["osaka-city-store-trends"])
        for code in FEEDS:
            self.assertIn("scripts/observatory/", SOURCE_INPUTS[code])

    def test_address_new_gzip_and_stale_legacy_200(self):
        row = [""] * len(address.NEW)
        row[:4] = ["13", "131016", "0001001", "2"]
        row[37] = "1947-05-03"
        raw = (",".join(address.NEW) + "\r\n" + ",".join(row) + "\r\n").encode()
        calendar = {"freezeStart": "2026-12-18", "freezeEnd": "2027-01-31", "transition": "2027-01-27"}

        def status(archive, fmt, now):
            return address.inspect_release(
                archive, fmt, published=date(2027, 2, 1), today=now, calendar=calendar
            )

        self.assertEqual(status(raw, "mt_town", date(2027, 2, 1)), "legacy-frozen")
        self.assertEqual(status(raw, "mt_town", date(2026, 12, 20)), "scheduled-pause")
        self.assertEqual(status(compress(raw), "mt_machiaza", date(2027, 2, 1)), "checked-format")
        with self.assertRaises(ValueError):
            status(compress(raw.replace(b"0001001", b"1001")), "mt_machiaza", date(2027, 2, 1))
        with self.assertRaises(ValueError):
            status(compress(raw.replace(b"machiaza_id", b"unknown")), "mt_machiaza", date(2027, 2, 1))

    def test_freshness_is_not_a_transport_failure(self):
        today = date(2027, 2, 14)
        self.assertEqual(
            quality.status("meguro-childcare", {"through": "2026-10-23"}, today)["status"],
            "check-publication",
        )
        self.assertEqual(
            quality.status("projected-age-structure", {"through": "2050"}, today)["status"], "projection"
        )
        self.assertEqual(
            quality.status("ur-project-news", {"through": "2025-01-01"}, today)["status"],
            "document-index",
        )

    def test_only_approved_requests_and_workbooks(self):
        roots = ("https://www.example.org/public/",)
        for u in [
            "http://www.example.org/public/a",
            "https://www.example.org@other.test/public/a",
            "https://www.example.org/public/../b",
            roots[0] + "%2E%2E%2Fnew",
            "https://www.example.org/publication/a",
            roots[0] + "a#b",
            roots[0] + "\\a",
        ]:
            self.assertFalse(allowed(u, roots))
        read = Reader(roots, lambda url, size: b"123")
        with self.assertRaises(ValueError):
            read(roots[0], 2)
        blob = BytesIO()
        with ZipFile(blob, "w") as z:
            z.writestr("xl/_rels/workbook.xml.rels", b"<!DOCTYPE a><a/>")
        with self.assertRaisesRegex(ValueError, "entities"):
            Workbook(blob.getvalue())


if __name__ == "__main__":
    unittest.main()
