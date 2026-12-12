"""Read Osaka City's current large-store inspection workbook."""

from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from io import BytesIO
import json
import math
import re
import unicodedata
from urllib.parse import urljoin
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
import zlib


SOURCE_ID = "osaka-city-retail-inspections"
SOURCE_URL = "https://www.city.osaka.lg.jp/keizaisenryaku/page/0000373985.html"
LICENSE = "https://creativecommons.org/licenses/by/4.0/deed.ja"
CREDIT = "大阪市「大規模小売店舗立地法 届出書縦覧一覧」をもとに街模様が公開項目を抽出・加工"
IDENTITY = {
    "project": "大阪市の大規模小売店舗の届出書縦覧一覧", "areaCodes": ["27100"],
    "publisher": "大阪市", "url": SOURCE_URL, "license": LICENSE, "credit": CREDIT,
}
JAPAN = timezone(timedelta(hours=9))
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
WORKBOOK_URL = re.compile(
    r"https://www\.city\.osaka\.lg\.jp/keizaisenryaku/cmsfiles/contents/"
    r"0000373/373985/ju_([0-9]{8})\.xlsx"
)
CC_BY_4_URL = re.compile(
    r"https://creativecommons\.org/licenses/by/4\.0(?:/|/deed\.[a-z]{2,3}(?:-[a-z]{2})?)?",
    re.IGNORECASE,
)
CONTACT_DETAILS = re.compile(
    r"https?:\s*//|\bwww\.|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|〒"
    r"|代表(?:取締役|社員|者)|(?:事業主|担当者|設置者)氏名|(?:^|\s)代表(?:\s|:)"
    r"|(?:電話(?:番号)?|連絡先|携帯電話|メールアドレス|電子メール|所在地|住所|氏名)\s*:"
    r"|(?<![a-z])(?:tel(?:ephone)?|fax)\s*(?=[:(0-9+])"
    r"|(?<![0-9])(?:0[0-9]{9,10}|(?:\(0[0-9]{1,4}\)[ -]*"
    r"|(?:0[0-9]{1,4}|\+81[ -]*[0-9]{1,4})[ -]+)[0-9]{1,4}[ -]+[0-9]{3,4})(?![0-9])",
    re.IGNORECASE,
)
STREET_ADDRESS = re.compile(
    r"[都道府県市区郡町村][^0-9]{1,24}"
    r"(?:[0-9一二三四五六七八九十]+丁目\s*[0-9一二三四五六七八九十]+"
    r"|[0-9]+\s*(?:番地|番\s*[0-9]+|-\s*[0-9]+))"
)
DASHES = str.maketrans("‐‑‒–—―−ー", "--------")
MAX_HTML_BYTES = 512 * 1024
MAX_WORKBOOK_BYTES = 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 4 * 1024 * 1024
MAX_ROWS = 500
NOTICE_ID = re.compile(r"R([1-9][0-9]?)-([1-9][0-9]{0,3})")
NEW_STORE = "5条1項"
ARTICLES = {
    "新設(5条1項)": NEW_STORE,
    "6条1項": "6条1項",
    "6条2項": "6条2項",
    "6条5項": "6条5項",
    "廃止(6条5項)": "6条5項",
    "附則5条1項": "附則5条1項",
}
WARD_CODES = {
    "都島区": "27102", "福島区": "27103", "此花区": "27104", "西区": "27106",
    "港区": "27107", "大正区": "27108", "天王寺区": "27109", "浪速区": "27111",
    "西淀川区": "27113", "東淀川区": "27114", "東成区": "27115", "生野区": "27116",
    "旭区": "27117", "城東区": "27118", "阿倍野区": "27119", "住吉区": "27120",
    "東住吉区": "27121", "西成区": "27122", "淀川区": "27123", "鶴見区": "27124",
    "住之江区": "27125", "平野区": "27126", "北区": "27127", "中央区": "27128",
}
BASE_FIELDS = {
    "noticeId", "storeName", "wardName", "wardCode", "filedOn", "lawArticle",
    "inspectionStartsOn", "inspectionEndsOn",
}
NEW_STORE_FIELDS = {"storeAreaM2", "plannedOpeningOn"}
MAIN_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
OFFICE_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PACKAGE_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Osaka City retail file moved; review the source")


