from copy import deepcopy
from decimal import Decimal
from io import BytesIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import family_childcare as care
import family_childcare_sources as sources
import family_childcare_xlsx as excel


def _pages(*, next_actual=False, next_plan=False):
    pages = {}
    for plan, index in [(False, sources.ACTUAL_INDEX), (True, sources.PLAN_INDEX)]:
        links = []
        next_edition = next_plan if plan else next_actual
        for era in range(7 if plan else 6, 10 if next_edition else 9):
            page = index + ("/teikyo-taisei-r" if plan else "/r") + str(era)
            links.append(f'<a href="{page}">令和{era}年度</a>')
            root = f"/assets/contents/node/basic_page/field_ref_resources/abc/{era}/"
            if plan:
                title = f"各市区町村の「保育提供体制の確保のための実施計画」（令和{era}年度）"
                files = [f'<a href="{root}{number}.xlsx.xlsx">{name}（Excel／438KB）</a>'
                         for name, number in reversed(care.PREFECTURE_CODES.items())]
                files.append(f'<a href="{root}other.zip">採択市区町村</a>')
            else:
                title = f"保育所等関連状況取りまとめ（令和{era}年4月1日）"
                sheet = "申込者の状況" if era == 6 else "定員・申込者の状況"
                files = [f'<a href="{root}unrelated.xlsx">（参考）資料1から6</a>',
                         f'<a href="{root}actual.xlsx">（参考）{sheet}'
                         f'（令和{era}年4月1日）（Excel／814KB）</a>']
            pages[page] = (f"<title>{title}</title>" + "".join(files)).encode()
        pages[index] = "".join(links).encode()
    return pages


def _actual_sheet(applicants=True):
    if applicants:
        title, ages, labels = "申込者の状況", ["0歳児", "1歳児", "2歳児", "3歳以上児"], care.APPLICATIONS
        # Explicit zero for age 0. One transfer applicant wants only a specific nursery.
        blocks = [[0] * 12, [6, 1, 0, 0, 0, 0, 0, 0, 1, 1, 1, 2], [2, 2] + [0] * 10, [4, 4] + [0] * 10]
    else:
        title, ages, labels = "定員の状況", ["0歳児", "1,2歳児", "3歳以上児"], care.FACILITIES
        blocks = [[0] * 7, [9, 0, 0, 0, 0, 1, 0], [4, 0, 0, 0, 0, 0, 1]]
    values = [sum(column) for column in zip(*blocks)] + sum(blocks, [])
    rows = {n: [None] * 64 for n in range(1, 12)}
    rows[3][1] = f"（参考）{title}（令和７年４月１日）"
    rows[6][3 + len(values)] = "（人）"
    for pos, age in enumerate(["合計", *ages]):
        rows[7][4 + len(labels) * pos] = age
    rows[8][2:4 + len(values)] = ["都道府県", "市区町村"] + labels * (1 + len(ages))
    rows[10][:4 + len(values)] = ["東京都足立区", 1, "東京都", "足立区", *values]
    rows[11][:4 + len(values)] = ["計", None, "計", None, *values]
    return rows


def _observation():
    tables = {"申込者の状況": _actual_sheet(), "定員の状況": _actual_sheet(False)}
    with patch.object(care, "read_sheets", return_value=tables):
        return care._actuals(b"", 2025, {("東京都", "足立区"): "13121"})["13121"]


def _april_2024(applicants):
    rows = _actual_sheet(applicants)
    rows[3][1] = rows[3][1].replace("７", "６").replace("定員の状況", "利用定員の状況")
    rows[5][1] = "＊市区町村からの報告に基づき単純に積み上げた数値である。"
    rows[6] = [None] * 64
    return rows


