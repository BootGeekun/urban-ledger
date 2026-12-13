from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from email.message import Message
import hashlib
import json
from io import BytesIO
from pathlib import Path
import os
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sys
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import osaka_city_retail as retail
import project_history_review as review
from collect_project_history import append_observation
from project_update_policy import ProjectReviewRequired, check_project
from verify_project_history import verify_facts


SOURCE_FILE = "./cmsfiles/contents/0000373/373985/ju_20261211.xlsx"
LICENSE = "https://creativecommons.org/licenses/by/4.0/deed.ja"
DISPLAYED_DATE = "令和８年12月11日現在"
AS_OF = "2026-12-11"
MAIN = {
    1: {"A": "大 規 模 小 売 店 舗 立 地 法　届出書縦覧一覧"},
    2: {"N": DISPLAYED_DATE},
    3: {
        "A": "受理", "B": "店舗名称", "C": "所在地", "D": "届出日", "E": "届出種別",
        "G": "縦覧期間",
    },
    4: {"A": "番号", "C": "(区名)", "G": "（意見書提出期間）"},
    5: {
        "A": "R8-12", "B": "（仮称）テスト大規模店舗", "C": "此花", "D": "2026-10-02",
        "E": "新設（5条1項）", "G": "2026-10-16", "H": "～", "I": "2027-02-16",
    },
    6: {
        "A": "R8-9", "B": "サンプル商業施設", "C": "阿倍野", "D": "2026-09-25",
        "E": "6条1項", "F": "架空の非掲載自由記述", "G": "2026-11-05", "H": "～",
        "I": "2027-03-08",
    },
}
SUMMARY = {
    1: {"A": "大規模小売店舗立地法店舗概要"},
    2: {"J": DISPLAYED_DATE},
    3: {"B": "◎新設（5条1項）"},
    4: {"A": "受理番号", "B": "店舗名称", "C": "所在地", "F": "店舗面積（㎡）", "J": "新設予定日"},
    5: {
        "A": "R8-12", "B": "（仮称）テスト大規模店舗", "C": "大阪市此花区テスト町",
        "D": "架空の非掲載設置者", "F": 1900.5, "J": "2027-05-30",
    },
    6: {"B": "◎変更（6条1項、6条2項、附則5条1項）"},
    7: {"A": "受理番号", "F": "変更前", "H": "変更後"},
    8: {"A": "R8-9", "H": "架空の非掲載代表者名"},
}


def license_banner(url):
    return f'<ul lang="ja" class="note mol_ccbytop"><li><a target="_blank" href="{url}">CC-BY4.0</a></li></ul>'


def listing(href=SOURCE_FILE, *, duplicate=False, title="大規模小売店舗立地法(大店立地法)",
            license_url=LICENSE, license_elsewhere=False):
    link = f'<a target="_blank" href="{href}"><span>縦覧一覧</span>（ＸＬＳＸ形式, 12KB）</a>'
    files = f"<ul><li>{link}</li>{f'<li>{link}</li>' if duplicate else ''}</ul>"
    banner = license_banner(license_url) if license_url else ""
    elsewhere = f'<div class="mol_attachfileblock">{license_banner(LICENSE)}</div>' if license_elsewhere else ""
    return (
        f'<h1>{title}</h1><div data-section="latest" class="mol_attachfileblock other">'
        f"{files}{banner}</div>{elsewhere}"
    ).encode()