def fetch(url):
    if url == SOURCE_URL:
        content_type, limit = "text/html", MAX_HTML_BYTES
    else:
        url_date(url)
        content_type, limit = XLSX, MAX_WORKBOOK_BYTES
    request = Request(url, headers={"User-Agent": "urban-ledger/1.0 (+https://github.com/BootGeekun/urban-ledger)",
                                    "Accept": content_type, "Accept-Encoding": "identity"})
    with build_opener(NoRedirect()).open(request, timeout=25) as result:
        if (result.status != 200 or result.geturl() != url or result.headers.get_content_type() != content_type
                or result.headers.get("Content-Encoding", "identity").lower() != "identity"):
            raise ValueError("Unexpected Osaka City response")
        declared = result.headers.get("Content-Length")
        if declared is not None and not 0 < int(declared) <= limit:
            raise ValueError("Invalid Osaka City response length")
        body = result.read(limit + 1)
        if not 0 < len(body) <= limit or (declared is not None and len(body) != int(declared)):
            raise ValueError("Unexpected Osaka City response length")
        return body


def normalized(value):
    return "".join(unicodedata.normalize("NFKC", value).split())


def iso_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Invalid Osaka City retail date")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError("Invalid Osaka City retail date") from None


def url_date(url):
    match = WORKBOOK_URL.fullmatch(url)
    if match is None:
        raise ValueError("Unexpected Osaka City retail workbook URL")
    day = match[1]
    return iso_date(f"{day[:4]}-{day[4:6]}-{day[6:]}")