def _plan(edition):
    rows = {n: [None] * 8 for n in range(2, 17)}
    rows[2][1] = "保育提供体制の確保のための実施計画（市区町村全域）"
    rows[2][6:] = ["市区町村名：", "足立区"]
    rows[3][2:] = ["年齢", 45748, 46113, 46478, 46844, 47209]
    rows[4][3:] = ["実績" if y <= edition else "見込み・計画数" for y in range(2025, 2030)]
    rows[5][1], rows[9][1], rows[13][1] = "申込者数（保育ニーズ）", "利用定員数(整備量)", "待機児童数"
    for pos, actual in enumerate([0, 8, 4, 12, 0, 10, 5, 15, 0, 2, 0, 2]):
        row = rows[pos + 5]
        row[2] = ["０歳児", "１・２歳児", "３歳以上児", "合計"][pos % 4]
        for col, year in enumerate(range(2025, 2030), 3):
            if year <= edition:
                row[col] = actual
            elif pos < 8:
                row[col] = actual + ((year - edition) if pos in (1, 3) else 0)
    return rows


def _book(cell):
    sheet = f'<worksheet xmlns="{excel.MAIN_NS[1:-1]}"><sheetData><row r="1">{cell}</row></sheetData></worksheet>'
    buffer = BytesIO()
    with ZipFile(buffer, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook xmlns="{excel.MAIN_NS[1:-1]}" xmlns:r="{excel.OFFICE_NS[1:-1]}">'
                   '<sheets><sheet name="市" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{excel.PACKAGE_NS[1:-1]}">'
                   f'<Relationship Id="rId1" Type="{excel.OFFICE_NS[1:-1]}/worksheet" '
                   'Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/sharedStrings.xml", f'<sst xmlns="{excel.MAIN_NS[1:-1]}">'
                   '<si><t>足立区</t><rPh><t>アダチク</t></rPh></si></sst>')
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    return buffer.getvalue()


