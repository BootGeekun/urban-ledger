"""Discover published municipal assessment workbooks and stage append-only releases."""

from hashlib import sha256
from html.parser import HTMLParser
from io import BytesIO
import json
from pathlib import Path
import re
from shutil import copytree
from unicodedata import normalize
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
import zlib

import publish_property_assessments as assessments
from source_update_errors import (
    LocalUpdateError, ManualReview, PublicationPending, RetrySource, TRANSPORT_ERRORS, is_transient, validate_source,
)


INDEX = urljoin(assessments.source_page(assessments.LAST_SEEDED_YEAR), "czei_shiryo_ichiran.html")
ANNUAL_URL = re.compile(rf"{re.escape(urljoin(INDEX, 'ichiran08_'))}[hr][0-9]{{2}}_00\.html")
ANNUAL_TITLE = re.compile(rf"(令和|平成)(元|[0-9]{{1,2}})年度{assessments.SURVEY}")
MUNICIPAL = re.compile(r"市町村別内訳(?:\([^)]*\))?")
TABLES = {"土地": assessments.TABLE, "家屋": assessments.BUILDING_TABLE}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_HTML_BYTES = 256 * 1024
RAW = Path("data/raw") / assessments.DATASET
PUBLISHED = Path("data/published") / assessments.DATASET
WORKBOOK_ERRORS = (BadZipFile, ElementTree.ParseError, IndexError, OverflowError, RuntimeError, zlib.error)


def normalized(text):
    return "".join(normalize("NFKC", text).split())


