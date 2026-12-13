"""Test source checking and immutable municipal workbook updates."""

from contextlib import redirect_stdout
from datetime import date, timedelta
from io import StringIO
import json
from pathlib import Path
from struct import pack
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import publish_land_transaction_counts as publish
import update_land_transaction_counts as update


def url(year):
    return f"https://www.mlit.go.jp/totikensangyo/content/municipal_{year}.xls"


def listing(links):
    rows = []
    for year, link in links.items():
        label = f"平成{year - 1988}" if year < 2019 else f"令和{'元' if year == 2019 else year - 2018}"
        unrelated = '<td><a href="/common/regional.xls">●</a></td>'
        city = f'<td><a href="{link}"><span>●</span></a></td>'
        rows.append(f"<tr><td><strong>{label}({year})年</strong></td>{unrelated}{city}{unrelated * 6}</tr>")
    headings = ["　", "全　国", "市町村一括", "北海道・東北", "関　東", "東海 ・ 北陸", "近　畿", "中国・四国", "九州・沖縄"]
    header = "<tr>" + "".join(f"<td>{title}</td>" for title in headings) + "</tr>"
    return ("<h2>土地取引規制基礎調査概況調査結果（集計表）</h2>"
            f"<p>１．土地取引件数<br><table>{header}{''.join(rows)}</table><br>※注記</p>").encode()


def payload(value):
    return publish.WORKBOOK_MAGIC + str(value).encode()


def manifest(workbooks):
    return {
        **publish.METADATA,
        "editions": [publish.source_edition(year, url(year), raw) for year, raw in workbooks.items()],
        "history": [],
    }


class LandTransactionSourceCheckTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 13)
        self.workbooks = {year: payload(year) for year in range(2005, 2027)}
        self.adopted = manifest(self.workbooks)
        self.links = {year: url(year) for year in self.workbooks}

    def check(self, *, today=None, workbooks=None):
        fetches = []
        workbooks = workbooks if workbooks is not None else self.workbooks
        by_url = {link: workbooks[year] for year, link in self.links.items()}

        def download(link):
            fetches.append(link)
            return by_url[link]

        plan = update.check(self.adopted, today=today or self.today, fetch_listing=lambda _: listing(self.links),
                            fetch_workbook=download)
        return plan, fetches

    def test_live_layout_uses_the_municipal_column(self):
        links = {year: urlsplit(link).path for year, link in self.links.items()}
        self.assertEqual(update.current_listing(listing(links)), self.links)
        for html in (
            listing(links).replace("市町村一括".encode(), "市町村別".encode()),
            listing({year: link for year, link in links.items() if year != 2010}),
            listing({**links, 2010: links[2011]}),
            listing({**links, 2010: "https://example.invalid/municipal_2010.xls"}),
        ):
            with self.subTest(html=html[:80]), self.assertRaises(ValueError):
                update.current_listing(html)

    def test_unchanged_check_limits_downloads_and_rotates_all_historical_years(self):
        seen = set()
        revisions = set()
        for day in range(update.HISTORICAL_CHECK_DAYS):
            plan, fetches = self.check(today=self.today + timedelta(days=day))
            self.assertFalse(plan["changed"])
            self.assertIn(url(2025), fetches)
            self.assertIn(url(2026), fetches)
            self.assertLessEqual(len(fetches), 3)
            seen.update(fetches)
            revisions.add(plan["revision"])
        self.assertEqual(seen, set(self.links.values()))
        self.assertEqual(len(revisions), 1)

    def test_same_url_revisions_of_current_and_historical_workbooks_are_detected(self):
        days_until_rotation = ((2010 - update.FIRST_YEAR) - self.today.toordinal()) % update.HISTORICAL_CHECK_DAYS
        today = self.today + timedelta(days=days_until_rotation)
        changed = {**self.workbooks, 2010: payload("historic correction"), 2026: payload("current correction")}
        plan, fetches = self.check(today=today, workbooks=changed)
        self.assertTrue(plan["changed"])
        self.assertEqual(plan["candidate"]["editions"], [
            publish.source_edition(year, url(year), changed[year]) for year in (2010, 2026)
        ])
        self.assertCountEqual(fetches, self.links.values())
        different, _ = self.check(today=today, workbooks={**changed, 2026: payload("second correction")})
        self.assertNotEqual(plan["revision"], different["revision"])

    def test_rotation_cannot_drop_a_pending_correction_when_replacing_a_pr(self):
        rotation = self.today + timedelta(days=(
            (2010 - update.FIRST_YEAR) - self.today.toordinal()) % update.HISTORICAL_CHECK_DAYS)
        corrections = {**self.workbooks, 2010: payload("historic"), 2026: payload("new month")}
        pending, _ = self.check(today=rotation, workbooks=corrections)
        tomorrow, _ = self.check(today=rotation + timedelta(days=1), workbooks=corrections)
        self.assertEqual(pending["revision"], tomorrow["revision"])
        replacement, _ = self.check(today=rotation + timedelta(days=2), workbooks={
            **corrections, 2011: payload("another correction"), 2026: payload("newer month"),
        })
        self.assertNotEqual(pending["revision"], replacement["revision"])
        self.assertEqual([entry["year"] for entry in replacement["candidate"]["editions"]], [2010, 2011, 2026])

    def test_old_link_change_and_new_year_are_checked_without_waiting_for_rotation(self):
        self.links[2005] = url(9901)
        self.links[2027] = url(2027)
        plan, fetches = self.check(today=date(2027, 1, 1), workbooks={**self.workbooks, 2027: payload(2027)})
        self.assertIn(self.links[2005], fetches)
        self.assertIn(self.links[2026], fetches)
        self.assertEqual([entry["year"] for entry in plan["candidate"]["editions"]], [2005, 2027])

    def test_disappeared_year_and_return_to_an_older_edition_are_held(self):
        saved = self.links.pop(2026)
        with self.assertRaisesRegex(update.ManualReview, "adopted year disappeared"):
            self.check()
        self.links[2026] = saved
        old = self.adopted["editions"][-1]
        self.adopted["history"].append(old)
        self.adopted["editions"][-1] = publish.source_edition(2026, url(2026), payload("replacement"))
        with self.assertRaisesRegex(update.ManualReview, "older retained edition"):
            self.check()

    def test_network_failures_are_distinct_from_invalid_source_content(self):
        def unavailable(status, link):
            raise HTTPError(link, status, "test source failure", {}, None)

        for status, result in ((503, update.RetrySource), (429, update.RetrySource), (404, update.ManualReview)):
            with self.subTest(status=status), self.assertRaises(result):
                update.check(self.adopted, fetch_listing=lambda link: unavailable(status, link))
        with self.assertRaisesRegex(update.ManualReview, r"Excel \.xls"):
            self.check(workbooks={**self.workbooks, 2026: b"<html>error</html>"})

    def test_check_cli_uses_only_the_manifest(self):
        plan, _ = self.check()
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()) as stdout:
            repo = Path(directory)
            (repo / update.RAW).mkdir(parents=True)
            (repo / update.MANIFEST).write_bytes(update.json_bytes(self.adopted))
            with (patch.object(update, "REPO", repo), patch.object(sys, "argv", ["adapter", "--check"]),
                  patch.object(update, "observe_listing", return_value=self.links),
                  patch.object(update, "observe_workbook", side_effect=lambda year, link, _: (
                      publish.source_edition(year, link, self.workbooks[year]), self.workbooks[year]
                  ))):
                update.main()
        self.assertEqual(json.loads(stdout.getvalue()), plan)


class LandTransactionPreparationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.initial = (publish.RAW / "workbooks/2005-931e2bdd83b8.xls").read_bytes()
        cls.next_year = (publish.RAW / "workbooks/2006-1fc2e6be6e9d.xls").read_bytes()
        # The first data row's packed BIFF cells contain the total and April value.
        prefix = bytes.fromhex("bd004200010002004200")
        style = bytes.fromhex("4200")
        cells = prefix + pack("<d", 4267)[4:] + style + pack("<d", 608)[4:]
        revised = prefix + pack("<d", 4268)[4:] + style + pack("<d", 609)[4:]
        if cls.initial.count(cells) != 1:
            raise AssertionError("The April 2005 test fixture no longer has one matching workbook row")
        cls.revised = cls.initial.replace(cells, revised, 1)

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name) / "repo"
        self.stage = Path(directory.name) / "stage"
        self.adopted = manifest({2005: self.initial})
        retained = self.repo / update.RAW / self.adopted["editions"][0]["file"]
        retained.parent.mkdir(parents=True)
        retained.write_bytes(self.initial)
        (self.repo / update.MANIFEST).write_bytes(update.json_bytes(self.adopted))
        publish.publish(self.repo / update.RAW, self.repo / update.PUBLISHED)
        self.links = {2005: url(2005), 2006: url(2006)}
        self.workbooks = {url(2005): self.revised, url(2006): self.next_year}

    def check(self):
        return update.check(self.adopted, today=date(2006, 1, 1), fetch_listing=lambda _: listing(self.links),
                            fetch_workbook=self.workbooks.__getitem__)

    def test_patch_inputs_include_correction_and_new_year_and_rebuild_offline(self):
        plan = self.check()
        with redirect_stdout(StringIO()):
            changed = update.prepare(self.repo, self.stage, plan, fetch_listing=lambda _: listing(self.links),
                                     fetch_workbook=self.workbooks.__getitem__)
        old_edition = self.adopted["editions"][0]
        old_path = update.RAW / old_edition["file"]
        self.assertNotIn(old_path, changed)
        self.assertEqual((self.repo / old_path).read_bytes(), self.initial)
        self.assertEqual((self.stage / old_path).read_bytes(), self.initial)
        self.assertEqual(publish.read_manifest(self.stage / update.RAW)["history"], [old_edition])
        self.assertIn(update.CURRENT, changed)
        self.assertTrue(all(update.RAW / entry["file"] in changed for entry in plan["candidate"]["editions"]))

        for path in changed:
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((self.stage / path).read_bytes())
        current = publish.publish(self.repo / update.RAW, self.repo / update.PUBLISHED, verify=True)
        self.assertEqual(current["through"], "2006-12")
        path = self.repo / update.PUBLISHED / current["areas"]["01101"]["path"]
        rows = {row["month"]: row["transactionCount"] for row in json.loads(path.read_bytes())["rows"]}
        self.assertEqual((rows["2005-04"], rows["2006-01"]), (609, 178))

    def test_both_listing_and_workbook_races_are_retryable(self):
        plan = self.check()
        with self.assertRaisesRegex(update.RetrySource, "listing changed"):
            update.prepare(self.repo, self.stage, plan, fetch_listing=lambda _: listing({2005: url(2005)}))
        with self.assertRaisesRegex(update.RetrySource, "workbook changed"):
            update.prepare(self.repo, self.stage, plan, fetch_listing=lambda _: listing(self.links),
                           fetch_workbook=lambda _: self.initial)

    def test_workbook_format_change_reaches_manual_review(self):
        self.workbooks[url(2006)] = self.initial  # A real workbook with a different year in its headers.
        plan = self.check()
        with self.assertRaisesRegex(update.ManualReview, "month columns"):
            update.prepare(self.repo, self.stage, plan, fetch_listing=lambda _: listing(self.links),
                           fetch_workbook=self.workbooks.__getitem__)

    def test_previously_published_area_month_cannot_disappear(self):
        release = publish.build_release(self.repo / update.RAW)
        current = json.loads(release["current.json"])
        area = current["areas"]["01101"]
        shard = json.loads(release[area["path"]])
        shard["rows"].pop()
        release[area["path"]] = update.json_bytes(shard)
        area["sha256"] = update.sha256(release[area["path"]]).hexdigest()
        release["current.json"] = update.json_bytes(current)
        with self.assertRaisesRegex(update.ManualReview, "months disappeared: 01101"):
            update.compare_releases(self.repo / update.PUBLISHED, release)


if __name__ == "__main__":
    unittest.main()