class ChildcareSourcesTest(unittest.TestCase):
    def test_collect_new_observation_before_and_after_the_plan_release(self):
        def sample(url, **options):
            era = int(url.split("/")[-2])
            if url.endswith("actual.xlsx"):
                if era == 6:
                    return {"申込者の状況": _april_2024(True), "定員の状況": _april_2024(False)}
                tables = {"申込者の状況": _actual_sheet(), "定員の状況": _actual_sheet(False)}
                for rows in tables.values():
                    rows[3][1] = rows[3][1].replace("７", str(era))
                return tables
            region = _plan(2018 + era)
            region[2][1], region[2][7] = "都道府県合計表", "東京都"
            return {"東京都": region, "足立区": _plan(2018 + era)}

        with (patch.dict(care.PREFECTURE_CODES, {"東京都": "13"}, clear=True),
              patch.object(care, "read_sheets", side_effect=sample)):
            for new_plan, latest in [(False, 2026), (True, 2027)]:
                pages = _pages(next_actual=True, next_plan=new_plan)
                listing = care.discover(fetch=pages.__getitem__)
                result = care.collect(fetch={link: link for link in listing["links"]}.__getitem__,
                                      discovery=listing, municipalities={("東京都", "足立区"): "13121"},
                                      years=listing["years"])
                data = result["areas"]["13121"]["childcare"]
                self.assertEqual(data["annual"][0]["year"], 2024)
                self.assertEqual(data["annual"][-1]["asOf"], "2027-04-01")
                self.assertEqual(data["revision"]["toEdition"], latest)
                self.assertEqual(data["revision"]["fromEdition"], latest - 1)
                self.assertEqual(data["revision"]["year"], 2029)

    def test_discover_uses_annual_pages_and_prefecture_labels(self):
        pages = _pages(next_actual=True)
        discovery = care.discover(fetch=pages.__getitem__)
        self.assertEqual(discovery["actualYears"], [2024, 2025, 2026, 2027])
        self.assertEqual(discovery["planYears"], [2025, 2026])
        self.assertEqual(len(discovery["links"]), 98)
        self.assertTrue(discovery["plans"]["2025"]["workbooks"]["東京都"].endswith("/7/13.xlsx.xlsx"))
        self.assertFalse(any("unrelated" in link or link.endswith(".zip") for link in discovery["links"]))
        # Replaying a retained discovery result never requests HTML. Reject a substituted origin before fetch.
        urls = []
        with self.assertRaises(ValueError):
            care.collect(fetch=lambda u: urls.append(u) or b"invalid", municipalities={},
                         years=discovery["years"], discovery=discovery)
        self.assertEqual(urls, [discovery["actual"]["2024"]["url"]])
        discovery["actual"]["2025"]["url"] = "https://example.org/a.xlsx"
        with self.assertRaises(ValueError):
            care.collect(fetch=self.fail, municipalities={}, years=discovery["years"], discovery=discovery)

    def test_refuses_wrong_year_and_duplicate_or_missing_prefecture(self):
        for before, after in [("令和7年度", "令和8年度"), ("東京都", "埼玉県"), ("東京都", "対象外")]:
            with self.subTest(before=before, after=after), self.assertRaises(ValueError):
                pages = _pages()
                url = sources.PLAN_INDEX + "/teikyo-taisei-r7"
                pages[url] = pages[url].replace(before.encode(), after.encode())
                care.discover(fetch=pages.__getitem__)

    def test_2024_workbook_requires_its_own_label_and_not_the_aggregate_appendix(self):
        pages = _pages()
        page = sources.ACTUAL_INDEX + "/r6"
        pages[page] = pages[page].replace("（参考）申込者".encode(), "（参考）定員・申込者".encode())
        with self.assertRaises(ValueError):
            care.discover(fetch=pages.__getitem__)

    def test_safe_workbook_reader_ignores_phonetics_and_rejects_nonstatic_cells(self):
        data = _book('<c r="A1" t="s"><v>0</v></c><c r="C1"><v>0</v></c>')
        self.assertEqual(excel.read_sheets(data, width=3, height=1)["市"][1], ["足立区", None, 0])
        for cell in ['<c r="A1"><f>1</f><v>1</v></c>', '<c r="A1"/><c r="A1"/>',
                     '<c r="A2"/>', '<c r="B1"><v>2</v></c>', '<c r="A1" t="b"><v>0</v></c>']:
            with self.subTest(cell=cell), self.assertRaises(ValueError):
                excel.read_sheets(_book(cell), width=1, height=1)


class ChildcareObservationTest(unittest.TestCase):
    def test_2024_has_two_static_sheets_without_a_separate_unit_label(self):
        for applicants in (True, False):
            rows = _april_2024(applicants)
            names = {("東京都", "足立区"): "13121"}
            self.assertIn("13121", care._actual_table(rows, 2024, names, applicants=applicants))
            for n, column, changed in ((5, 1, None), (6, 15, "百人"), (3, 1, "令和５年４月１日")):
                with self.subTest(row=n, applicants=applicants), self.assertRaises(ValueError):
                    bad = deepcopy(rows)
                    bad[n][column] = changed
                    care._actual_table(bad, 2024, names, applicants=applicants)
    def test_age_categories_exclusions_and_capacity_scopes(self):
        row = _observation()
        self.assertEqual(row["asOf"], "2025-04-01")
        self.assertEqual(row["byAge"]["1"], {"applicants": 6, "waiting": 2, "specificOnly": 1})
        self.assertEqual(row["byAge"]["2"]["applicants"], 2)
        self.assertEqual((row["waiting"], row["specificOnly"], row["parentalLeave"], row["jobSearchPaused"]),
                         (2, 1, 1, 1))
        self.assertEqual((row["capacity"], row["capacityCore"]), (15, 13))
        self.assertEqual(row["capacityByAge"], {"0": 0, "1-2": 10, "3+": 5})

    def test_rejects_changed_schema_missing_counts_and_nonreconciling_totals(self):
        for row, col, value in [(3, 1, "令和8年4月1日"), (7, 28, "2歳児"), (8, 13, "待機児童"),
                                (10, 16, None), (10, 16, False), (10, 16, -1), (10, 39, 0), (11, 4, 15)]:
            with self.subTest(row=row, col=col, value=value), self.assertRaises(ValueError):
                rows = _actual_sheet()
                rows[row][col] = value
                care._actual_table(rows, 2025, {("東京都", "足立区"): "13121"}, applicants=True)

    def test_checked_aliases_and_ambiguity(self):
        self.assertEqual(care._key("高知県", "梼原町"), ("高知県", "檮原町"))
        self.assertEqual(care._key("福岡県", "須恵町"), ("福岡県", "須惠町"))
        self.assertEqual(care._key("京都府", "京都府宇治田原町"), ("京都府", "宇治田原町"))
        self.assertEqual(care._key("兵庫県", "上郡町"), ("兵庫県", "上郡町"))
        with self.assertRaises(ValueError):
            care._registry({("福岡県", "須恵町"): "40344", ("福岡県", "須惠町"): "40345"})