class Listing(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = None
        self.titles = []
        self.link = None
        self.links = []
        self.licensed_links = []
        self.div_depth = 0
        self.list_depth = 0
        self.block_depth = None
        self.block_list_depth = 0
        self.block_links = []
        self.block_has_cc_by = False
        self.license_list_depth = None

    def handle_starttag(self, tag, attrs):
        if tag == "h1":
            self.title = []
        if tag == "div":
            self.div_depth += 1
            if "mol_attachfileblock" in (dict(attrs).get("class") or "").split():
                if self.block_depth is not None:
                    raise ValueError("Unexpected nested Osaka City attachment blocks")
                self.block_depth = self.div_depth
                self.block_list_depth = self.list_depth
        if tag == "ul":
            if (
                self.block_depth == self.div_depth and self.block_list_depth == self.list_depth
                and "mol_ccbytop" in (dict(attrs).get("class") or "").split()
            ):
                self.license_list_depth = self.list_depth + 1
            self.list_depth += 1
        if tag == "a":
            self.link = (attrs, [])
            if self.license_list_depth is not None:
                hrefs = [value for name, value in attrs if name == "href"]
                if len(hrefs) == 1 and CC_BY_4_URL.fullmatch(hrefs[0] or ""):
                    self.block_has_cc_by = True

    def handle_data(self, data):
        if self.title is not None:
            self.title.append(data)
        if self.link is not None:
            self.link[1].append(data)

    def handle_endtag(self, tag):
        if tag == "h1" and self.title is not None:
            self.titles.append(normalized("".join(self.title)))
            self.title = None
        if tag == "a" and self.link is not None:
            attrs, pieces = self.link
            if normalized("".join(pieces)).startswith("縦覧一覧(XLSX形式"):
                hrefs = [value for name, value in attrs if name == "href"]
                if len(hrefs) != 1 or not hrefs[0]:
                    raise ValueError("Missing Osaka City retail workbook URL")
                self.links.append(hrefs[0])
                if self.block_depth is not None and self.license_list_depth is None:
                    self.block_links.append(hrefs[0])
            self.link = None
        if tag == "ul":
            if self.list_depth == self.license_list_depth:
                self.license_list_depth = None
            self.list_depth -= 1
        if tag == "div":
            if self.div_depth == self.block_depth:
                if self.block_has_cc_by:
                    self.licensed_links.extend(self.block_links)
                self.block_depth = None
                self.block_links.clear()
                self.block_has_cc_by = False
                self.license_list_depth = None
            self.div_depth -= 1


def workbook_url(body: bytes) -> str:
    if not 0 < len(body) <= MAX_HTML_BYTES:
        raise ValueError("Invalid Osaka City retail index size")
    listing = Listing()
    try:
        listing.feed(body.decode("utf-8"))
        listing.close()
    except (UnicodeError, AssertionError):
        raise ValueError("Invalid Osaka City retail index") from None
    if listing.titles != ["大規模小売店舗立地法(大店立地法)"] or len(listing.links) != 1:
        raise ValueError("Unexpected Osaka City retail index layout")
    if listing.licensed_links != listing.links:
        raise ValueError("Missing CC BY 4.0 on the Osaka City retail attachment block")
    href = listing.links[0]
    if not re.fullmatch(
        r"(?:https://www\.city\.osaka\.lg\.jp/keizaisenryaku/|/keizaisenryaku/|\./)"
        r"cmsfiles/contents/0000373/373985/ju_[0-9]{8}\.xlsx",
        href,
    ):
        raise ValueError("Unexpected Osaka City retail workbook URL")
    if href.startswith("./"):
        href = f"/keizaisenryaku/{href[2:]}"
    url = urljoin(SOURCE_URL, href)
    url_date(url)
    return url


def read_xml(archive, name):
    data = archive.read(name)
    if b"\x00" in data or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", data, re.IGNORECASE):
        raise ValueError("Unexpected Osaka City workbook markup")
    return ET.fromstring(data)


def sheet_cells(archive, path, max_column):
    sheet = read_xml(archive, path)
    if sheet.tag != f"{MAIN_NS}worksheet":
        raise ValueError("Unexpected Osaka City worksheet")
    rows = {}
    for row in sheet.findall(f"{MAIN_NS}sheetData/{MAIN_NS}row"):
        number = row.get("r", "")
        if not re.fullmatch(r"[1-9][0-9]{0,2}", number) or int(number) > MAX_ROWS:
            raise ValueError("Unexpected Osaka City worksheet row")
        row_number = int(number)
        if row_number in rows:
            raise ValueError("Duplicate Osaka City worksheet row")
        cells = {}
        for cell in row.findall(f"{MAIN_NS}c"):
            coordinate = cell.get("r", "")
            if not re.fullmatch(rf"[A-{max_column}]{number}", coordinate) or coordinate[0] in cells:
                raise ValueError("Unexpected Osaka City worksheet column")
            if len(cell):
                cells[coordinate[0]] = cell
        rows[row_number] = cells
    return rows


def rich_text(element):
    text = element.find(f"{MAIN_NS}t")
    if text is not None:
        return text.text or ""
    # Ruby annotations use rPh/t. Those readings are not part of the cell value.
    return "".join(run.text or "" for run in element.findall(f"{MAIN_NS}r/{MAIN_NS}t"))


def cell_value(rows, strings, column, row, formula=None):
    cell = rows.get(row, {}).get(column)
    if cell is None:
        return ""
    expression = cell.find(f"{MAIN_NS}f")
    if expression is not None and (formula is None or expression.text != formula):
        raise ValueError("Unexpected formula in Osaka City retail data")
    datatype = cell.get("t", "n")
    if datatype == "inlineStr":
        value = cell.find(f"{MAIN_NS}is")
        if value is not None:
            return rich_text(value)
    else:
        value = cell.findtext(f"{MAIN_NS}v")
        if datatype == "s" and re.fullmatch(r"[0-9]{1,6}", value or ""):
            return rich_text(strings[int(value)])
        if datatype == "n" and re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,8})?", value or ""):
            return float(value) if "." in value else int(value)
        if datatype in {"str", "d"} and value is not None:
            return value
    raise ValueError("Unknown Osaka City retail cell type")


