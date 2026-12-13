"""Observe annual NTA road map releases and PDF revisions as factual metadata."""

from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from unicodedata import normalize
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import HTTPRedirectHandler, Request, build_opener

import publish_nta_road_maps as maps
from source_update_errors import LocalUpdateError, ManualReview, RetrySource, TRANSPORT_ERRORS, is_transient


MAX_HTML_BYTES = 256 * 1024
EDITION = r"(平成|令和)(元|[1-9][0-9]?)年分"
EDITION_INDEX = re.compile(rf"{re.escape(maps.ORIGIN)}main_[hr][0-9]{{2}}/index\.htm")
PRICE_PATH = rf"{re.escape(maps.ORIGIN)}main_[hr][0-9]{{2}}/osaka/osaka/prices/"
MAP_URL = re.compile(rf"{PRICE_PATH}html/{maps.SHEET}f\.htm")
PDF_URL = re.compile(rf"{PRICE_PATH}pdf/{maps.SHEET}\.pdf")


class AccessDenied(RetrySource):
    """Do not retry a refused request at the short transport-error interval."""

    exit_status = 77


class SourcePage(HTMLParser):
    """Read the title, release headings and visible link labels."""

    def __init__(self, content):
        super().__init__()
        self.elements = []
        self.element = None
        try:
            markup = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            markup = content.decode("cp932")
        self.feed(markup)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag in ("title", "h2", "a"):
            self.element = (tag, dict(attrs).get("href"), [])

    def handle_data(self, data):
        if self.element is not None:
            self.element[2].append(data)

    def handle_endtag(self, tag):
        if self.element is not None and self.element[0] == tag:
            _, href, parts = self.element
            label = "".join(normalize("NFKC", "".join(parts)).split())
            self.elements.append((tag, href, label))
            self.element = None

    def labels(self, tag):
        return [label for element, _, label in self.elements if element == tag]

    def links(self):
        return [(href, label) for tag, href, label in self.elements if tag == "a"]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def download(opener, url, *, pending=False):
    if url == maps.INDEX or MAP_URL.fullmatch(url):
        mime, limit = "text/html", MAX_HTML_BYTES
    elif PDF_URL.fullmatch(url):
        mime, limit = "application/pdf", maps.MAX_PDF_BYTES
    else:
        raise ManualReview(f"Unexpected NTA URL: {url}")
    request = Request(url, headers={"User-Agent": "urban-ledger/nta-road-maps", "Accept": mime,
                                    "Accept-Encoding": "identity", "Cache-Control": "no-cache"})
    try:
        with opener.open(request, timeout=25) as response:
            if (response.status != 200 or response.geturl() != url
                    or response.headers.get_content_type() != mime
                    or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                raise ManualReview(f"Unexpected NTA response for {url}")
            length = response.headers.get("Content-Length")
            if length is not None and (not re.fullmatch(r"[0-9]{1,10}", length) or not 0 < int(length) <= limit):
                raise ManualReview(f"Unexpected NTA response length for {url}")
            content = response.read(limit + 1)
    except TRANSPORT_ERRORS as error:
        if isinstance(error, HTTPError) and error.code == 403:
            raise AccessDenied(f"HTTP Error 403: NTA refused access to {url}. No map was verified.") from error
        if is_transient(error) or (pending and isinstance(error, HTTPError) and error.code == 404):
            raise RetrySource(f"NTA source temporarily unavailable: {url}: {error}") from error
        raise ManualReview(f"Unexpected NTA transport response: {url}: {error}") from error
    if length is not None and len(content) < int(length):
        raise RetrySource(f"Incomplete NTA response for {url}")
    if not content or len(content) > limit or (length is not None and len(content) != int(length)):
        raise ManualReview(f"Unexpected NTA response size for {url}")
    return content


def page(content):
    try:
        return SourcePage(content)
    except ValueError as error:
        raise ManualReview(f"Cannot read NTA source page: {error}") from error


def link(base, href):
    try:
        return urljoin(base, href or "")
    except ValueError as error:
        raise ManualReview(f"Invalid link on NTA source page {base}") from error


def era_year(match):
    era, number = match.groups()
    return (1988 if era == "平成" else 2018) + (1 if number == "元" else int(number))


def catalog_years(catalog, retained_year):
    headings = [match for label in catalog.labels("h2")
                if (match := re.fullmatch(EDITION + "財産評価基準を見る", label))]
    if len(headings) != 1 or catalog.labels("title") != ["財産評価基準書|国税庁"]:
        raise ManualReview("Cannot identify the latest year on the NTA index")
    latest = era_year(headings[0])
    if headings[0][1] != "令和" or latest < retained_year:
        raise ManualReview("NTA index reversed the latest release year")

    years = {latest}
    for href, label in catalog.links():
        match = re.fullmatch(EDITION, label)
        url = link(maps.INDEX, href)
        if not match and not EDITION_INDEX.fullmatch(url):
            continue
        if not match:
            raise ManualReview(f"Missing year label for NTA index link {url}")
        year = era_year(match)
        if (not maps.FIRST_YEAR <= year < latest or year in years
                or url != f"{maps.ORIGIN}{maps.edition_path(year)}/index.htm"):
            raise ManualReview(f"Unexpected NTA index year link: {label!r}, {url}")
        years.add(year)
    if not set(range(retained_year, latest + 1)).issubset(years):
        raise ManualReview("NTA index is missing a year in the release sequence")
    return range(retained_year, latest + 1)


def observe_pdf(opener, source, *, pending):
    year, map_url, pdf_url = (source[key] for key in ("year", "mapUrl", "pdfUrl"))
    map_page = page(download(opener, map_url, pending=pending))
    titles = map_page.labels("title")
    title = re.fullmatch(rf"{EDITION}財産評価基準書{maps.SHEET}-路線価図\|国税庁", titles[0]) if len(titles) == 1 else None
    if title is None or title[1] != "令和" or era_year(title) != year:
        raise ManualReview(f"Unexpected NTA sheet or edition on {map_url}")
    links = map_page.links()
    ward = [link(map_url, href) for href, label in links if label == "堺市西区(町丁名索引)"]
    if ward != [link(map_url, "../g33105fr.htm")]:
        raise ManualReview(f"Unexpected NTA ward on {map_url}")
    pdf = [link(map_url, href) for href, label in links if label == "路線価図(PDF)のみを表示"]
    if pdf != [pdf_url]:
        raise ManualReview(f"Unexpected NTA PDF link on {map_url}")
    content = download(opener, pdf_url, pending=pending)
    if not re.match(rb"%PDF-[12]\.[0-9][\r\n]", content) or not content.rstrip().endswith(b"%%EOF"):
        raise ManualReview(f"Unexpected PDF format for {pdf_url}")
    return {"pdfBytes": len(content), "pdfSha256": sha256(content).hexdigest()}


def observe(repo):
    try:
        retained = (repo / maps.RAW / "manifest.json").read_bytes()
        manifest = json.loads(retained)
        sources = maps.manifest_sources(manifest)
    except (OSError, ValueError) as error:
        raise LocalUpdateError(f"Cannot verify retained NTA road map manifest: {error}") from error

    opener = build_opener(NoRedirect())
    latest = sources[-1]
    years = catalog_years(page(download(opener, maps.INDEX)), latest["year"])
    digest_years = {revision["pdfSha256"]: entry["year"]
                    for entry in sources for revision in entry["revisions"]}
    changes = []
    for year in years:
        source = maps.source_entry(year)
        is_new = year > latest["year"]
        revision = observe_pdf(opener, source, pending=is_new)
        other_year = digest_years.setdefault(revision["pdfSha256"], year)
        if other_year != year:
            raise RetrySource(f"NTA road map URL for {year} returned a PDF already observed for {other_year}")
        if is_new:
            entry = {**source, "revisions": []}
            sources.append(entry)
        else:
            entry = latest
            if revision == entry["revisions"][-1]:
                continue
            if revision["pdfSha256"] == entry["revisions"][-1]["pdfSha256"]:
                raise LocalUpdateError(f"Retained NTA PDF size disagrees with its digest for {year}")
        entry["revisions"].append(revision)
        changes.append({"kind": "new-year" if is_new else "replacement", **source,
                        "revision": len(entry["revisions"]), **revision})
    candidate = {"through": years[-1], "retainedManifestSha256": sha256(retained).hexdigest(), "changes": changes}
    return (candidate if changes else None), manifest


def check(repo: Path) -> dict | None:
    candidate, _ = observe(repo)
    return candidate


def prepare(repo: Path, stage: Path, candidate: dict) -> None:
    observed, manifest = observe(repo)
    if observed is None or observed != candidate:
        raise RetrySource("NTA road map source or retained manifest changed since discovery")
    target = stage / maps.RAW / "manifest.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(maps.json_bytes(manifest))
    maps.write_current(stage / maps.PUBLISHED, maps.build_release(target))