class ChildcarePlanTest(unittest.TestCase):
    def test_revision_same_target_and_observed_age_check(self):
        annual = {2025: _observation(), 2026: _observation()}
        plans = []
        for edition in (2025, 2026):
            rows = _plan(edition)
            care._check_layout(rows, edition, "足立区")
            self.assertEqual(care._discrepancies(rows, edition, annual), [])
            plans.extend(care._forecast(rows, edition, year, []) for year in range(edition + 1, 2030))
        self.assertEqual(plans[0]["year"], 2026)
        self.assertEqual(plans[-1]["byAge"]["1-2"], {"applicants": 11, "capacity": 10})
        self.assertEqual(care._revision(plans), {"year": 2029, "fromEdition": 2025, "toEdition": 2026,
                                                 "applicantsChange": -1, "capacityChange": 0, "reasons": []})
        rows[9][4] += 1
        rows[10][4] -= 1
        reasons = care._discrepancies(rows, 2026, annual)
        self.assertIn("年齢別", reasons[0])
        plans[-1] = care._forecast(rows, 2026, 2029, reasons)
        self.assertIsNone(care._revision(plans)["applicantsChange"])
        self.assertIsNone(care._revision(plans)["capacityChange"])

    def test_missing_blank_fractional_and_misaligned_plans(self):
        rows = _plan(2025)
        for value in (Decimal("4.9"), None, -1, 9):
            with self.subTest(value=value):
                rows[7][7] = value
                plan = care._forecast(rows, 2025, 2029, [])
                self.assertIsNone(plan["applicants"])
                self.assertEqual(plan["capacity"], 15)
                self.assertTrue(plan["reasons"])
        for row, col, label in [(3, 7, 47210), (4, 4, "実績"), (5, 2, "1歳児"), (9, 1, "申込者数")]:
            with self.subTest(row=row, col=col), self.assertRaises(ValueError):
                rows = _plan(2025)
                rows[row][col] = label
                care._check_layout(rows, 2025, "足立区")

    def test_prefecture_age_discrepancies_can_cancel_at_the_total(self):
        observed = _plan(2025)
        observed[11][7] += 10
        observed[12][7] += 10
        summary = deepcopy(observed)
        summary[10][7] += 8
        summary[11][7] -= 8
        notes = care._aggregate_notes("広島県", summary, {"34201": (observed, [])}, {"34201"})
        self.assertEqual(len(notes), 1)
        self.assertIn("1・2歳+8人、3歳以上-8人、合計の差は0人", notes[0])

    def test_no_prefectural_residual_for_missing_sheet_or_empty_cells(self):
        summary = _plan(2025)
        summary[2][1], summary[2][7] = "都道府県合計表", "東京都"
        empty = {2: [None, "保育提供体制の確保のための実施計画（市区町村全域）"] + [None] * 6}
        tables = {"東京都": summary, "武蔵村山市": empty}
        names = {("東京都", "武蔵村山市"): "13223", ("東京都", "あきる野市"): "13228"}
        with patch.object(care, "read_sheets", return_value=deepcopy(tables)):
            plans = dict(care._prefecture_plans(b"", 2025, "東京都", names, {}, []))
        a, b = plans["13223"][-1], plans["13228"][-1]
        self.assertIsNone(a["applicants"])
        self.assertIsNone(b["capacity"])
        self.assertNotEqual(a["reasons"], b["reasons"])


class ChildcareReleaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        table = json.loads((root / "data/derived/family-childcare/series.json").read_bytes())
        cls.areas = {code: row["childcare"] for code, row in table["areas"].items()}
        cls.sources = {source["id"]: source for source in table["sources"]}

    def test_national_april_totals_and_scope(self):
        self.assertEqual(len(self.areas), 1741)
        self.assertIn("01403", self.areas)
        self.assertNotIn("01696", self.areas)
        self.assertNotIn("27144", self.areas)
        for year, expected in [(2024, (2797199, 2567, 40480, 3044678, 3202796, 161, 1456, 722, 228)),
                               (2025, (2765235, 2254, 39469, 3029282, 3187464, 164, 1361, 516, 213)),
                               (2026, (2729681, 2435, 37672, 3016417, 3172919, 220, 1742, 375, 98))]:
            rows = [row for data in self.areas.values() for row in data["annual"] if row["year"] == year]
            self.assertEqual(len(rows), 1741)
            totals = [sum(r[k] for r in rows) for k in ("applicants", "waiting", "specificOnly", "capacityCore",
                                                        "capacity")]
            by_age = [sum(r["byAge"][key]["waiting"] for r in rows) for key in ("0", "1", "2", "3+")]
            self.assertEqual((*totals, *by_age), expected)
            self.assertTrue(all(r["sourceId"] == f"childcare-{year}" for r in rows))
            source_ids = [f"childcare-{year}"]
            if year >= sources.FIRST_YEAR:
                source_ids.append(f"childcare-plan-{year}")
            for source_id in source_ids:
                source = self.sources[source_id]
                self.assertEqual(source["publisher"], "こども家庭庁")
                self.assertEqual(source["terms"], "https://www.cfa.go.jp/copyright-policy")
                self.assertIn("街模様", source["processing"])

    def test_plans_keep_vintages_and_separate_non_comparable_cells(self):
        first_two = {code: [p for p in data["plans"] if p["edition"] in (2025, 2026)]
                     for code, data in self.areas.items()}
        adachi = first_two["13121"]
        self.assertEqual([(p["edition"], p["year"]) for p in adachi],
                         [(2025, y) for y in range(2026, 2030)] + [(2026, y) for y in range(2027, 2030)])
        self.assertEqual((adachi[0]["applicants"], adachi[0]["capacity"]), (13660, 16544))
        self.assertEqual((adachi[3]["applicants"], adachi[-1]["applicants"]), (12999, 14137))
        revision = care._revision(adachi)
        self.assertEqual((revision["applicantsChange"], revision["capacityChange"]), (1138, 49))
        self.assertIsNone(first_two["16208"][-1]["applicants"])
        self.assertIsNotNone(first_two["16208"][-1]["capacity"])
        self.assertIsNone(first_two["13223"][0]["capacity"])
        self.assertIsNone(first_two["04206"][0]["applicants"])
        self.assertIsNone(care._revision(first_two["20203"])["applicantsChange"])
        self.assertTrue(first_two["32201"][0]["reasons"])
        self.assertFalse(care._revision(first_two["42322"])["reasons"])
        self.assertEqual(sum(bool(care._revision(p)["reasons"]) for p in first_two.values()), 23)


if __name__ == "__main__":
    unittest.main()