def workbook_rows(body):
    if not 0 < len(body) <= MAX_WORKBOOK_BYTES or not body.startswith(b"PK\x03\x04"):
        raise ValueError("Invalid Osaka City workbook size or format")
    with ZipFile(BytesIO(body)) as archive:
        entries = archive.infolist()
        if (
            len(entries) > 64 or len({entry.filename for entry in entries}) != len(entries)
            or sum(entry.file_size for entry in entries) > MAX_UNCOMPRESSED_BYTES
            or any(entry.compress_type not in (ZIP_DEFLATED, ZIP_STORED) or entry.flag_bits & 1
                   for entry in entries)
        ):
            raise ValueError("Invalid Osaka City workbook archive")
        book = read_xml(archive, "xl/workbook.xml")
        relations = read_xml(archive, "xl/_rels/workbook.xml.rels")
        sheet_paths = {}
        for relation in relations.findall(f"{PACKAGE_NS}Relationship"):
            if relation.get("Type") == f"{OFFICE_NS[1:-1]}/worksheet":
                target = relation.get("Target", "")
                identifier = relation.get("Id")
                if (
                    not re.fullmatch(r"worksheets/sheet[1-9][0-9]?\.xml", target)
                    or relation.get("TargetMode") is not None
                    or not identifier or identifier in sheet_paths or target in sheet_paths.values()
                ):
                    raise ValueError("Unexpected Osaka City worksheet link")
                sheet_paths[identifier] = target
        sheets = book.findall(f"{MAIN_NS}sheets/{MAIN_NS}sheet")
        properties = book.find(f"{MAIN_NS}workbookPr")
        if (
            book.tag != f"{MAIN_NS}workbook"
            or [sheet.get("name") for sheet in sheets] != ["届出書縦覧", "店舗概要"]
            or len(sheet_paths) != len(sheets)
            or (properties is not None and properties.get("date1904") not in (None, "0", "false"))
        ):
            raise ValueError("Unexpected Osaka City workbook layout")
        ids = [sheet.get(f"{OFFICE_NS}id") for sheet in sheets]
        if set(ids) != set(sheet_paths):
            raise ValueError("Unexpected Osaka City worksheet references")
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            shared = read_xml(archive, "xl/sharedStrings.xml")
            if shared.tag != f"{MAIN_NS}sst":
                raise ValueError("Unexpected Osaka City workbook string table")
            strings = shared.findall(f"{MAIN_NS}si")
        return (
            sheet_cells(archive, f"xl/{sheet_paths[ids[0]]}", "N"),
            sheet_cells(archive, f"xl/{sheet_paths[ids[1]]}", "K"),
            strings,
        )


def displayed_date(value):
    match = re.fullmatch(r"令和(元|[1-9][0-9]?)年([0-9]{1,2})月([0-9]{1,2})日現在", normalized(value))
    if match is None:
        raise ValueError("Unexpected Osaka City workbook date")
    year = 1 if match[1] == "元" else int(match[1])
    return iso_date(f"{year + 2018:04d}-{int(match[2]):02d}-{int(match[3]):02d}")


def excel_date(value):
    if type(value) is int and 43_586 <= value <= 73_050:
        return (date(1899, 12, 30) + timedelta(days=value)).isoformat()
    return iso_date(value).isoformat()


def notice_key(value):
    match = NOTICE_ID.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError("Invalid Osaka City retail notice ID")
    return int(match[1]), int(match[2])


def valid_store_name(name):
    if not isinstance(name, str) or not 1 <= len(name) <= 120 or name != name.strip():
        return False
    searchable = unicodedata.normalize("NFKC", name).translate(DASHES)
    return (
        not any(unicodedata.category(character).startswith("C") for character in name)
        and not CONTACT_DETAILS.search(searchable)
        and not STREET_ADDRESS.search(searchable)
        and not re.search(r"大阪市[^市区]{1,8}区.{1,20}丁目", searchable)
        and not re.fullmatch(r"[一-龥々]{1,4}\s+[一-龥々]{1,4}", searchable)
    )


