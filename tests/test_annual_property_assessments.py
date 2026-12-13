from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from shutil import copyfile
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from xml.etree import ElementTree
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import annual_property_assessments as annual
import publish_property_assessments as assessments
from source_update_errors import ManualReview, PublicationPending, RetrySource


LAND = "/main_content/123456781.xlsx"
BUILDING = "/main_content/123456782.xlsx"
NATIONAL_BUILDING = "/main_content/123456780.xlsx"


def catalog(*years):
    links = "".join(f'<li><a href="{assessments.source_page(year)}">令和{year - 2018}年度　{assessments.SURVEY}</a></li>'
                    for year in years)
    return f"<h3>{assessments.SURVEY}</h3><ul>{links}</ul>".encode("cp932")


def release(year, land=None, building=None, national=None):
    groups = []
    for label, url in (("土地", land), ("家屋", building)):
        if url is not None:
            groups.append(f'<li>{label}<ul><li><a href="{url}">2. 総括表<img alt="EXCEL" /></a></li></ul></li>')
    national_link = f'<li>家屋<ol><li><a href="{national}">総括表</a></li></ol></li>' if national else ""
    return (f"<h1>令和{year - 2018}年度　{assessments.SURVEY}</h1>"
            '<ol><li>土地<ul><li><a href="/main_content/123456789.xlsx">総括表</a></li></ul></li>'
            + national_link + '</ol><h2>市町村別内訳（※）</h2><ol>' + "".join(groups) + "</ol>").encode("cp932")