def workbook(main=MAIN, summary=SUMMARY, *, formula="届出書縦覧!N2", second_path="worksheets/sheet2.xml"):
    ns = retail.MAIN_NS[1:-1]
    office = retail.OFFICE_NS[1:-1]
    packages = retail.PACKAGE_NS[1:-1]
    wb = f"""<workbook xmlns="{ns}" xmlns:r="{office}"><sheets>
        <sheet name="届出書縦覧" r:id="rId1" /><sheet name="店舗概要" r:id="rId2" />
        </sheets></workbook>"""
    relationships = f"""<Relationships xmlns="{packages}">
        <Relationship Id="rId1" Type="{office}/worksheet" Target="worksheets/sheet1.xml" />
        <Relationship Id="rId2" Type="{office}/worksheet" Target="{second_path}" />
        </Relationships>"""
    strings = ET.Element(f"{retail.MAIN_NS}sst")

    def xml_sheet(table, *, second_sheet=False):
        root = ET.Element(f"{retail.MAIN_NS}worksheet")
        sheet_data = ET.SubElement(root, f"{retail.MAIN_NS}sheetData")
        for number, contents in table.items():
            row = ET.SubElement(sheet_data, f"{retail.MAIN_NS}row", r=str(number))
            for column, value in contents.items():
                cell = ET.SubElement(row, f"{retail.MAIN_NS}c", r=f"{column}{number}")
                if second_sheet and (column, number) == ("J", 2) and formula is not None:
                    cell.set("t", "str")
                    ET.SubElement(cell, f"{retail.MAIN_NS}f").text = formula
                    ET.SubElement(cell, f"{retail.MAIN_NS}v").text = value
                elif isinstance(value, str) and len(value) == 10 and value[4] == "-":
                    serial = (date.fromisoformat(value) - date(1899, 12, 30)).days
                    ET.SubElement(cell, f"{retail.MAIN_NS}v").text = str(serial)
                elif isinstance(value, str):
                    cell.set("t", "s")
                    ET.SubElement(cell, f"{retail.MAIN_NS}v").text = str(len(strings))
                    item = ET.SubElement(strings, f"{retail.MAIN_NS}si")
                    ET.SubElement(item, f"{retail.MAIN_NS}t").text = value
                    if (column, number) == ("B", 5):
                        annotation = ET.SubElement(item, f"{retail.MAIN_NS}rPh")
                        ET.SubElement(annotation, f"{retail.MAIN_NS}t").text = "非掲載ルビ"
                else:
                    ET.SubElement(cell, f"{retail.MAIN_NS}v").text = str(value)
        return ET.tostring(root)

    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("xl/workbook.xml", wb)
        archive.writestr("xl/_rels/workbook.xml.rels", relationships)
        archive.writestr("xl/worksheets/sheet1.xml", xml_sheet(main))
        archive.writestr("xl/worksheets/sheet2.xml", xml_sheet(summary, second_sheet=True))
        archive.writestr("xl/sharedStrings.xml", ET.tostring(strings))
    return output.getvalue()


class OsakaCityHistoryTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.observed = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)  # Dec 11 in Osaka

    def add(self, content, days=0, page=None):
        with patch.object(retail, "fetch", return_value=content):
            return append_observation(retail.SOURCE_ID, self.root, page or listing(),
                                      self.observed + timedelta(days=days))

    def test_candidate_rechecked_before_artifact_and_public_branch(self):
        dest = self.add(workbook())
        source = retail.SOURCE_ID
        clean = dest.read_bytes()
        extra = json.loads(clean)
        extra["facts"]["notices"][0]["contact"] = "非公開"
        rejected = (json.dumps(extra, ensure_ascii=False, indent=2) + "\n").encode()
        output = self.root / "out"
        plan = review.Review(review.PROJECT_COLLECTOR, "title", (), "main", "update", "c" * 40,
                             None, None, {}, {}, {})
        with patch.object(review, "read_review", return_value=plan), patch.object(review, "collect") as collect:
            collect.return_value = {dest.name: rejected}
            with self.assertRaisesRegex(ValueError, "Invalid Osaka City retail candidate"):
                review.prepare(source, output)
            self.assertFalse(output.exists())
            collect.return_value = {dest.name: clean}
            review.prepare(source, output)
            candidate = output / "observations" / dest.name
            self.assertEqual(candidate.read_bytes(), clean)
            candidate.write_bytes(rejected)
            with patch.object(review, "git") as git, patch.object(review, "remote_git") as remote:
                with self.assertRaisesRegex(ValueError, "Invalid Osaka City retail candidate"):
                    review.publish_candidate(source, output)
                git.assert_not_called()
                remote.assert_not_called()

    def test_rejected_observations_are_held_before_publishing_a_later_edition(self):
        tip = "d" * 40
        plan = review.Review(review.PROJECT_COLLECTOR, "title", (), "main", "update", "c" * 40,
                             tip, None, {}, {}, {"pending": "e" * 40})
        with (patch.dict(os.environ, {"GITHUB_REPOSITORY": "owner/repo"}),
              patch.object(review, "open_pull_requests", return_value=[]) as active,
              patch.object(review, "last_closed_review") as closed):
            closed.return_value = {"merged_at": None, "head": {"sha": tip}}
            with self.assertRaisesRegex(review.UpdateError, "Closed inspection review"):
                review.check_pending_inspection_review(plan)
            closed.return_value = None  # A branch pushed before a failed PR creation can retry.
            review.check_pending_inspection_review(plan)
            active.return_value = [{"number": 123}]
            review.check_pending_inspection_review(plan)
            self.assertEqual(closed.call_count, 2)

    def test_only_changed_facts_are_saved_and_a_failed_check_preserves_history(self):
        first = workbook()
        with self.assertRaises(ValueError):
            self.add(first, -1)
        dest = self.add(first)
        saved = dest.read_bytes()
        record = json.loads(saved)
        self.assertEqual(record["workbook"]["sha256"], hashlib.sha256(first).hexdigest())
        self.assertEqual(record["workbook"]["bytes"], len(first))
        self.assertEqual(record["sourceUpdatedOn"], AS_OF)
        self.assertNotIn("架空の非掲載自由記述", saved.decode())
        self.assertEqual(record["license"], LICENSE)
        verify_facts(retail.SOURCE_ID, record)
        retail.validate_candidate(saved, dest.name)
        for content in (saved.replace(b'"source":', b'"source":"hidden","source":'),
                        saved.replace(b'"workbook":', b'"private":0,"workbook":')):
            with self.assertRaises(ValueError):
                retail.validate_candidate(content, dest.name)
        with self.assertRaises(ValueError):
            retail.validate_candidate(saved, "other.json")
        irrelevant = deepcopy(MAIN)
        irrelevant[6]["F"] = "別の記述"
        self.assertIsNone(self.add(workbook(irrelevant), 1))
        for content in (b"", b"incomplete"):
            with self.assertRaises(ValueError):
                self.add(content, 2)
        self.assertEqual(list(self.root.rglob("*.*")), [dest])
        corrected = deepcopy(MAIN)
        corrected[6]["B"] = "変更後の商業施設"
        second = self.add(workbook(corrected), 3)
        self.assertEqual(dest.read_bytes(), saved)
        self.assertNotEqual(json.loads(second.read_bytes())["facts"], record["facts"])
        self.assertEqual(len(list(dest.parent.iterdir())), 2)
        with self.assertRaisesRegex(ProjectReviewRequired, "inspection changes require review"):
            check_project(retail.SOURCE_ID, "a" * 40, "b" * 40)

    def test_rejects_regressing_edition_and_non_public_or_unverified_fields(self):
        first = self.add(workbook())
        main, summary = deepcopy(MAIN), deepcopy(SUMMARY)
        main[2]["N"] = summary[2]["J"] = "令和8年12月18日現在"
        file = self.add(workbook(main, summary), 7, listing(SOURCE_FILE.replace("11.xlsx", "18.xlsx")))
        self.assertEqual(json.loads(first.read_bytes())["facts"], json.loads(file.read_bytes())["facts"])
        with self.assertRaisesRegex(ValueError, "predates"):
            self.add(workbook(), 8)
        for key, value in (("address", "非公開"), ("license", "別条件"),
                           ("credit", ""), ("sourceUpdatedOn", AS_OF), ("observedAt", "2026-12-16T12:00:00Z")):
            record = json.loads(file.read_bytes())
            record[key] = value
            with self.assertRaises(ValueError):
                verify_facts(retail.SOURCE_ID, record)
        for key, value in (("freeText", "非公開"), ("sha256", ""), ("bytes", True),
                           ("url", "https://example.org/ju_20261218.xlsx")):
            record = json.loads(file.read_bytes())
            record["workbook"][key] = value
            with self.assertRaises(ValueError):
                verify_facts(retail.SOURCE_ID, record)

    def test_http_guards_run_before_collection(self):
        url = retail.workbook_url(listing())
        with self.assertRaises(ValueError):
            retail.NoRedirect().redirect_request(None, None, 302, None, {}, url)
        with patch.object(retail, "build_opener") as opener:
            with self.assertRaises(ValueError):
                retail.fetch("https://example.org/ju_20261211.xlsx")
            opener.assert_not_called()
            response = opener.return_value.open.return_value.__enter__.return_value
            response.status = 200
            response.geturl.return_value = url
            response.read.return_value = b"data"
            for mime, size in (("text/html", "4"), (retail.XLSX, "5"),
                               (retail.XLSX, str(retail.MAX_WORKBOOK_BYTES + 1))):
                response.headers = Message()
                response.headers["Content-Type"] = mime
                response.headers["Content-Length"] = size
                with self.assertRaises(ValueError):
                    retail.fetch(url)
            response.headers.replace_header("Content-Length", "4")
            self.assertEqual(retail.fetch(url), b"data")


