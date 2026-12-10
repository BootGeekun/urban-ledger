from html import escape
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_housing_starts_update import compare, from_listing, ManualReview, RAW


def record(year, id, updated, file_id="000010613346", count=1):
    return {"year": year, "statisticalTableId": id, "publishedOrUpdated": updated, "fileId": file_id, "releaseCount": count}


def card(row, number="18", period=None, title="（新設住宅）利用関係別、構造別、建て方別／戸数、床面積"):
    id = row["statisticalTableId"]
    return f"""
    <article class="stat-resource_list-item stat-resource_list-item-dataset">
      <ul>
        <li class="stat-resource_list-detail-item">建築着工統計調査</li>
        <li class="stat-resource_list-detail-item">住宅着工統計</li>
        <li class="stat-resource_list-detail-item"><span>調査年月</span>{escape(period or str(row["year"]) + "年")}</li>
        <li class="stat-resource_list-detail-item"><span>公開（更新）日</span>{row["publishedOrUpdated"]}</li>
        <li class="stat-resource_list-detail-item">
          <a href="/stat-search/file-download?statInfId={id}&amp;fileKind=0" data-file_id="{row["fileId"]}"
            data-release_count="{row["releaseCount"]}" data-file_type="EXCEL">EXCEL</a>
        </li>
      </ul>
      <a href="/stat-search/files?cycle=7&amp;toukei=00600120&amp;tstat=000001016966&amp;stat_infid={id}"
        data-key="uid" data-value="{id}">
        <span class="stat-separator">{number}</span><span class="stat-separator"><em>{escape(title)}</em></span>
      </a>
    </article>"""


def page(rows, total=None, number=1, pages=1):
    return (f'<span class="stat-hit-number js-total_resource">{total if total is not None else len(rows)}</span>'
            + (f'<div class="stat-paginate-index">{number}/{pages}ページ</div>' if pages > 1 else "")
            + "".join(rows))


class HousingStartsCheck(unittest.TestCase):
    def test_reconciles_corrected_2024_and_new_2025_against_an_earlier_inventory(self):
        archive = json.loads((RAW / "manifest.json").read_text())["files"]
        current = json.loads((RAW / "listing-observation.json").read_text())["files"]
        # Model an inventory before the May 2025 correction and the 2025 year release.
        baseline = current[:-1]
        old = {**baseline[-1], "publishedOrUpdated": "2025-01-31", "releaseCount": 1}
        retained = archive[:-2] + [old]
        result = compare(retained, baseline[:-1] + [old], from_listing(lambda _: page(list(map(card, current)))))
        self.assertEqual([(row["kind"], row["year"]) for row in result["candidates"]], [("corrected", 2024), ("new", 2025)])
        self.assertFalse(result["needsReview"])

    def test_table_number_alone_cannot_select_month_fiscal_year_or_other_title(self):
        row = record(2012, "000031871638", "2013-01-31")
        calendar = card(row)
        monthly = card(row, period="2012年12月")
        fiscal = card(row, period="2012年度")
        numbered_differently = card(row, number="29")
        result = compare([row], [row], from_listing(lambda _: page([calendar, monthly, fiscal, numbered_differently])))
        self.assertFalse(result["changed"])
        self.assertFalse(result["needsReview"])
        invalid = compare([row], [row], from_listing(lambda _: page([card(row, title="別の表題")])))
        self.assertEqual(invalid["unknown"][0]["reason"], "unverified_table")

    def test_file_markers_detect_revisions_without_a_date_or_id_change(self):
        old = record(2012, "000031871638", "2013-01-31")
        for current in ({**old, "releaseCount": 2}, {**old, "fileId": "000010613347"}):
            report = compare([old], [old], from_listing(lambda _: page([card(current)])))
            self.assertEqual(report["candidates"], [{"kind": "corrected", **current}])

    def test_missing_duplicate_and_unexpected_years_are_not_deletions(self):
        old = record(2012, "000031871638", "2013-01-31")
        future = record(2014, "000031872376", "2015-01-30")
        for cards, reasons in (
            ([card(future)], {2012: "missing", 2014: "unsupported_year"}),
            ([card(old), card({**old, "statisticalTableId": "000031871639"})], {2012: "multiple"}),
        ):
            report = compare([old], [old], from_listing(lambda _: page(cards)))
            self.assertEqual({row["year"]: row["reason"] for row in report["unknown"]}, reasons)
            self.assertEqual(report["candidates"], [])
        report = compare([old], [old], from_listing(lambda _: page([card(old)])), expect_through=2013)
        self.assertEqual(report["unknown"][0]["reason"], "missing")
        report = compare([old], [], from_listing(lambda _: page([card(old)])))
        self.assertEqual(report["unknown"][0]["reason"], "unverified_baseline")

    def test_validates_page_boundary_and_holds_excess_or_changed_markup(self):
        regional = record(2012, "000031871638", "2013-01-31")
        first = page([card(regional, number="29")] * 50, total=51, pages=2)
        seen = []
        def fetch(number):
            seen.append(number)
            return first if number == 1 else page([card(regional)], total=51, number=2, pages=2)
        rows, unknown, pages = from_listing(fetch)
        self.assertEqual((rows, unknown, pages), ({2012: [regional]}, [], 2))
        self.assertEqual(seen, [1, 2])
        for body in (page([], total=101, pages=3), page([card(regional)], total=2),
                     "<html>unexpected structure</html>", page([card(regional).replace("stat-separator", "changed")])):
            with self.assertRaises(ManualReview):
                from_listing(lambda _: body)


if __name__ == "__main__":
    unittest.main()