def validate_facts(facts, as_of_iso_date):
    """Validate the public allowlist, independently of the source workbook."""
    as_of = iso_date(as_of_iso_date)
    if not isinstance(facts, dict) or set(facts) != {"notices"}:
        raise ValueError("Invalid Osaka City retail facts")
    notices = facts["notices"]
    if not isinstance(notices, list) or not 0 < len(notices) <= MAX_ROWS:
        raise ValueError("Missing or invalid Osaka City retail notices")
    previous_key = (0, 0)
    for row in notices:
        if not isinstance(row, dict):
            raise ValueError("Invalid Osaka City retail notice")
        article = row.get("lawArticle")
        fields = BASE_FIELDS | NEW_STORE_FIELDS if article == NEW_STORE else BASE_FIELDS
        if set(row) != fields or article not in ARTICLES.values():
            raise ValueError("Invalid Osaka City retail notice fields")
        key = notice_key(row["noticeId"])
        if key <= previous_key:
            raise ValueError("Duplicate or unsorted Osaka City retail notice")
        previous_key = key

        ward = row["wardName"]
        if (
            not valid_store_name(row["storeName"])
            or not isinstance(ward, str) or ward not in WARD_CODES or WARD_CODES[ward] != row["wardCode"]
        ):
            raise ValueError("Invalid Osaka City retail name or ward")
        filed = iso_date(row["filedOn"])
        starts = iso_date(row["inspectionStartsOn"])
        ends = iso_date(row["inspectionEndsOn"])
        fiscal_year = filed.year - (filed.month < 4)
        if fiscal_year != key[0] + 2018 or not filed <= starts <= as_of <= ends:
            raise ValueError("Inconsistent Osaka City retail dates")
        if article == NEW_STORE:
            area = row["storeAreaM2"]
            if (
                type(area) not in (int, float) or not 0 < area <= 10_000_000
                or not math.isfinite(area) or iso_date(row["plannedOpeningOn"]) < filed
            ):
                raise ValueError("Invalid Osaka City retail new-store data")


def validate_record(record):
    """Use the same publication whitelist before each public push and during PR checks."""
    try:
        keys = {"source", *IDENTITY, "observedAt", "sourceUpdatedOn", "pageSha256", "workbook", "facts"}
        proof = record["workbook"]
        stamp = record["observedAt"]
        observed = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if (record.keys() != keys or record["source"] != SOURCE_ID
                or any(record[key] != value for key, value in IDENTITY.items())
                or observed.strftime("%Y-%m-%dT%H:%M:%SZ") != stamp
                or proof.keys() != {"url", "bytes", "sha256"}
                or type(proof["bytes"]) is not int or not 0 < proof["bytes"] <= MAX_WORKBOOK_BYTES
                or not re.fullmatch(r"[a-f0-9]{64}", record["pageSha256"])
                or not re.fullmatch(r"[a-f0-9]{64}", proof["sha256"])
                or not url_date(proof["url"]) == iso_date(record["sourceUpdatedOn"]) <= observed.astimezone(JAPAN).date()):
            raise ValueError
        validate_facts(record["facts"], record["sourceUpdatedOn"])
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        raise ValueError("Invalid Osaka City retail observation") from None


