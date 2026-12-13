"""Discover and validate the next fiscal year of e-Stat property tax receipts."""

from dataclasses import dataclass, field
from datetime import date
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from shutil import copytree
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile
from zlib import error as CompressionError

import publish_property_tax_receipts as receipts
from publish_property_tax_receipts import MUNICIPAL_TITLE, TOKYO_TITLE, normalized
from source_update_errors import (
    LocalUpdateError, ManualReview, PublicationPending, RetrySource, source_transport, validate_source,
)


RAW = Path("data/raw") / receipts.DATASET
PUBLISHED = Path("data/published") / receipts.DATASET
CATALOG = receipts.ESTAT + "/stat-search/files"
ARCHIVE = re.compile(re.escape(receipts.ESTAT) + r"/stat-search/file-download\?statInfId=[0-9]{12}&fileKind=[01]")
ID = re.compile(r"[0-9]{12}")
SCOPES = {"06": ("000001077756", "000001077757"), "52": ("000001078091", "000001078092")}
TITLES = {("06", 1): MUNICIPAL_TITLE + "_1", ("06", 2): MUNICIPAL_TITLE + "_2", ("52", 1): TOKYO_TITLE}
FORM_TITLE = re.compile(r"調査表様式\(([0-9]{2})表~([0-9]{2})表\)")
EMPTY_LIST = "検索条件・キーワードに該当する統計データはありませんでした。"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HTML_LIMIT = 1024 * 1024
REVISION_FIELDS = ("publishedOrUpdated", "fileId", "releaseCount")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_official(url, limit, content_types, *, pending_if_missing=False):
    """Read one generated e-Stat URL within fixed time and size bounds."""
    request = Request(url, headers={
        "User-Agent": "urban-ledger/property-tax-receipts",
        "Accept-Encoding": "identity",
        "Cache-Control": "no-cache",
    })
    deadline = monotonic() + 90
    try:
        with source_transport(), build_opener(NoRedirect()).open(request, timeout=30) as response:
            length = response.headers.get("Content-Length")
            if (response.status != 200 or response.geturl() != url
                    or response.headers.get_content_type() not in content_types
                    or response.headers.get("Content-Encoding", "identity").lower() != "identity"
                    or (length is not None and (not re.fullmatch(r"[0-9]{1,9}", length)
                                                or not 0 < int(length) <= limit))):
                raise ManualReview(f"Unexpected e-Stat response for {url}")
            body = bytearray()
            while block := response.read1(min(64 * 1024, limit - len(body) + 1)):
                body.extend(block)
                if len(body) > limit:
                    raise ManualReview(f"e-Stat response exceeds the limit for {url}")
                if monotonic() >= deadline:
                    raise RetrySource(f"Timed out reading {url}")
            if length is not None and len(body) != int(length):
                raise RetrySource(f"Incomplete e-Stat response for {url}")
    except HTTPError as error:
        error.close()
        if error.code == 404 and pending_if_missing:
            raise PublicationPending(f"e-Stat has listed the file but its download returned HTTP 404: {url}") from error
        raise ManualReview(f"e-Stat returned HTTP {error.code} for {url}") from error
    if not body:
        raise ManualReview(f"Empty e-Stat response for {url}")
    return bytes(body)


def catalog_query(year, table):
    group, subgroup = SCOPES[table]
    return {"toukei": "00200251", "tstat": "000001077755", "tclass1": group, "tclass2": subgroup,
            "layout": "datalist", "year": f"{year + 1}0", "cycle": "7", "limit": "100"}


def catalog_url(year, table):
    return f"{CATALOG}?{urlencode(catalog_query(year, table))}"


@dataclass
class TableCard:
    text: list = field(default_factory=list)
    number: list = field(default_factory=list)
    title: list = field(default_factory=list)
    detail: list = field(default_factory=list)
    downloads: list = field(default_factory=list)


