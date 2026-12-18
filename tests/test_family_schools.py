from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import family_school_pdfs as pdfs
import family_school_sources as sources
import family_school_tables as tables
import family_schools as family
from family_catalog import ROOT, geography, normalized_file


ASSET = "/assets/contents/node/basic_page/field_ref_resources/abc123/abc123/"
PREFS = {"東京都": "13", "大阪府": "27"}
SCHOOL_NAMES = {"13121": "足立区", "27102": "大阪市都島区"}
MUNICIPALITIES = {("東京都", "足立区"): "13121", ("大阪府", "大阪市"): "27100"}


def school_listings():
    """A corrected survey appears under the original year, despite its later release date."""
    headings = '<div data-matter="1" data-key1="tclass1" data-value1="000001251601">■令和８年度</div>'
    pages = {}
    for index, (key, (school, table, _)) in enumerate(sources.TABLES.items(), 1):
        url = (sources.SCHOOL_INDEX + "&cycle=0&tclass1=000001251601&tclass2=000001251602"
               f"&tclass3=000001251603&tclass4=00000125161{index}&layout=datalist&tclass5val=0")
        headings += f'<a href="{url}">学校調査票（{school}） [95件] 公開（更新）日 2027-01-02</a>'
        stat_id = f"00004054699{index}"
        detail = url.removeprefix(sources.ESTAT) + "&stat_infid=" + stat_id
        article = f"""
        <article class="stat-dataset_list-item">表番号 eyx-{index}
         <a data-key="uid" data-value="{stat_id}" href="{detail}">{table}　計</a>
         調査年月 2026年 公開（更新）日 2027-01-02
         <a data-file_type="EXCEL" data-file_id="00001106667{index}" data-release_count="2"
          href="/stat-search/file-download?statInfId={stat_id}&amp;fileKind=0">EXCEL</a>
        </article>"""
        pages[url] = (f"<title>学校基本調査 令和８年度 学校調査票（{school}）</title>"
                      + article.replace("　計", "　公立") + article).encode()
    pages[sources.SCHOOL_INDEX] = headings.encode()
    return pages