def validate_candidate(content, filename):
    # Canonical bytes also exclude duplicate JSON keys and unreviewed trailing fields.
    if len(content) > 1024 * 1024:
        raise ValueError("Oversized Osaka City retail observation")
    try:
        record = json.loads(content)
        validate_record(record)
        canonical = (json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
        if canonical != content or filename != record["observedAt"].replace(":", "-") + ".json":
            raise ValueError
    except (RecursionError, UnicodeError, ValueError):
        raise ValueError("Invalid Osaka City retail candidate") from None


def extract(body: bytes, workbook: bytes) -> tuple[dict, str]:
    """Return only public facts and the date shown in Osaka City's source."""
    expected_date = url_date(workbook_url(body))
    try:
        main, summary, strings = workbook_rows(workbook)
        return extract_facts(main, summary, strings, expected_date)
    except (BadZipFile, ET.ParseError, zlib.error, KeyError, IndexError, UnicodeError, TypeError,
            OSError, OverflowError, RuntimeError, NotImplementedError):
        raise ValueError("Unreadable Osaka City retail workbook") from None


def extract_facts(main, summary, strings, expected_date):
    def main_cell(column, row):
        return cell_value(main, strings, column, row)

    def summary_cell(column, row):
        formula = "届出書縦覧!N2" if (column, row) == ("J", 2) else None
        return cell_value(summary, strings, column, row, formula)

    main_headers = {
        "A1": "大規模小売店舗立地法届出書縦覧一覧",
        "A3": "受理", "B3": "店舗名称", "C3": "所在地", "D3": "届出日",
        "E3": "届出種別", "G3": "縦覧期間",
        "A4": "番号", "C4": "(区名)", "G4": "(意見書提出期間)",
    }
    summary_headers = {
        "A1": "大規模小売店舗立地法店舗概要", "B3": "◎新設(5条1項)",
        "A4": "受理番号", "B4": "店舗名称", "C4": "所在地",
        "F4": "店舗面積(m2)", "J4": "新設予定日",
    }
    for cell_at, headers in ((main_cell, main_headers), (summary_cell, summary_headers)):
        for coordinate, text in headers.items():
            if normalized(cell_at(coordinate[0], int(coordinate[1:]))) != text:
                raise ValueError("Unexpected Osaka City retail table headings")
    if displayed_date(main_cell("N", 2)) != expected_date or displayed_date(summary_cell("J", 2)) != expected_date:
        raise ValueError("Osaka City retail publication dates differ")

    notices = {}
    for row, cells in main.items():
        if row < 5 or not cells:
            continue
        number = main_cell("A", row)
        notice_key(number)
        if number in notices:
            raise ValueError("Duplicate Osaka City retail notice")
        ward = normalized(main_cell("C", row)).removesuffix("区") + "区"
        name = main_cell("B", row)
        if not isinstance(name, str) or normalized(main_cell("H", row)) != "~":
            raise ValueError("Unexpected Osaka City retail notice layout")
        notices[number] = {
            "noticeId": number,
            "storeName": name.strip(),
            "wardName": ward,
            "wardCode": WARD_CODES[ward],
            "filedOn": excel_date(main_cell("D", row)),
            "lawArticle": ARTICLES[normalized(main_cell("E", row))],
            "inspectionStartsOn": excel_date(main_cell("G", row)),
            "inspectionEndsOn": excel_date(main_cell("I", row)),
        }

    # The later sections contain personal details. Inspect only the fixed new-store
    # section, ending at the city's heading for changes.
    new_rows = set()
    for row, cells in sorted(summary.items()):
        if row < 5 or not cells:
            continue
        number = summary_cell("A", row)
        name = summary_cell("B", row)
        if not number and normalized(name) == "◎変更(6条1項、6条2項、附則5条1項)":
            break
        notice = notices.get(number)
        if (
            notice is None or number in new_rows or notice["lawArticle"] != NEW_STORE
            or normalized(name) != normalized(notice["storeName"])
            or not normalized(summary_cell("C", row)).startswith(f"大阪市{notice['wardName']}")
        ):
            raise ValueError("Inconsistent Osaka City retail new-store tables")
        notice["storeAreaM2"] = summary_cell("F", row)
        notice["plannedOpeningOn"] = excel_date(summary_cell("J", row))
        new_rows.add(number)

    facts = {"notices": sorted(notices.values(), key=lambda row: notice_key(row["noticeId"]))}
    as_of = expected_date.isoformat()
    validate_facts(facts, as_of)
    return facts, as_of
