from html import escape
from io import BytesIO
import json
from pathlib import Path
from shutil import copyfile
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from xml.etree import ElementTree as XML
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import annual_property_tax_receipts as annual
from source_update_errors import ManualReview, PublicationPending, RetrySource


REPO = Path(__file__).resolve().parents[1]
BASELINE = 2025
NEXT = BASELINE + 1
XNS = annual.receipts.XLSX_NS
DRAWING = annual.receipts.DRAWING_NS
NATIONAL_FORM = "調査表様式（00表～21表）"
TOKYO_FORM = "調査表様式（52表～73表）"


def catalog(year, table, cards):
    query = annual.catalog_query(year, table)
    filter_json = escape(json.dumps(query), quote=True)
    rows = []
    for number, title, table_id in cards:
        details = escape("/stat-search/files?" + urlencode({**query, "stat_infid": table_id}), quote=True)
        rows.append(f"""
        <article class="stat-dataset_list-item">
          <li class="stat-dataset_list-detail-item"><span>表番号&nbsp;</span><span>{number}</span></li>
          <li class="stat-dataset_list-detail-item">
            <a href="{details}" data-key="uid" data-value="{table_id}">{title}</a>
            <div><span>調査年月</span>{year + 1}年</div>
            <div><span>公開（更新）日</span>{year + 1}-11-27</div>
            <a class="js-dl" data-file_type="EXCEL" data-file_id="{table_id}" data-release_count="1"
               href="/stat-search/file-download?statInfId={table_id}&amp;fileKind=0">EXCEL</a>
          </li>
        </article>""")
    result = ('<ul class="stat-dataset_list-header"></ul>' + "".join(rows)) if rows else (
        f'<span class="js-total_resource">0</span><div class="stat-reset_filter">{annual.EMPTY_LIST}</div>')
    return f"""<!doctype html><html><body>
      <ul><li hreflang="en" data-drupal-link-system-path="stat-search/files"
        data-drupal-link-query="{filter_json}"></li></ul>
      {result}<span id="functionId">disp_toukeih</span>
      </body></html>""".encode()


def form(table, unit="千円", row_29="都市計画税"):
    result = BytesIO()
    workbook = XML.Element(f"{XNS}workbook")
    XML.SubElement(workbook, f"{XNS}sheet", {"name": table, f"{annual.receipts.REL_NS}id": "rId1"})
    sheet = XML.Element(f"{XNS}worksheet")
    XML.SubElement(sheet, f"{XNS}drawing", {f"{annual.receipts.REL_NS}id": "rId1"})
    strings = XML.Element(f"{XNS}sst")
    cells = {
        "AF4": "令和８年度", "J8": table, "AG8": f"(単位：{unit})",
        "S9": "(1)", "X9": "(6)", "S11": "現年課税分", "X11": "現年課税分",
        "T10": "調定済額", "X10": "収入済額", "G23": "純固定資産税",
        "H24": "土地", "H25": "家屋", "H26": "償却資産",
        ("V6" if table == "06" else "U6"): annual.MUNICIPAL_TITLE if table == "06" else annual.TOKYO_TITLE,
    }
    for row_id in annual.receipts.ROW_NAMES:
        row_index = int(row_id) + 13
        cells[f"Q{row_index}"], cells[f"R{row_index}"] = row_id
    for index, (position, label) in enumerate(cells.items()):
        XML.SubElement(XML.SubElement(strings, f"{XNS}si"), f"{XNS}t").text = label
        cell = XML.SubElement(sheet, f"{XNS}c", {"r": position, "t": "s"})
        XML.SubElement(cell, f"{XNS}v").text = str(index)

    drawing = XML.Element(f"{DRAWING}wsDr")
    for column, row, label in ((5, 41, row_29), (6, 42, "土地"), (6, 43, "家屋")):
        anchor = XML.SubElement(drawing, f"{DRAWING}twoCellAnchor")
        origin = XML.SubElement(anchor, f"{DRAWING}from")
        XML.SubElement(origin, f"{DRAWING}col").text = str(column)
        XML.SubElement(origin, f"{DRAWING}row").text = str(row)
        XML.SubElement(anchor, f"{annual.receipts.ART_NS}t").text = label

    with ZipFile(result, "w", ZIP_DEFLATED) as zip_file:
        for path, root in (("xl/workbook.xml", workbook), ("xl/worksheets/sheet1.xml", sheet),
                           ("xl/sharedStrings.xml", strings), ("xl/drawings/drawing1.xml", drawing)):
            zip_file.writestr(path, XML.tostring(root))
        zip_file.writestr("xl/_rels/workbook.xml.rels",
                          '<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        zip_file.writestr("xl/worksheets/_rels/sheet1.xml.rels",
                          '<Relationships><Relationship Id="rId1" Target="../drawings/drawing1.xml"/></Relationships>')
    return result.getvalue()