def national_workbook(*, unit="（㎡）", floor_area=8_947_659_805):
    worksheet_ns = assessments.XLSX_NS.strip("{}")
    relationship_ns = assessments.REL_NS.strip("{}")
    headings = {"A1": "２ 総 括 表", "F3": "全 国 計", "C6": "棟数", "D6": "床面積", "E6": "決定価格",
                "D8": unit, "E8": "（千円）", "A15": "計", "B15": "総数"}
    strings, cells = [], []
    for address, text in headings.items():
        cells.append(f'<c r="{address}" t="s"><v>{len(strings)}</v></c>')
        strings.append(f"<si><t>{text}</t></si>")
    for address, number in (("C15", 58_753_992), ("D15", floor_area), ("E15", 324_603_724_882)):
        cells.append(f'<c r="{address}"><v>{number}</v></c>')
    output = BytesIO()
    with ZipFile(output, "w") as book:
        book.writestr("xl/workbook.xml", f'<workbook xmlns="{worksheet_ns}" xmlns:r="{relationship_ns}">'
                      '<sheets><sheet name="全国計～町村計" r:id="rId1"/></sheets></workbook>')
        book.writestr("xl/_rels/workbook.xml.rels", '<Relationships>'
                      '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        book.writestr("xl/sharedStrings.xml", f'<sst xmlns="{worksheet_ns}">{"".join(strings)}</sst>')
        book.writestr(assessments.SHEET_PATH, f'<worksheet xmlns="{worksheet_ns}">'
                      f'<sheetData><row>{"".join(cells)}</row></sheetData></worksheet>')
    return output.getvalue()


def next_year_workbook(data, fiscal_year=2026, *, floor_area_heading="床面積（㎡）", floor_area_factor=1, blank_land=False):
    output = BytesIO()
    with ZipFile(BytesIO(data)) as original, ZipFile(output, "w") as retitled:
        for member in original.infolist():
            body = original.read(member)
            if member.filename == "xl/workbook.xml":
                body = body.replace(b"R7", f"R{fiscal_year - 2018}".encode("ascii"))
            elif member.filename == "xl/sharedStrings.xml":
                body = body.replace("<t>床面積</t>".encode(), f"<t>{floor_area_heading}</t>".encode())
            elif member.filename == assessments.SHEET_PATH and (floor_area_factor != 1 or blank_land):
                sheet = ElementTree.fromstring(body)
                namespace = sheet.tag.removesuffix("worksheet")
                for row in sheet.findall(f".//{namespace}row"):
                    if int(row.attrib["r"]) <= 3:
                        continue
                    for cell in row.findall(f"{namespace}c"):
                        column = cell.attrib["r"].rstrip("0123456789")
                        value = cell.find(f"{namespace}v")
                        if value is not None and blank_land and column in ("G", "J", "M"):
                            cell.remove(value)
                        elif value is not None and floor_area_factor != 1 and column == "G":
                            value.text = str(int(value.text) * floor_area_factor)
                body = ElementTree.tostring(sheet, encoding="utf-8")
            retitled.writestr(member, body)
    return output.getvalue()


class AnnualPropertyAssessmentsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.retained = json.loads((ROOT / annual.RAW / "manifest.json").read_bytes())
        cls.retained["sources"] = [entry for entry in cls.retained["sources"] if entry["year"] <= 2025]
        cls.latest = cls.retained["sources"][-1]
        cls.latest_land = (ROOT / annual.RAW / cls.latest["archive"]).read_bytes()
        cls.latest_building = (ROOT / annual.RAW / cls.latest["buildings"]["archive"]).read_bytes()
        cls.next_land = next_year_workbook(cls.latest_land)
        cls.next_building = next_year_workbook(cls.latest_building)

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name) / "repo"
        self.stage = Path(directory.name) / "stage"
        raw = self.repo / annual.RAW
        raw.mkdir(parents=True)
        self.manifest_path = raw / "manifest.json"
        self.manifest_path.write_text(json.dumps(self.retained, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.responses = {
            annual.INDEX: catalog(2025, 2024, 2023),
            self.latest["source"]: release(2025, self.latest["archiveSource"], self.latest["buildings"]["archiveSource"]),
            self.latest["archiveSource"]: self.latest_land,
            self.latest["buildings"]["archiveSource"]: self.latest_building,
        }
        self.fetch = self.enterContext(patch.object(annual, "download", side_effect=self.download))

    def download(self, opener, url, **kwargs):
        if url not in self.responses:
            self.fail(f"Unexpected request to {url}")
        return self.responses[url]

    def new_release(self, *, land=LAND, building=BUILDING, national=None):
        self.responses.update({
            annual.INDEX: catalog(2026, 2025, 2024),
            assessments.source_page(2026): release(2026, land, building, national),
            assessments.MIC + LAND: self.next_land,
            assessments.MIC + BUILDING: self.next_building,
        })

    def test_unchanged_reads_only_the_manifest_and_latest_official_pair(self):
        self.assertIsNone(annual.check(self.repo))
        self.assertEqual([call.args[1] for call in self.fetch.call_args_list], list(self.responses))
        self.assertFalse(self.stage.exists())

    def test_unit_omission_uses_and_archives_the_official_national_totals(self):
        self.new_release(national=NATIONAL_BUILDING)
        building = next_year_workbook(self.latest_building, floor_area_heading="床面積")
        self.responses[assessments.MIC + BUILDING] = building
        national = self.responses[assessments.MIC + NATIONAL_BUILDING] = national_workbook()
        manifest_bytes = self.manifest_path.read_bytes()
        candidate = annual.check(self.repo)
        self.assertEqual(candidate["through"], 2026)
        self.assertEqual(candidate["retainedManifestSha256"], sha256(manifest_bytes).hexdigest())
        entry, = candidate["sources"]
        self.assertEqual(entry["archiveSha256"], sha256(self.next_land).hexdigest())
        self.assertEqual(entry["buildings"]["archiveSha256"], sha256(building).hexdigest())
        self.assertTrue(next(call for call in self.fetch.call_args_list
                             if call.args[1] == assessments.MIC + NATIONAL_BUILDING).kwargs["pending"])
        evidence = entry["buildings"]["nationalVerification"]
        self.assertEqual(evidence["archive"], "2026-table-22-national.xlsx")
        self.assertEqual(evidence["archiveSha256"], sha256(national).hexdigest())
        for old in self.retained["sources"]:
            for archive in (old, old["buildings"]):
                file = annual.RAW / archive["archive"]
                copyfile(ROOT / file, self.repo / file)
        annual.prepare(self.repo, self.stage, json.loads(json.dumps(candidate)))
        self.assertEqual(self.manifest_path.read_bytes(), manifest_bytes)
        restored = assessments.source_entries(self.stage / annual.RAW)
        self.assertEqual(restored, self.retained["sources"] + candidate["sources"])
        self.assertEqual((self.stage / annual.RAW / entry["archive"]).read_bytes(), self.next_land)
        self.assertEqual((self.stage / annual.RAW / entry["buildings"]["archive"]).read_bytes(), building)
        self.assertEqual((self.stage / annual.RAW / evidence["archive"]).read_bytes(), national)
        output = self.stage / annual.PUBLISHED
        index = json.loads((output / "current.json").read_bytes())
        self.assertEqual(index["years"], list(range(2016, 2027)))
        self.assertEqual(index["through"], 2026)
        self.assertEqual(index["yearlyVerification"][-1]["areaCount"], 1719)
        published = ROOT / annual.PUBLISHED
        old_index = json.loads((published / "current.json").read_bytes())
        self.assertEqual(index["yearlyVerification"][:-1],
                         [record for record in old_index["yearlyVerification"] if record["year"] <= 2025])
        added = 0
        for path in (output / "areas").glob("*.json"):
            rows = json.loads(path.read_bytes())["annual"]
            historical = json.loads((published / "areas" / path.name).read_bytes())["annual"]
            self.assertEqual([row for row in rows if row["year"] <= 2025],
                             [row for row in historical if row["year"] <= 2025])
            if rows[-1]["year"] == 2026:
                self.assertEqual(rows[-1], {**rows[-2], "year": 2026})
                added += 1
        self.assertEqual(added, 1719)
        self.assertIsNone(annual.check(self.stage))
        self.responses[assessments.MIC + NATIONAL_BUILDING] = national_workbook(floor_area=8_947_659_806)
        with self.assertRaisesRegex(ManualReview, "retained MIC workbook was replaced"):
            annual.check(self.stage)

    def test_incomplete_release_is_pending(self):
        for land, building in ((None, None), (None, BUILDING), (LAND, None)):
            with self.subTest(land=land, building=building):
                self.new_release(land=land, building=building)
                with self.assertRaisesRegex(PublicationPending, "has not published both"):
                    annual.check(self.repo)

    def test_discovers_multiple_contiguous_years_in_ascending_order(self):
        self.new_release()
        later_land = "/main_content/123456783.xlsx"
        later_building = "/main_content/123456784.xlsx"
        self.responses.update({
            annual.INDEX: catalog(2027, 2025, 2026),
            assessments.source_page(2027): release(2027, later_land, later_building),
            assessments.MIC + later_land: next_year_workbook(self.latest_land, 2027),
            assessments.MIC + later_building: next_year_workbook(self.latest_building, 2027),
        })
        candidate = annual.check(self.repo)
        self.assertEqual(candidate["through"], 2027)
        self.assertEqual([entry["year"] for entry in candidate["sources"]], [2026, 2027])

    def test_changed_published_href_or_same_url_content_requires_review(self):
        href = self.latest["archiveSource"]
        self.responses[self.latest["source"]] = release(2025, LAND, self.latest["buildings"]["archiveSource"])
        with self.assertRaisesRegex(ManualReview, "workbook links changed"):
            annual.check(self.repo)
        self.responses[self.latest["source"]] = release(2025, href, self.latest["buildings"]["archiveSource"])
        self.responses[href] = bytes([self.latest_land[0] ^ 1]) + self.latest_land[1:]
        with self.assertRaisesRegex(ManualReview, "workbook was replaced"):
            annual.check(self.repo)

    def test_year_gap_or_mismatched_page_and_worksheet_require_review(self):
        self.responses[annual.INDEX] = catalog(2027, 2025, 2024)
        with self.assertRaisesRegex(ManualReview, "missing a year"):
            annual.check(self.repo)
        self.new_release()
        self.responses[assessments.source_page(2026)] = release(2027, LAND, BUILDING)
        with self.assertRaisesRegex(ManualReview, "fiscal year in the page title"):
            annual.check(self.repo)
        self.new_release()
        self.responses[assessments.MIC + LAND] = self.latest_land
        with self.assertRaisesRegex(ManualReview, "fiscal year in worksheet"):
            annual.check(self.repo)

    def test_untrusted_href_and_invalid_workbook_require_review(self):
        self.new_release(land="https://example.invalid/main_content/123456781.xlsx")
        with self.assertRaisesRegex(ManualReview, "unexpected municipal table link"):
            annual.check(self.repo)
        self.new_release(land="https://[invalid/main_content/123456781.xlsx")
        with self.assertRaisesRegex(ManualReview, "invalid published link"):
            annual.check(self.repo)
        self.new_release()
        self.responses[assessments.MIC + LAND] = b"not a workbook"
        with self.assertRaisesRegex(ManualReview, "not a zip file"):
            annual.check(self.repo)
        self.new_release()
        self.responses[assessments.MIC + LAND] = self.next_building
        with self.assertRaisesRegex(ManualReview, "unexpected table title"):
            annual.check(self.repo)

    def test_future_floor_area_requires_a_confirmed_unit(self):
        self.new_release()
        for heading, error in (("床面積", "floor area unit is missing"), ("床面積（千㎡）", "headings or units")):
            with self.subTest(heading=heading):
                self.responses[assessments.MIC + BUILDING] = next_year_workbook(self.latest_building,
                                                                               floor_area_heading=heading)
                with self.assertRaisesRegex(ManualReview, error):
                    annual.check(self.repo)

    def test_national_evidence_requires_explicit_square_metres_and_equal_totals(self):
        self.new_release(national=NATIONAL_BUILDING)
        self.responses[assessments.MIC + BUILDING] = next_year_workbook(self.latest_building, floor_area_heading="床面積")
        self.responses[assessments.MIC + NATIONAL_BUILDING] = national_workbook(unit="（千㎡）")
        with self.assertRaisesRegex(ManualReview, "national table does not confirm"):
            annual.check(self.repo)
        self.responses[assessments.MIC + NATIONAL_BUILDING] = national_workbook(floor_area=8_947_659_806)
        with self.assertRaisesRegex(ManualReview, "municipal building totals differ"):
            annual.check(self.repo)

    def test_all_land_totals_missing_or_nationwide_floor_area_scaled_require_review(self):
        self.new_release()
        self.responses[assessments.MIC + LAND] = next_year_workbook(self.latest_land, blank_land=True)
        with self.assertRaisesRegex(ManualReview, r"land\.areaM2 has no positive nationwide total"):
            annual.check(self.repo)
        self.new_release()
        self.responses[assessments.MIC + BUILDING] = next_year_workbook(self.latest_building, floor_area_factor=1000)
        with self.assertRaisesRegex(ManualReview, r"buildings\.floorAreaM2 nationwide total differs"):
            annual.check(self.repo)

    def test_prepare_rediscovers_the_official_candidate_before_writing(self):
        self.new_release()
        candidate = annual.check(self.repo)
        candidate["sources"][0]["archiveSource"] = "https://example.invalid/modified.xlsx"
        with self.assertRaisesRegex(RetrySource, "changed since discovery"):
            annual.prepare(self.repo, self.stage, candidate)
        self.assertFalse(self.stage.exists())


class AnnualPropertyAssessmentsDownloadTest(unittest.TestCase):
    def test_distinguishes_pending_http_not_found_transient_and_redirect(self):
        opener = Mock()
        for code, pending, category in ((404, False, ManualReview), (404, True, PublicationPending), (503, False, RetrySource),
                                        (302, False, ManualReview), (403, False, ManualReview)):
            with self.subTest(code=code, pending=pending):
                opener.open.side_effect = HTTPError(annual.INDEX, code, "test response", {}, None)
                with self.assertRaises(category):
                    annual.download(opener, annual.INDEX, pending=pending)
        with self.assertRaises(ManualReview):
            annual.download(opener, "https://example.invalid/redirected")
        self.assertIsNone(annual.NoRedirect().redirect_request(None, None, 302, "", None, "https://example.invalid"))


if __name__ == "__main__":
    unittest.main()