def school_book(key, edit=None):
    """Two prefectures, one ward in each and both non-municipal rows, in a tiny XLSX."""
    title, table, grades = sources.TABLES[key]
    groups = ([f"{i}学年" for i in range(1, grades + 1)] if grades
              else [f"{i}歳" for i in tables.AGES[key]])
    strings = []
    sheets, rels = [], []
    buffer = BytesIO()
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

    def cell(ref, value):
        if value is None:
            return ""
        if isinstance(value, str):
            strings.append(value)
            return f'<c r="{ref}" t="s"><v>{len(strings)-1}</v></c>'
        return f'<c r="{ref}"><v>{value}</v></c>'

    with ZipFile(buffer, "w") as archive:
        for i, (name, total, areas) in enumerate([
            ("全国", 6, []),
            ("東京都", 1, [("121", "足立区", 1), ("999", "東京都外", 0)]),
            ("大阪府", 5, [("102", "都島区", 3), ("129", "大阪市外", 2)]),
        ], 1):
            sheets.append(f'<sheet name="{name}" r:id="id{i}"/>')
            target = f"worksheets/sheet{i}.xml"
            rels.append(f'<Relationship Id="id{i}" Type="{rel}/worksheet" Target="{target}"/>')
            start = [None] * (1 if i == 1 else 2)
            rows = [[f"{title}　{table}　計"], [name], start + [s for s in ["計", *groups] for _ in range(3)]]
            if not grades:
                rows.append(start + ["計"] * (3 * (1 + len(groups))))
            rows.append(start + ["計", "男", "女"] * (1 + len(groups)))
            for code, area, n in [("計", "計", total), *areas]:
                values = [n * len(groups)] + [n] * len(groups)
                rows.append(([code] if i == 1 else [code, area]) + [x for v in values for x in (v, 0, v)])
            if edit:
                edit(name, rows)
            cells = ""
            for number, row in enumerate(rows, 1):
                values = "".join(cell(f"{col}{number}", v) for col, v in zip(tables.COLUMNS, row))
                cells += f'<row r="{number}">{values}</row>'
            archive.writestr("xl/" + target, f'<worksheet xmlns="{main}"><sheetData>{cells}</sheetData></worksheet>')
        archive.writestr("xl/workbook.xml", f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>'
                         + "".join(sheets) + "</sheets></workbook>")
        archive.writestr("xl/_rels/workbook.xml.rels", "<Relationships>" + "".join(rels) + "</Relationships>")
        archive.writestr("xl/sharedStrings.xml", f'<sst xmlns="{main}">'
                         + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>")
    return buffer.getvalue()


MEDICAL = """別紙３
こども医療費に対する助成の実施状況調査（市区町村用）（令和７年４月１日時点）
対象年齢 所得制限 一部自己負担
都道府県名 市区町村名
通 院 入 院 通院 入院 通院 入院
東京都 1 足立区 18歳年度末 18歳年度末 無 無 有 無
大阪府 1 大阪市 ※ 就学前 24歳年度末 有 無 無 有
※ 18歳年度末以降は学生医療として実施しており、対象は大学等に通う者に限る。（一定の所得制限あり。）
"""
CLUB = f"""令和８年度 放課後児童クラブの実施状況（速報値）
対象：放課後児童クラブを実施している自治体 2 市区町村
調査時点：令和８年５月１日
\f各都道府県別の状況
13 東京都 1,500 -5 3 -2 3
27 大阪府 100 10 0 0 0
\f<注２>「ー」表記の市町村は、放課後児童健全育成事業を実施していない市町村である。
<注３>「*」表記の市町村は、{pdfs.CLUB_STAR}
\f各市町村の状況                              東京都 青ケ島村 - - -
                     居場所確保
都道府県名 市町村名 登録児童数 待機児童数
                     要支援児童数
東京都 足立区 1,500 3 3*       大阪府 大阪市 100 0 0
総計 1,600 3 3
 - 6 -
\f市町村別待機児童数
東京都 足立区 1,500 3 3
"""
CLUB_MUNICIPALITIES = {**MUNICIPALITIES, ("東京都", "青ヶ島村"): "13402"}
REPORT_MUNICIPALITIES = {**CLUB_MUNICIPALITIES, ("東京都", "八王子市"): "13201"}
CLUB_REPORT = """令和7年 放課後児童健全育成事業（放課後児童クラブ）の実施状況
（令和7年5月1日現在）
○利用できなかった児童数（待機児童数）
全体：260 人
\f利用できなかった児童数（待機児童数）（都道府県・指定都市・中核市別 対前年入り）
（単位：人）
№ 都道府県名 令和7年 令和6年 増減    № 中核市名 令和7年 令和6年 増減
1 東京都 200 160 40                  4 八王子市 60 76 △ 16
2 大阪府 0 0 0
都道府県合計 200 160 40
№ 指定都市名 令和7年 令和6年 増減
3 大阪市 0 0 0                       中核市合計 60 76 △ 16
指定都市合計 0 0 0                   総合計 260 236 24
令和7年5月1日 こども家庭庁調査
- 2 -
\f利用できなかった児童（待機児童）が５０人以上いる市町村
（単位：人）
都道府県名 市区町村名 待機児童数       都道府県名 市区町村名 待機児童数
1 東京都 足立区 179                     3
2 東京都 八王子市 ＊ 60                 4
（※）市区町村名右の＊は、対象児童の範囲が「小学校６年生まで」以外としている自治体を示す。
- 3 - 令和7年5月1日 こども家庭庁調査
"""


class SchoolTests(unittest.TestCase):
    def test_year_operator_revision_and_offline_replay(self):
        pages = school_listings()
        listing = family.discover(fetch=pages.__getitem__, kind="school")
        self.assertEqual(listing["years"], [2026])
        self.assertEqual(len(listing["links"]), 5)
        self.assertEqual(listing["releases"][0]["releaseCount"], 2)
        self.assertEqual(listing["releases"][0]["publishedOrUpdated"], "2027-01-02")
        files = {r["url"]: school_book(r["key"]) for r in listing["releases"]}
        with patch.object(family, "PREFECTURE_CODES", PREFS):
            result = family.collect(fetch=files.__getitem__, municipalities=MUNICIPALITIES, years={"school": [2026]},
                                    school_names=SCHOOL_NAMES, discovery={"school": listing})
        self.assertEqual(set(result["areas"]), set(SCHOOL_NAMES))
        ward, = result["areas"]["27102"]["schools"]["annual"]
        self.assertEqual(ward["primaryByGrade"], [3] * 6)
        self.assertEqual(ward["juniorHigh"], 9)
        self.assertEqual(ward["compulsoryLower"], 18)
        self.assertEqual(ward["compulsoryUpper"], 9)
        self.assertEqual(ward["integratedCenterByAge"]["0"], 3)
        self.assertEqual(ward["kindergartenByAge"], {"3": 3, "4": 3, "5": 3})
        self.assertEqual(result["sources"][0]["nationalTotal"], 36)
        self.assertEqual(result["sources"][0]["outsideAreas"], {"東京都外": 0, "大阪市外": 12})
        self.assertEqual(ward["sourceIds"], [r["id"] for r in result["sources"]])

    def test_incomplete_or_ambiguous_listing_and_rewritten_source_fail(self):
        pages = school_listings()
        listing = family.discover(fetch=pages.__getitem__, kind="school")
        bad = deepcopy(listing)
        bad["releases"][0]["url"] = bad["links"][0] = "https://example.com/download"
        with self.assertRaises(ValueError):
            family.collect(fetch=self.fail, municipalities={}, years={"school": [2026]}, discovery={"school": bad})
        page = listing["releases"][0]["listingUrl"]
        for bad_html in (pages[page].replace("公立".encode(), "計".encode()),
                         pages[page].replace(b"2026", b"2025"), pages[page].replace(b"fileKind=0", b"fileKind=1")):
            with self.assertRaises(ValueError):
                family.discover(fetch={**pages, page: bad_html}.__getitem__, kind="school")
        with self.assertRaises(ValueError):
            family.collect(fetch=self.fail, municipalities={}, years={"school": [2027]}, discovery={"school": listing})

    def test_broken_headers_missing_zeros_repeated_codes_and_wrong_totals_fail(self):
        for edit in [
            lambda rows: rows[2].__setitem__(5, "2学年"),
            lambda rows: rows[-1].__setitem__(2, None),  # an explicit zero is required
            lambda rows: rows[-1].__setitem__(0, "121"),
            lambda rows: rows[-2].__setitem__(1, "墨田区"),
            lambda rows: rows[-2].__setitem__(slice(5, 8), [3, 1, 2]),
            lambda rows: rows.__setitem__(-2, ["121", "足立区", *rows[-1][2:]]),
        ]:
            book = school_book("primary", lambda name, rows: edit(rows) if name == "東京都" else None)
            with self.assertRaises(ValueError):
                tables.parse_school_book(book, "primary", PREFS, SCHOOL_NAMES)


class MedicalTests(unittest.TestCase):
    def test_separate_inpatient_and_outpatient_flags_and_footnote(self):
        rows = pdfs.parse_medical(MEDICAL, 2025, MUNICIPALITIES)
        self.assertEqual(rows["27100"]["outpatient"], {"ageLimit": "就学前", "incomeLimit": True, "copayment": False})
        self.assertEqual(rows["27100"]["inpatient"], {"ageLimit": "24歳年度末", "incomeLimit": False, "copayment": True})
        self.assertIn("一定の所得制限あり", rows["27100"]["note"])
        self.assertIsNone(rows["13121"]["note"])
        spaced = MEDICAL.replace("市 ※", "市    ※")
        self.assertEqual(rows, pdfs.parse_medical(spaced, 2025, MUNICIPALITIES))

    def test_aliases_are_checked_within_prefecture_and_ambiguous_keys_fail(self):
        self.assertEqual(pdfs._key("福岡県", "須恵町"), ("福岡県", "須惠町"))
        self.assertEqual(pdfs._key("高知県", "梼原町"), ("高知県", "檮原町"))
        self.assertEqual(pdfs._key("青森県", "鯵ケ沢町"), pdfs._key("青森県", "鰺ヶ沢町"))
        self.assertEqual(pdfs._key("福島県", "飯館村"), ("福島県", "飯舘村"))
        with self.assertRaises(ValueError):
            pdfs._municipal_index({("東京都", "青ヶ島村"): "13402", ("東京都", "青ケ島村"): "13403"})

    def test_duplicate_and_missing_municipalities_never_imputed_by_position(self):
        duplicated = "奈良県 1 安堵町 18歳年度末 18歳年度末 無 無 有 有\n"
        text = MEDICAL.replace("※ 18歳年度末以降", duplicated * 2 + "※ 18歳年度末以降")
        towns = {**MUNICIPALITIES, ("奈良県", "安堵町"): "29345", ("奈良県", "吉野町"): "29441"}
        rows = pdfs.parse_medical(text, 2025, towns)
        for code, status in (("29345", "duplicate"), ("29441", "missing")):
            self.assertEqual(rows[code]["status"], status)
            self.assertIsNone(rows[code]["outpatient"])
            self.assertIsNone(rows[code]["inpatient"])

    def test_wrong_year_column_notes_or_missing_row_fail(self):
        for text in (MEDICAL.replace("７年", "６年"), MEDICAL.replace("所得制限", "金額"),
                     MEDICAL.replace(" 無", " -"), MEDICAL.split("※ 18歳年度末以降")[0],
                     MEDICAL.replace("東京都 1 足立区 18歳年度末 18歳年度末 無 無 有 無", "")):
            with self.assertRaises(ValueError):
                pdfs.parse_medical(text, 2025, MUNICIPALITIES)

    def test_new_edition_discovery_and_pdf_only_replay(self):
        url = sources.MEDICAL_INDEX + "kodomoiryouhityousa-r7"
        pages = {
            sources.MEDICAL_INDEX: f'<a href="{url}/">令和7年度</a>'.encode(),
            url: ('<title>令和7年度「こどもに係る医療費の助成についての調査」</title>'
                  f'<a href="{ASSET}wrong.pdf">別紙2（PDF／12KB）</a>'
                  f'<a href="{ASSET}aid.pdf">別紙3（PDF／12KB）</a>').encode(),
        }
        discovery = family.discover(kind="medical", fetch=pages.__getitem__)
        self.assertEqual(discovery["links"], [sources.CFA + ASSET + "aid.pdf"])
        files = {discovery["links"][0]: MEDICAL.encode()}
        with patch.object(family, "pdf_text", bytes.decode):
            result = family.collect(fetch=files.__getitem__, municipalities=MUNICIPALITIES,
                                    years={"medical": [2025]}, discovery={"medical": discovery})
        self.assertEqual(result["areas"]["27100"]["medicalAid"]["annual"][0]["asOf"], "2025-04-01")
        self.assertIn("街模様", result["sources"][0]["processing"])


class AfterSchoolTests(unittest.TestCase):
    def test_not_implemented_is_distinct_from_zero_and_footnote_is_preserved(self):
        rows = pdfs.parse_clubs(CLUB, 2026, CLUB_MUNICIPALITIES)
        self.assertEqual(rows["13402"]["status"], "notImplemented")
        self.assertIsNone(rows["13402"]["waiting"])
        self.assertEqual(rows["27100"]["waiting"], 0)
        self.assertEqual(rows["13121"]["registered"], 1500)
        self.assertEqual(rows["13121"]["needsSupport"], 3)
        self.assertIn("居場所事業", rows["13121"]["note"])
        self.assertEqual(rows, pdfs.parse_clubs(CLUB.replace("3*", "3 *"), 2026, CLUB_MUNICIPALITIES))

    def test_bad_summary_coverage_partial_dash_or_wrong_period_fail(self):
        for text in (CLUB.replace("1,600", "1,599"), CLUB.replace("13 東京都 1,500", "13 東京都 1,501"),
                     CLUB.replace("2 市区町村", "3 市区町村"), CLUB.replace("- - -", "0 - -"),
                     CLUB.replace("「ー」表記", "「0」表記"), CLUB.replace("「*」表記", "「-」表記"),
                     CLUB.replace("3*", "4*"), CLUB.replace("５月", "１０月"),
                     CLUB.replace("東京都 青ケ島村", "東京都 足立区")):
            with self.assertRaises(ValueError):
                pdfs.parse_clubs(text, 2026, CLUB_MUNICIPALITIES)

    def test_club_report_merges_only_named_rows_and_preserves_explicit_zero_and_age_note(self):
        rows, cities, ranking = pdfs.parse_club_report(CLUB_REPORT, 2025, REPORT_MUNICIPALITIES)
        self.assertEqual((cities, ranking), (2, 3))
        self.assertEqual(rows["13121"], {"waiting": 179, "note": None})
        self.assertEqual(rows["13201"], {"waiting": 60, "note": pdfs.REPORT_STAR})
        self.assertEqual(rows["27100"], {"waiting": 0, "note": None})
        self.assertNotIn("13402", rows)

    def test_club_report_requires_same_may_year_consistent_tables_and_unique_names(self):
        for before, after in [
                ("令和7年5月1日", "令和7年10月1日"), ("令和7年 令和6年", "令和6年 令和7年"),
                ("全体：260", "全体：261"), ("△ 16", "16"), ("指定都市合計 0 0 0", "指定都市合計 1 0 1"),
                ("4 八王子市", "4 存在しない市"), ("3 大阪市", "3 八王子市"), ("市区町村名右の＊", "記号"),
                ("東京都 足立区", "大阪府 足立区"), ("179", "49"), ("179", "55"), ("179", "261"),
                ("2 東京都 八王子市", "2 東京都 足立区"), ("2 東京都 八王子市", "8 東京都 八王子市"),
                ("八王子市 ＊ 60", "八王子市 ＊ 59"), ("2 東京都 八王子市 ＊ 60", "")]:
            with self.subTest(change=(before, after)), self.assertRaises(ValueError):
                pdfs.parse_club_report(CLUB_REPORT.replace(before, after), 2025, REPORT_MUNICIPALITIES)
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            pdfs.parse_club_report(CLUB_REPORT, 2025, {**REPORT_MUNICIPALITIES, ("大阪府", "八王子市"): "27299"})

    def test_annual_report_is_downloaded_but_never_substituted_for_preliminary_municipal_rows(self):
        html = (f'<a href="{ASSET}prelim.pdf">令和8年度放課後児童クラブの実施状況について（速報値）</a>'
                f'<a href="{ASSET}annual.pdf">令和7年（2025年）放課後児童健全育成事業（放課後児童クラブ）の実施状況</a>')
        data = family.discover(fetch=lambda url: html.encode(), kind="club")
        self.assertEqual(data["years"], [2026])
        self.assertEqual(data["annualReports"][0]["year"], 2025)
        self.assertEqual(data["reportYears"], [2025])
        self.assertEqual(data["links"], [sources.CFA + ASSET + f for f in ("prelim.pdf", "annual.pdf")])
        with self.assertRaises(ValueError):
            family.collect(fetch=self.fail, municipalities=CLUB_MUNICIPALITIES, discovery={"club": data},
                           years={"club": [2025]})

    def test_retains_only_previously_adopted_bulletin_when_same_year_report_replaces_link(self):
        first = f'<a href="{ASSET}prelim.pdf">令和8年度放課後児童クラブの実施状況について（速報値）</a>'
        report = f'<a href="{ASSET}final.pdf">令和8年（2026年）放課後児童健全育成事業（放課後児童クラブ）の実施状況</a>'
        following = first.replace("令和8", "令和9").replace("prelim.pdf", "next.pdf")

        def listing(html):
            return family.discover(fetch=lambda url: html.encode(), kind="club")

        adopted = listing(first)
        observed = listing(report)
        self.assertEqual(observed["years"], [])
        merged = sources.retain_club_bulletins(observed, adopted)
        self.assertEqual(merged["retainedPreliminaryYears"], [2026])
        self.assertEqual(merged["links"], adopted["links"] + observed["links"])
        self.assertEqual(merged, sources.retain_club_bulletins(observed, merged))
        self.assertNotIn("retainedPreliminaryYears", adopted)
        files = {adopted["links"][0]: CLUB.encode(), observed["links"][0]: b"new annual report"}
        parsed = ({"13121": {"waiting": 4, "note": None}}, 32, 35)
        with patch.object(family, "pdf_text", bytes.decode), patch.object(family, "parse_club_report", return_value=parsed):
            result = family.collect(fetch=files.__getitem__, municipalities=CLUB_MUNICIPALITIES,
                                    years={"club": [2026]}, discovery={"club": merged})
        self.assertTrue(result["areas"]["27100"]["afterSchool"]["annual"][0]["preliminary"])
        self.assertEqual(result["areas"]["13121"]["afterSchool"]["annual"][0]["waiting"], 3)
        self.assertEqual(result["areas"]["13121"]["afterSchool"]["reportedWaits"][0]["waiting"], 4)
        self.assertEqual(result["areas"]["13402"]["afterSchool"]["reportedWaits"][0]["status"], "notListed")
        self.assertEqual(result["sources"][0]["annualReportUrl"], sources.CFA + ASSET + "final.pdf")
        self.assertIn("取得済みの速報値", result["sources"][0]["notes"][-1])
        new = sources.retain_club_bulletins(listing(following + report), merged)
        self.assertEqual(new["years"], [2026, 2027])
        self.assertEqual(new["links"], [sources.CFA + ASSET + f for f in ("prelim.pdf", "next.pdf", "final.pdf")])
        self.assertNotIn("retainedPreliminaryYears", sources.retain_club_bulletins(listing(first + report), merged))
        with self.assertRaises(ValueError):
            sources.retain_club_bulletins(listing(following), adopted)
        with self.assertRaises(ValueError):
            sources.retain_club_bulletins(listing(report.replace("令和8", "令和7").replace("2026", "2025")), adopted)
        with self.assertRaises(ValueError):
            listing(report.replace("令和8", "令和7"))
        with self.assertRaises(ValueError):
            sources.retain_club_bulletins(listing(report.replace("final.pdf", "prelim.pdf")), adopted)


class FamilySchoolReleaseTests(unittest.TestCase):
    def _release(self, dataset, section):
        data = json.loads((ROOT / normalized_file(dataset)).read_bytes())
        rows = {code: {r["year"]: r for r in area[section]["annual"]} for code, area in data["areas"].items()}
        _, municipalities, school_names = geography()
        self.assertEqual(set(rows), set(school_names if section == "schools" else municipalities.values()))
        for source in data["sources"]:
            self.assertIn("街模様", source["processing"])
            self.assertTrue(source["terms"].startswith("https://"))
            self.assertTrue(source["pageUrl"].startswith("https://"))
        return rows, {source["id"]: source for source in data["sources"]}

    def test_school_location_totals_include_outside_rows_exactly_once(self):
        rows, citations = self._release("family-schools", "schools")
        self.assertIn("27144", rows)
        self.assertNotIn("27140", rows)
        self.assertFalse(set(tables.OUTSIDE) & set(rows))
        for year in (2024, 2025, 2026):
            observations = [r[year] for r in rows.values()]
            self.assertEqual(len(observations), 1892)
            for key in sources.TABLES:
                identifier = f"school-{year}-{key}"
                source = citations[identifier]
                self.assertTrue(all(identifier in r["sourceIds"] for r in observations))
                self.assertEqual(source["nationalTotal"],
                                 sum(r[key] for r in observations) + sum(source["outsideAreas"].values()))
            self.assertTrue(all(r["compulsoryLower"] + r["compulsoryUpper"] == r["compulsory"]
                                for r in observations))
        self.assertEqual(rows["13121"][2026]["primaryByGrade"], [4151, 4498, 4643, 4683, 4949, 5050])

    def test_municipal_club_coverage_and_totals(self):
        rows, citations = self._release("family-after-school", "afterSchool")
        self.assertIn("27140", rows)
        self.assertNotIn("27144", rows)
        self.assertIn("01403", rows)
        self.assertNotIn("01696", rows)
        implemented = [v[2026] for v in rows.values() if v[2026]["status"] == "implemented"]
        absent = [v[2026] for v in rows.values() if v[2026]["status"] == "notImplemented"]
        self.assertEqual((len(implemented), len(absent)), (1636, 105))
        self.assertEqual([sum(row[k] for row in implemented) for k in pdfs.CLUB_FIELDS], [1602037, 14713, 11683])
        self.assertTrue(all(row[k] is None for row in absent for k in pdfs.CLUB_FIELDS))
        self.assertTrue(all(row["preliminary"] and row["sourceId"] in citations for row in implemented + absent))

    def test_may_report_coverage_never_extrapolates_to_unlisted_municipalities(self):
        data = json.loads((ROOT / normalized_file("family-after-school")).read_bytes())
        reports = {code: next(r for r in area["afterSchool"]["reportedWaits"] if r["year"] == 2025)
                   for code, area in data["areas"].items()}
        source = next(s for s in data["sources"] if s["id"] == "club-report-2025")
        self.assertEqual(source["period"], "2025年5月1日")
        self.assertIn("50人以上", source["notes"][0])
        self.assertTrue(all(not r["preliminary"] and r["asOf"] == "2025-05-01" and r["sourceId"] == source["id"]
                            for r in reports.values()))
        reported = [r for r in reports.values() if r["status"] == "reported"]
        missing = [r for r in reports.values() if r["status"] == "notListed"]
        self.assertEqual((len(reported), len(missing)), (151, 1590))
        self.assertTrue(all(r["waiting"] is None and r["note"] is None for r in missing))
        self.assertEqual(sum(r["waiting"] == 0 for r in reported), 40)
        self.assertEqual(sum(r["waiting"] >= 50 for r in reported), 88)
        self.assertEqual(sum(bool(r["note"]) for r in reported), 6)
        self.assertEqual(reports["40344"]["waiting"], 56)  # 須恵町 / 須惠町
        self.assertEqual(reports["13121"]["waiting"], 179)
        current = next(r for r in data["areas"]["13121"]["afterSchool"]["annual"] if r["year"] == 2026)
        self.assertEqual((current["waiting"], current["waiting"] - reports["13121"]["waiting"]), (88, -91))

    def test_medical_document_exceptions_are_local_to_the_affected_year(self):
        rows, citations = self._release("family-medical-aid", "medicalAid")
        self.assertTrue(all(v[2024]["status"] == "reported" for v in rows.values()))
        self.assertEqual({k: v[2025]["status"] for k, v in rows.items() if v[2025]["status"] != "reported"},
                         {"29345": "duplicate", "29441": "missing"})
        self.assertEqual([sum(bool(v[y]["note"]) for v in rows.values()) for y in (2024, 2025)], [4, 6])
        self.assertTrue(all(r["sourceId"] in citations for v in rows.values() for r in v.values()))


if __name__ == "__main__":
    unittest.main()