class SourcePage(HTMLParser):
    """Record headings and links with their section and enclosing list labels."""

    def __init__(self, html):
        super().__init__()
        self.headings = []
        self.links = []
        self.section = ""
        self.items = []
        self.heading = None
        self.link = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag in ("h1", "h2", "h3"):
            self.heading = []
        elif tag == "li":
            self.items.append([])
        elif tag == "a":
            self.link = (dict(attrs).get("href"), [])

    def handle_data(self, data):
        if self.heading is not None:
            self.heading.append(data)
        if self.link is not None:
            self.link[1].append(data)
        elif self.items:
            self.items[-1].append(data)

    def handle_endtag(self, tag):
        if tag in ("h1", "h2", "h3") and self.heading is not None:
            self.section = normalized("".join(self.heading))
            self.headings.append((tag, self.section))
            self.heading = None
        elif tag == "li" and self.items:
            self.items.pop()
        elif tag == "a" and self.link is not None:
            href, title = self.link
            labels = tuple(normalized("".join(item)) for item in self.items)
            self.links.append((self.section, labels, href, normalized("".join(title))))
            self.link = None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def download(opener, url, *, pending=False):
    if url == INDEX or ANNUAL_URL.fullmatch(url):
        mime, limit = "text/html", MAX_HTML_BYTES
    elif assessments.ARCHIVE_URL.fullmatch(url):
        mime, limit = XLSX, assessments.MAX_ARCHIVE_BYTES
    else:
        raise ManualReview(f"Unexpected MIC URL: {url}")
    request = Request(url, headers={"User-Agent": "urban-ledger/property-assessments",
                                    "Accept": mime, "Accept-Encoding": "identity", "Cache-Control": "no-cache"})
    try:
        with opener.open(request, timeout=25) as response:
            if (response.status != 200 or response.geturl() != url or response.headers.get_content_type() != mime
                    or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                raise ManualReview(f"Unexpected MIC response for {url}")
            length = response.headers.get("Content-Length")
            if length is not None and (not re.fullmatch(r"[0-9]{1,10}", length) or not 0 < int(length) <= limit):
                raise ManualReview(f"Unexpected MIC response length for {url}")
            data = response.read(limit + 1)
    except TRANSPORT_ERRORS as error:
        if pending and isinstance(error, HTTPError) and error.code == 404:
            raise PublicationPending(f"MIC publication does not yet include {url}") from error
        if is_transient(error):
            raise RetrySource(f"MIC source temporarily unavailable: {url}: {error}") from error
        raise ManualReview(f"Unexpected MIC transport response: {url}: {error}") from error
    if not data or len(data) > limit:
        raise ManualReview(f"Unexpected MIC response size for {url}")
    if length is not None and len(data) != int(length):
        raise RetrySource(f"Incomplete MIC response for {url}")
    return data


def page(data):
    with validate_source():
        try:
            html = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            html = data.decode("cp932")
        return SourcePage(html)


def title_year(title):
    match = ANNUAL_TITLE.fullmatch(title)
    if match:
        era, number = match.groups()
        return (2018 if era == "令和" else 1988) + (1 if number == "元" else int(number))
    return None


def source_link(base, href):
    try:
        return urljoin(base, href or "")
    except ValueError as error:
        raise ManualReview(f"{base}: invalid published link {href!r}") from error


def catalog_years(catalog):
    if catalog.headings.count(("h3", assessments.SURVEY)) != 1:
        raise ManualReview("Cannot identify the property assessment section of the MIC index")
    years = set()
    for section, _, href, title in catalog.links:
        if section != assessments.SURVEY:
            continue
        year = title_year(title)
        url = source_link(INDEX, href)
        if year is None and not ANNUAL_URL.fullmatch(url):
            continue
        if year is None or url != assessments.source_page(year) or year in years:
            raise ManualReview(f"Unexpected property assessment year link: {title!r}, {url}")
        years.add(year)
    if not years:
        raise ManualReview("MIC index contains no identifiable property assessment years")
    return sorted(years)


def municipal_tables(release, year):
    source = assessments.source_page(year)
    titles = [title_year(title) for level, title in release.headings if level == "h1"]
    if titles != [year]:
        raise ManualReview(f"{source}: unexpected property assessment fiscal year in the page title")
    sections = [title for level, title in release.headings if level in ("h2", "h3") and MUNICIPAL.fullmatch(title)]
    if len(sections) > 1:
        raise ManualReview(f"{source}: ambiguous municipal assessment section")
    urls = {}
    for section, labels, href, title in release.links:
        if section not in sections or "総括表" not in title:
            continue
        categories = [label for label in labels if label in TABLES or label == "償却資産"]
        if len(categories) != 1:
            raise ManualReview(f"{source}: cannot identify the category of municipal table {title!r}")
        if categories[0] == "償却資産":
            continue
        table = TABLES[categories[0]]
        url = source_link(source, href)
        if (title not in ("2.総括表", "総括表", f"第{table}表総括表")
                or table in urls or url in urls.values() or not assessments.ARCHIVE_URL.fullmatch(url)):
            raise ManualReview(f"{source}: unexpected municipal table link {title!r}, {url}")
        urls[table] = url
    return urls


def national_building_link(release, year):
    source = assessments.source_page(year)
    links = [source_link(source, href) for section, labels, href, title in release.links
             if title_year(section) == year and "家屋" in labels
             and title in ("総括表", "2.総括表", "2総括表", "第22表総括表")]
    if len(links) != 1 or not assessments.ARCHIVE_URL.fullmatch(links[0]):
        raise ManualReview(f"{year}: floor area unit is missing and the official national building table is unavailable")
    return links[0]


def source_metadata(year, table, url, content):
    with ZipFile(BytesIO(content)) as book:
        sheet, _, _ = assessments.workbook_sheet(book)
    return {
        "year": year,
        "archive": f"{year}-table-{table}.xlsx",
        "source": assessments.source_page(year),
        "archiveSource": url,
        "archiveBytes": len(content),
        "archiveSha256": sha256(content).hexdigest(),
        "tableNumber": table,
        "worksheet": sheet.get("name"),
    }


def observe(repo):
    try:
        retained_bytes = (repo / RAW / "manifest.json").read_bytes()
        retained = json.loads(retained_bytes)
        entries = assessments.manifest_entries(retained)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise LocalUpdateError(f"Cannot read retained property assessment manifest: {error}") from error

    opener = build_opener(NoRedirect())
    catalog = catalog_years(page(download(opener, INDEX)))
    latest = entries[-1]
    latest_year = latest["year"]
    new_years = [year for year in catalog if year > latest_year]
    if catalog[-1] < latest_year or new_years != list(range(latest_year + 1, catalog[-1] + 1)):
        raise ManualReview("MIC property assessment index is missing a year in the release sequence")

    pinned = {archive["tableNumber"]: archive for archive in (latest, latest["buildings"])}
    release = page(download(opener, latest["source"]))
    links = municipal_tables(release, latest_year)
    if links != {table: archive["archiveSource"] for table, archive in pinned.items()}:
        raise ManualReview(f"{latest_year}: retained municipal assessment workbook links changed")
    evidence = latest["buildings"].get("nationalVerification")
    if evidence is not None:
        national_link = national_building_link(release, latest_year)
        if national_link != evidence["archiveSource"]:
            raise ManualReview(f"{latest_year}: retained national building workbook link changed")
        pinned[assessments.NATIONAL_BUILDING_TABLE] = evidence
        links[assessments.NATIONAL_BUILDING_TABLE] = national_link
    latest_workbooks = {}
    for table, url in links.items():
        content = download(opener, url)
        if len(content) != pinned[table]["archiveBytes"] or sha256(content).hexdigest() != pinned[table]["archiveSha256"]:
            raise ManualReview(f"{latest_year} table {table}: retained MIC workbook was replaced at {url}")
        latest_workbooks[table] = content
    if not new_years:
        return None, {}, retained

    sources, workbooks = [], {}
    used_urls = {archive["archiveSource"] for entry in entries for archive in assessments.source_archives(entry)}
    with validate_source(*WORKBOOK_ERRORS):
        national = latest_workbooks.get(assessments.NATIONAL_BUILDING_TABLE)
        latest_rows = assessments.read_year(latest, BytesIO(latest_workbooks[assessments.TABLE]),
                                            BytesIO(latest_workbooks[assessments.BUILDING_TABLE]),
                                            BytesIO(national) if national is not None else None)
        previous_totals = assessments.nationwide_totals(*latest_rows)
        assessments.verify_nationwide_totals(latest_year, previous_totals, None)
    for year in new_years:
        release = page(download(opener, assessments.source_page(year), pending=True))
        links = municipal_tables(release, year)
        if set(links) != set(TABLES.values()):
            raise PublicationPending(f"{year}: MIC has not published both municipal assessment workbooks")
        if used_urls.intersection(links.values()):
            raise ManualReview(f"{year}: MIC reused a workbook link from a different fiscal year")
        used_urls.update(links.values())
        land_url, building_url = links[assessments.TABLE], links[assessments.BUILDING_TABLE]
        land = download(opener, land_url, pending=True)
        buildings = download(opener, building_url, pending=True)
        with validate_source(*WORKBOOK_ERRORS):
            entry = source_metadata(year, assessments.TABLE, land_url, land)
            entry["buildings"] = source_metadata(year, assessments.BUILDING_TABLE, building_url, buildings)
            try:
                rows = assessments.read_year(entry, BytesIO(land), BytesIO(buildings))
            except assessments.MissingFloorAreaUnit:
                national_url = national_building_link(release, year)
                if national_url in used_urls:
                    raise ManualReview(f"{year}: MIC reused the national building workbook link")
                national = download(opener, national_url, pending=True)
                evidence = source_metadata(year, assessments.NATIONAL_BUILDING_TABLE, national_url, national)
                entry["buildings"]["nationalVerification"] = evidence
                rows = assessments.read_year(entry, BytesIO(land), BytesIO(buildings), BytesIO(national))
                used_urls.add(national_url)
                workbooks[evidence["archive"]] = national
            totals = assessments.nationwide_totals(*rows)
            assessments.verify_nationwide_totals(year, totals, previous_totals)
            previous_totals = totals
        sources.append(entry)
        workbooks[entry["archive"]] = land
        workbooks[entry["buildings"]["archive"]] = buildings
    return {"through": new_years[-1], "retainedManifestSha256": sha256(retained_bytes).hexdigest(),
            "sources": sources}, workbooks, retained


def check(repo: Path) -> dict | None:
    candidate, _, _ = observe(repo)
    return candidate


def prepare(repo: Path, stage: Path, candidate: dict) -> None:
    observed, workbooks, retained = observe(repo)
    if observed is None or observed != candidate:
        raise RetrySource("MIC property assessment release or retained manifest changed since discovery")
    target = stage / RAW
    copytree(repo / RAW, target)
    for name, content in workbooks.items():
        with (target / name).open("xb") as stream:
            stream.write(content)
    retained["sources"].extend(observed["sources"])
    (target / "manifest.json").write_text(json.dumps(retained, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        manifest, payloads = assessments.build_release(target)
    except (OSError, ValueError, KeyError, TypeError, *WORKBOOK_ERRORS) as error:
        raise LocalUpdateError(f"Cannot rebuild retained property assessment data: {error}") from error
    assessments.write_flat(stage / PUBLISHED, manifest, payloads)