class OsakaCityRetailTest(unittest.TestCase):
    def test_only_extracts_allowed_fields_and_preserves_store_name(self):
        facts, as_of = retail.extract(listing(), workbook())
        self.assertEqual(as_of, AS_OF)
        self.assertEqual(facts, {"notices": [
            {
                "noticeId": "R8-9", "storeName": "サンプル商業施設", "wardName": "阿倍野区",
                "wardCode": "27119", "lawArticle": "6条1項", "filedOn": "2026-09-25",
                "inspectionStartsOn": "2026-11-05", "inspectionEndsOn": "2027-03-08",
            },
            {
                "noticeId": "R8-12", "storeName": "（仮称）テスト大規模店舗", "wardName": "此花区",
                "wardCode": "27104", "lawArticle": "5条1項", "filedOn": "2026-10-02",
                "inspectionStartsOn": "2026-10-16", "inspectionEndsOn": "2027-02-16",
                "storeAreaM2": 1900.5, "plannedOpeningOn": "2027-05-30",
            },
        ]})

    def test_same_notice_can_keep_its_new_name_in_a_later_observation(self):
        main = deepcopy(MAIN)
        main[2]["N"] = "令和8年12月18日現在"
        main[6]["B"] = "サンプル商業施設の新名称"
        summary = deepcopy(SUMMARY)
        summary[2]["J"] = main[2]["N"]
        original, _ = retail.extract(listing(), workbook())
        later, _ = retail.extract(listing(SOURCE_FILE.replace("11.xlsx", "18.xlsx")), workbook(main, summary))
        self.assertEqual(original["notices"][0]["noticeId"], later["notices"][0]["noticeId"])
        self.assertNotEqual(original["notices"][0]["storeName"], later["notices"][0]["storeName"])

    def test_current_workbook_link_is_tightly_scoped(self):
        self.assertEqual(
            retail.workbook_url(listing()),
            "https://www.city.osaka.lg.jp/keizaisenryaku/cmsfiles/contents/0000373/373985/ju_20261211.xlsx",
        )
        for index in (
            listing(duplicate=True), listing(title="別ページ"),
            listing(SOURCE_FILE + "?download=yes"), listing(SOURCE_FILE.replace("1211", "0231")),
            listing("https://example.invalid/" + SOURCE_FILE[2:]),
            listing(SOURCE_FILE.replace("./", "./sub/../")), b" " * (retail.MAX_HTML_BYTES + 1),
        ):
            with self.subTest(index=index[:90]), self.assertRaises(ValueError):
                retail.workbook_url(index)

    def test_license_must_match_the_workbook_attachment_block(self):
        expected = retail.workbook_url(listing())
        for url in (
            "https://creativecommons.org/licenses/by/4.0/",
            "https://creativecommons.org/licenses/by/4.0/deed.en",
        ):
            self.assertEqual(retail.workbook_url(listing(license_url=url, license_elsewhere=True)), expected)
        for url in (
            None, LICENSE.replace("/by/", "/by-nc/"), LICENSE.replace("/4.0/", "/3.0/"),
            LICENSE.replace("creativecommons.org", "creativecommons.org.example.invalid"),
        ):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "Missing CC BY 4.0"):
                retail.workbook_url(listing(license_url=url, license_elsewhere=True))

    def test_unexpected_input_is_rejected_without_printing_source_details(self):
        for number, column, value in (
            (2, "N", "令和8年12月10日現在"),
            (3, "C", "未知の見出し"),
            (5, "A", ""),
            (5, "A", "R8-9"),
            (5, "C", "架空の非掲載住所"),
            (5, "E", "架空の非掲載自由記述"),
            (5, "I", ""),
            (5, "I", "2026-12-10"),
        ):
            main = deepcopy(MAIN)
            main[number][column] = value
            with self.subTest(row=number, column=column), self.assertRaises(ValueError) as failure:
                retail.extract(listing(), workbook(main))
            self.assertNotIn("非掲載", str(failure.exception))
        with self.assertRaises(ValueError):
            retail.extract(listing(), workbook({i: row for i, row in MAIN.items() if i <= 4}))
        with self.assertRaises(ValueError):
            retail.extract(listing(), workbook(formula="架空の異なる数式"))
        with self.assertRaises(ValueError):
            retail.extract(listing(), workbook(second_path="../another.xml"))
        with self.assertRaises(ValueError):
            retail.extract(listing(), b"html")
        with self.assertRaises(ValueError):
            retail.extract(listing(), b"PK\x03\x04" * retail.MAX_WORKBOOK_BYTES)

    def test_missing_new_store_summary_is_not_published(self):
        for column, value in (
            ("A", "R8-13"), ("B", "相違する店舗名"), ("C", "大阪市北区テスト町"),
            ("F", ""), ("F", "1,900㎡くらい"), ("J", ""),
        ):
            summary = deepcopy(SUMMARY)
            summary[5][column] = value
            with self.subTest(column=column), self.assertRaises(ValueError):
                retail.extract(listing(), workbook(summary=summary))

    def test_offline_validation_rejects_unapproved_public_fields(self):
        facts, _ = retail.extract(listing(), workbook())
        facts["notices"][0]["storeAreaM2"] = 1900
        with self.assertRaises(ValueError):
            retail.validate_facts(facts, AS_OF)
        del facts["notices"][0]["storeAreaM2"]
        facts["notices"][0]["wardCode"] = "27100"
        with self.assertRaises(ValueError):
            retail.validate_facts(facts, AS_OF)

    def test_contact_details_in_store_name_are_rejected_without_disclosure(self):
        facts, _ = retail.extract(listing(), workbook())
        for name in (
            "非掲載テスト 電話： (06) 0000-0000",
            "非掲載テスト ０９０‐００００‐００００",
            "非掲載テスト contact@example.invalid",
            "非掲載テスト https://example.invalid",
            "非掲載テスト 代表取締役 テスト担当",
            "非掲載テスト 代表　テスト担当",
            "非掲載テスト 大阪市此花区仮想町三丁目１番１号",
            "非掲載テスト 大阪市此花区仮想町三丁目",
            "仮姓　仮名",
            "非掲載テスト 大阪市此花区仮想町２－０－０",
        ):
            main = deepcopy(MAIN)
            main[6]["B"] = name
            with self.subTest(detail_case=name.split()[-1]), self.assertRaises(ValueError) as failure:
                retail.extract(listing(), workbook(main))
            self.assertNotIn("非掲載", str(failure.exception))
            facts["notices"][0]["storeName"] = name
            with self.assertRaises(ValueError):
                retail.validate_facts(facts, AS_OF)

    def test_retail_name_may_include_at_mark_or_neighbourhood(self):
        main = deepcopy(MAIN)
        main[6]["B"] = "＠サンプル 東京都仮想区三丁目店"
        facts, _ = retail.extract(listing(), workbook(main))
        self.assertEqual(facts["notices"][0]["storeName"], main[6]["B"])


if __name__ == "__main__":
    unittest.main()