def roll_workbook(path):
    result = BytesIO()
    with ZipFile(path) as existing, ZipFile(result, "w", ZIP_DEFLATED, compresslevel=1) as workbook:
        for member in existing.namelist():
            data = existing.read(member)
            if member == "xl/workbook.xml":
                data = data.replace(b'name="2025', b'name="2026')
            elif member == "xl/sharedStrings.xml":
                data = data.replace(b">2025<", b">2026<")
            workbook.writestr(member, data)
    return result.getvalue()


class AnnualPropertyTaxReceiptsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.baseline = annual.read_state(REPO)
        cls.baseline["sources"] = [record for record in cls.baseline["sources"] if record["year"] <= BASELINE]
        cls.retained = cls.baseline["sources"][-1]
        cls.cards = {}
        cls.latest = {}
        for table in annual.SCOPES:
            cls.cards[table] = []
            for entry in cls.retained["parts"]:
                if entry["tableNumber"] != table:
                    continue
                table_id = entry["statisticalTableId"]
                cls.cards[table].append((table, annual.TITLES[table, entry["part"]], table_id))
                cls.latest[entry["archiveSource"]] = (REPO / annual.RAW / entry["archive"]).read_bytes()
        cls.next_cards = {
            "06": [("06", annual.TITLES["06", 1], "000099999001"), ("06", annual.TITLES["06", 2], "000099999002"),
                   ("-", NATIONAL_FORM, "000099999003")],
            "52": [("52", annual.TITLES["52", 1], "000099999004"), ("-", TOKYO_FORM, "000099999005")],
        }

    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.repo = Path(root.name)
        raw = self.repo / annual.RAW
        raw.mkdir(parents=True)
        (raw / "manifest.json").write_text(json.dumps(self.baseline), encoding="utf-8")
        self.responses = dict(self.latest)
        for table, cards in self.cards.items():
            self.responses[annual.catalog_url(BASELINE, table)] = catalog(BASELINE, table, cards)
            self.responses[annual.catalog_url(NEXT, table)] = catalog(NEXT, table, [])
        read_official = annual.read_official

        def respond(url, *args, **kwargs):
            response = self.responses[url]
            if isinstance(response, HTTPError):
                with patch.object(annual, "build_opener") as build:
                    build.return_value.open.side_effect = response
                    return read_official(url, *args, **kwargs)
            return response

        official = patch.object(annual, "read_official", side_effect=respond)
        self.addCleanup(official.stop)
        official.start()

    def catalog_next_release(self):
        for table, cards in self.next_cards.items():
            self.responses[annual.catalog_url(NEXT, table)] = catalog(NEXT, table, cards)
        for key, table_id in zip(annual.receipts.SOURCE_PARTS, ("000099999001", "000099999002", "000099999004")):
            year_file = annual.receipts.source_name(BASELINE, *key, True)
            self.responses[annual.receipts.source_urls(table_id, True)["archiveSource"]] = roll_workbook(
                REPO / annual.RAW / year_file)
        for table, table_id in (("06", "000099999003"), ("52", "000099999005")):
            self.responses[annual.receipts.source_urls(table_id, True)["archiveSource"]] = form(table)

    def test_confirmed_unpublished_with_only_a_local_manifest(self):
        self.assertIsNone(annual.check(self.repo))
        self.assertEqual([p.name for p in (self.repo / annual.RAW).iterdir()], ["manifest.json"])

    def test_partial_publication_and_mismatched_listing(self):
        municipal = annual.catalog_url(NEXT, "06")
        self.responses[municipal] = catalog(NEXT, "06", self.next_cards["06"])
        with self.assertRaisesRegex(PublicationPending, "publication is incomplete"):
            annual.check(self.repo)
        self.responses[municipal] = catalog(NEXT - 1, "06", [])
        with self.assertRaisesRegex(ManualReview, "unrecognized e-Stat listing"):
            annual.check(self.repo)
        self.responses[municipal] = catalog(NEXT, "06", [("06", "another title", "000099999001")])
        with self.assertRaisesRegex(ManualReview, "unrecognized position or title"):
            annual.check(self.repo)

    def test_download_on_a_different_host_is_rejected(self):
        municipal = annual.catalog_url(BASELINE, "06")
        self.responses[municipal] = self.responses[municipal].replace(
            b'href="/stat-search/file-download', b'href="https://example.com/stat-search/file-download')
        with self.assertRaisesRegex(ManualReview, "Unexpected e-Stat link"):
            annual.check(self.repo)

    def test_corrected_retained_bytes_require_manual_review(self):
        url = self.retained["parts"][0]["archiveSource"]
        self.responses[url] += b"correction"
        with self.assertRaisesRegex(ManualReview, "changed the bytes of retained"):
            annual.check(self.repo)

    def test_missing_retained_download_and_missing_catalog_require_manual_review(self):
        for url in (self.retained["parts"][0]["archiveSource"], annual.catalog_url(NEXT, "06")):
            with self.subTest(url=url), patch.dict(self.responses, {url: HTTPError(url, 404, "", {}, None)}):
                with self.assertRaisesRegex(ManualReview, "HTTP 404"):
                    annual.check(self.repo)

    def test_listed_new_downloads_returning_404_are_pending_and_retryable(self):
        for table, cards in self.next_cards.items():
            self.responses[annual.catalog_url(NEXT, table)] = catalog(NEXT, table, cards)
        for table, table_id in (("06", "000099999003"), ("52", "000099999005")):
            self.responses[annual.receipts.source_urls(table_id, True)["archiveSource"]] = form(table)
        for table_id in ("000099999003", "000099999001"):
            url = annual.receipts.source_urls(table_id, True)["archiveSource"]
            with self.subTest(table_id=table_id), patch.dict(self.responses, {url: HTTPError(url, 404, "", {}, None)}):
                with self.assertRaisesRegex(PublicationPending, "listed the file"):
                    annual.check(self.repo)
                stage = self.repo / "stage"
                with self.assertRaisesRegex(RetrySource, "became incomplete"):
                    annual.prepare(self.repo, stage, {"year": NEXT})
                self.assertFalse(stage.exists())

    def test_survey_form_proves_units_and_both_tax_labels(self):
        for table in annual.SCOPES:
            annual.receipts.verify_form(NEXT, table, form(table))
            with self.assertRaisesRegex(ValueError, "year, unit or amount columns changed"):
                annual.receipts.verify_form(NEXT, table, form(table, unit="円"))
            with self.assertRaisesRegex(ValueError, "tax label changed at row 29"):
                annual.receipts.verify_form(NEXT, table, form(table, row_29="水利地益税"))

    def test_check_then_prepare_every_area_and_preserve_retained_history(self):
        self.catalog_next_release()
        candidate = annual.check(self.repo)
        self.assertEqual(candidate["year"], NEXT)
        self.assertEqual(len(candidate["source"]["parts"]), 3)
        self.assertEqual(len(candidate["source"]["forms"]), 2)
        self.assertEqual(json.loads(json.dumps(candidate)), candidate)
        raw = self.repo / annual.RAW
        for source in self.baseline["sources"]:
            for entry in source["parts"]:
                copyfile(REPO / annual.RAW / entry["archive"], raw / entry["archive"])
        staged = self.repo / "stage"
        annual.prepare(self.repo, staged, candidate)
        retained_sources = annual.read_state(staged)["sources"]
        self.assertEqual(retained_sources[:-1], self.baseline["sources"])
        new_source = retained_sources[-1]
        archived = staged / annual.RAW
        self.assertEqual([entry["archive"] for entry in new_source["forms"]],
                         ["2026-form-06.xlsx", "2026-form-52.xlsx"])
        for entry in new_source["forms"]:
            self.assertEqual((archived / entry["archive"]).read_bytes(), self.responses[entry["archiveSource"]])
        for archive in raw.glob("*"):
            if archive.name != "manifest.json":
                self.assertEqual((staged / annual.RAW / archive.name).read_bytes(), archive.read_bytes())
        pub = staged / annual.PUBLISHED
        result = json.loads((pub / "current.json").read_bytes())
        self.assertEqual(result["years"], list(range(2015, NEXT + 1)))
        self.assertEqual(len(result["areas"]), 1744)
        new = json.loads((pub / "areas/27140.json").read_bytes())["annual"]
        old = json.loads((REPO / annual.PUBLISHED / "areas/27140.json").read_bytes())["annual"]
        self.assertEqual(new[:-1], [row for row in old if row["year"] <= BASELINE])
        self.assertEqual(new[-1], {**new[-2], "year": NEXT})

        form_entry = new_source["forms"][0]
        form_path = archived / form_entry["archive"]
        form_path.unlink()
        with self.assertRaisesRegex(FileNotFoundError, form_entry["archive"]):
            annual.receipts.build_release(archived, [new_source])
        bad_form = form("06", unit="円")
        form_path.write_bytes(bad_form)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            annual.receipts.build_release(archived, [new_source])
        form_entry.update(annual.identity(bad_form))
        with self.assertRaisesRegex(ValueError, "year, unit or amount columns changed"):
            annual.receipts.build_release(archived, [new_source])
        new_source.pop("forms")
        (archived / "manifest.json").write_text(json.dumps({**self.baseline, "sources": retained_sources}),
                                                 encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "expected the municipal and prefectural survey forms"):
            annual.receipts.source_manifest(archived)

    def test_prepare_rejects_a_stale_candidate_without_writing(self):
        stage = self.repo / "stage"
        with self.assertRaisesRegex(RetrySource, "changed after the source check"):
            annual.prepare(self.repo, stage, {"year": NEXT})
        self.assertFalse(stage.exists())


class EStatResponseTest(unittest.TestCase):
    def test_temporary_network_failure_and_redirect(self):
        url = annual.catalog_url(NEXT, "06")
        with patch.object(annual, "build_opener") as build:
            build.return_value.open.side_effect = URLError("connection reset")
            with self.assertRaises(RetrySource):
                annual.read_official(url, annual.HTML_LIMIT, {"text/html"})
            build.return_value.open.side_effect = HTTPError(url, 302, "Found", {}, BytesIO())
            with self.assertRaisesRegex(ManualReview, "HTTP 302"):
                annual.read_official(url, annual.HTML_LIMIT, {"text/html"})