class Catalog(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.rows = []
        self.filters = []
        self.totals = []
        self.messages = []
        self.function_ids = []
        self.header = False
        self.pagination = False
        self.closed_body = False
        self.current = None
        self.capture = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        classes = (attrs.get("class") or "").split()
        if attrs.get("hreflang") == "en" and attrs.get("data-drupal-link-system-path") == "stat-search/files":
            self.filters.append(json.loads(attrs["data-drupal-link-query"]))
        if "stat-dataset_list-header" in classes:
            self.header = True
        if "stat-paginate-index" in classes:
            self.pagination = True
        if tag == "article" and "stat-dataset_list-item" in classes:
            if self.current is not None:
                raise ValueError("Nested e-Stat table cards")
            self.current = TableCard()
        if (self.current is not None and tag == "li" and "stat-dataset_list-detail-item" in classes
                and not self.current.number):
            self.capture = (tag, self.current.number, [])
        if self.current is not None and tag == "a":
            if attrs.get("data-key") == "uid":
                self.current.detail.append(attrs)
                self.capture = (tag, self.current.title, [])
            elif "js-dl" in classes:
                self.current.downloads.append(attrs)
        if attrs.get("id") == "functionId":
            self.capture = (tag, self.function_ids, [])
        elif "js-total_resource" in classes:
            self.capture = (tag, self.totals, [])
        elif "stat-reset_filter" in classes:
            self.capture = (tag, self.messages, [])

    def handle_data(self, data):
        if self.current is not None:
            self.current.text.append(data)
        if self.capture is not None:
            self.capture[2].append(data)

    def handle_endtag(self, tag):
        if self.capture is not None and self.capture[0] == tag:
            _, target, parts = self.capture
            target.append(normalized("".join(parts)))
            self.capture = None
        if tag == "article" and self.current is not None:
            self.rows.append(self.current)
            self.current = None
        if tag == "body":
            self.closed_body = True


def read_catalog(year, table):
    html = read_official(catalog_url(year, table), HTML_LIMIT, {"text/html"}).decode("utf-8")
    listing = Catalog(html)
    if (not listing.filters or any(filters != catalog_query(year, table) for filters in listing.filters)
            or listing.pagination or listing.current is not None
            or not listing.closed_body or listing.function_ids != ["disp_toukeih"]):
        raise ManualReview(f"{year} table {table}: unrecognized e-Stat listing")
    if listing.rows:
        if not listing.header or listing.messages or len(listing.rows) > 200:
            raise ManualReview(f"{year} table {table}: incomplete e-Stat catalog")
    elif (listing.header or listing.totals != ["0"] or len(listing.messages) != 1
          or not listing.messages[0].startswith(EMPTY_LIST)):
        raise ManualReview(f"{year} table {table}: unverified empty e-Stat catalog")
    return listing.rows


def relative_query(url, expected_path):
    link = urlsplit(url)
    if link.scheme or link.netloc or link.fragment or link.path != expected_path:
        raise ValueError(f"Unexpected e-Stat link for {expected_path}")
    return parse_qs(link.query, strict_parsing=True)


def card_identity(row, year, table, fmt):
    detail, = row.detail
    params = relative_query(detail["href"], "/stat-search/files")
    table_id, = params["stat_infid"]
    matching_scope = all(params.get(key) == [value] for key, value in catalog_query(year, table).items()
                         if key != "limit")
    if not ID.fullmatch(table_id) or detail.get("data-value") != table_id or not matching_scope:
        raise ValueError(f"{year} table {table}: unexpected year, category or ID in e-Stat catalog")
    metadata = re.search(r"調査年月([0-9]{4})年公開\(更新\)日([0-9]{4}-[0-9]{2}-[0-9]{2})",
                         normalized("".join(row.text)))
    if not metadata or int(metadata[1]) != year + 1:
        raise ValueError(f"{year} table {table}: invalid survey year metadata")
    published = date.fromisoformat(metadata[2])
    if published < date(year + 1, 4, 1):
        raise ValueError(f"{year} table {table}: publication predates end of fiscal year")
    file_type, file_kind = ("EXCEL", "0") if fmt == "xlsx" else ("CSV", "1")
    downloads = [link for link in row.downloads if link.get("data-file_type") == file_type]
    if len(downloads) != 1:
        raise ManualReview(f"{year} table {table}: expected one {file_type} file")
    download, = downloads
    link_params = relative_query(download["href"], "/stat-search/file-download")
    file_id = download["data-file_id"]
    release = download["data-release_count"]
    if (link_params != {"statInfId": [table_id], "fileKind": [file_kind]}
            or not ID.fullmatch(file_id) or not re.fullmatch(r"[1-9][0-9]{0,8}", release)):
        raise ValueError(f"{year} table {table}: invalid download or revision metadata")
    return {
        "tableNumber": table, "statisticalTableId": table_id, "format": fmt,
        **receipts.source_urls(table_id, fmt == "xlsx"),
        "publishedOrUpdated": published.isoformat(), "fileId": file_id, "releaseCount": int(release),
    }


def worksheet_name(year, table, part):
    if table == "52":
        return "Sheet1"
    return f"{year}610600" + ("_2" if part == 2 else "")


def catalog_parts(year, retained=None):
    formats = {(entry["tableNumber"], entry["part"]): entry["format"]
               for entry in retained["parts"]} if retained else {}
    forms_required = retained is None or "forms" in retained
    parts, forms = {}, {}
    has_rows = False
    for table in SCOPES:
        rows = read_catalog(year, table)
        has_rows = has_rows or bool(rows)
        titles = {title: part for (number, part), title in TITLES.items() if number == table}
        for row in rows:
            number = re.fullmatch(r"(?:表番号)?([0-9]+|-)", "".join(row.number))
            if number is None or len(row.title) != 1:
                raise ManualReview(f"{year} table {table}: unrecognized e-Stat table card")
            title, = row.title
            pertains = title.startswith(MUNICIPAL_TITLE) or number[1].lstrip("0") == table.lstrip("0")
            if pertains:
                if number[1].lstrip("0") != table.lstrip("0") or title not in titles:
                    raise ManualReview(f"{year} table {table}: unrecognized position or title {title}")
                part = titles[title]
                key = (table, part)
                if key in parts:
                    raise ManualReview(f"{year} table {table}: multiple matches for {title}")
                fmt = formats.get(key, "xlsx")
                entry = card_identity(row, year, table, fmt)
                parts[key] = {
                    **entry, "part": part,
                    "archive": receipts.source_name(year, table, part, fmt == "xlsx"),
                }
                if fmt == "xlsx":
                    parts[key]["worksheet"] = worksheet_name(year, table, part)
            form = FORM_TITLE.fullmatch(title)
            if forms_required and title.startswith("調査表様式") and form is None:
                raise ManualReview(f"{year} table {table}: unrecognized survey form title {title}")
            if forms_required and form and int(form[1]) <= int(table) <= int(form[2]):
                if table in forms or number[1] != "-":
                    raise ManualReview(f"{year} table {table}: ambiguous official survey form")
                forms[table] = {**card_identity(row, year, table, "xlsx"), "archive": receipts.form_name(year, table)}
    if not has_rows and retained is None:
        return None
    if not parts and not forms and has_rows:
        raise ManualReview(f"{year}: e-Stat listed tables but neither receipt table could be identified")
    missing = set(receipts.SOURCE_PARTS) - parts.keys()
    if missing or (forms_required and forms.keys() != SCOPES.keys()):
        if retained is not None:
            raise ManualReview(f"{year}: retained receipt sources or forms are missing from e-Stat")
        raise PublicationPending(f"{year}: publication is incomplete (missing receipt parts {sorted(missing)}, "
                                 f"missing survey forms {sorted(SCOPES.keys() - forms.keys())})")
    ordered = [parts[key] for key in receipts.SOURCE_PARTS]
    form_list = [forms[table] for table in SCOPES] if forms_required else []
    identities = {entry["statisticalTableId"] for entry in ordered + form_list}
    if len(identities) != len(ordered) + len(form_list):
        raise ManualReview(f"{year}: e-Stat reused a statistical table ID")
    return ordered, form_list


def download(entry, *, pending_if_missing=False):
    url = entry["archiveSource"]
    if not ARCHIVE.fullmatch(url):
        raise ManualReview("The e-Stat download URL did not pass the allowlist")
    xlsx = entry["format"] == "xlsx"
    types = {XLSX, "application/octet-stream"} if xlsx else {"text/csv", "application/octet-stream"}
    data = read_official(url, receipts.MAX_SOURCE_BYTES, types, pending_if_missing=pending_if_missing)
    if xlsx and not data.startswith(b"PK\x03\x04"):
        raise ManualReview(f"e-Stat download is not an XLSX workbook: {url}")
    return data


def identity(data):
    return {"sourceBytes": len(data), "sourceSha256": sha256(data).hexdigest()}


def verify_retained(retained):
    year = retained["year"]
    parts, forms = catalog_parts(year, retained)
    for held, listed in zip(retained["parts"] + retained.get("forms", []), parts + forms, strict=True):
        if (held["statisticalTableId"] != listed["statisticalTableId"]
                or any(field in held and held[field] != listed[field] for field in REVISION_FIELDS)):
            raise ManualReview(f"{year}: e-Stat revised the retained receipt source {held['statisticalTableId']}")
        received = identity(download(listed))
        if any(held[field] != value for field, value in received.items()):
            raise ManualReview(f"{year}: e-Stat changed the bytes of retained receipt source {held['statisticalTableId']}")


def read_state(repo):
    try:
        return receipts.source_manifest(repo / RAW)
    except (KeyError, OSError, TypeError, ValueError) as error:
        raise LocalUpdateError(f"Could not read the retained property tax receipts manifest: {error}") from error


def observe(state):
    retained = state["sources"][-1]
    year = retained["year"] + 1
    with validate_source(BadZipFile, CompressionError, EOFError, IndexError, NotImplementedError, OSError, ParseError):
        verify_retained(retained)
        listed = catalog_parts(year)
        if listed is None:
            return None, {}
        parts, forms = listed
        retained_ids = {entry["statisticalTableId"] for edition in state["sources"]
                        for entry in edition["parts"] + edition.get("forms", [])}
        if any(entry["statisticalTableId"] in retained_ids for entry in parts + forms):
            raise ManualReview(f"{year}: e-Stat reused an ID from a retained fiscal year")
        originals = {}
        for entry in forms + parts:
            data = download(entry, pending_if_missing=True)
            entry.update(identity(data))
            originals[entry["archive"]] = data
        source = {"year": year, "parts": parts, "forms": forms}
        receipts.year_data(None, source, originals=originals)
        retained_revision = sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()
        return {"year": year, "source": source, "retainedRevision": retained_revision}, originals


def check(repo):
    candidate, _ = observe(read_state(repo))
    return candidate


def prepare(repo, stage, candidate):
    state = read_state(repo)
    try:
        fresh, originals = observe(state)
    except PublicationPending as error:
        raise RetrySource("The next property tax receipts release became incomplete after the source check") from error
    if fresh is None or fresh != candidate:
        raise RetrySource("The next property tax receipts release changed after the source check")
    raw = stage / RAW
    copytree(repo / RAW, raw)
    for name, data in originals.items():
        with (raw / name).open("xb") as archive:
            archive.write(data)
    state["sources"].append(fresh["source"])
    (raw / "manifest.json").write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        manifest, payloads = receipts.build_release(raw)
    except (BadZipFile, EOFError, KeyError, OSError, ParseError, TypeError, ValueError) as error:
        raise LocalUpdateError(f"Could not regenerate the retained property tax receipts: {error}") from error
    receipts.write_flat(stage / PUBLISHED, manifest, payloads)
