#!/usr/bin/env python3
"""Archive Osaka City ward PDFs and their hashes after checking the attachment license."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
from html import unescape
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import HTTPRedirectHandler, Request, build_opener

from osaka_city_retail import JAPAN, MAX_HTML_BYTES, WARD_CODES
from publish_osaka_standard_roads import (
    DATASET, LICENSE, MAX_PDF_BYTES, RAW, SOURCE, attachment_filename, build_release, guide_years,
)
from publish_retail_rent import json_bytes
from source_update_errors import PublicationPending, ManualReview, RetrySource, is_transient, source_transport, validate_source


CITY_BASE = "https://www.city.osaka.lg.jp/zaisei/"
GUIDE = "標準宅地一覧表のみかた"
ATTACHMENT_BLOCK = re.compile(r'<div class="mol_attachfileblock">(.*?)</div>', re.DOTALL)
LICENSE_BLOCK = re.compile(r'<ul class="mol_ccbytop"[^>]*>(.*?)</ul>', re.DOTALL)
LINK = re.compile(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>(.+?)</a>', re.DOTALL)
PDF_LABEL = re.compile(r"(.+?)\(PDF形式(?:,\s*([0-9]+\.[0-9]{2})KB)?\)")


@dataclass(frozen=True)
class Listing:
    updated_on: str
    base_year: int
    urls: dict[str, str]
    sizes_kib: dict[str, str]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(url, content_type, limit):
    if url == SOURCE:
        if content_type != "text/html" or limit != MAX_HTML_BYTES:
            raise ValueError("Invalid Osaka City index download parameters")
    else:
        attachment_filename(url, guide=url.rsplit("/", 1)[-1].startswith("R"))
        if content_type != "application/pdf" or limit != MAX_PDF_BYTES:
            raise ValueError("Invalid Osaka City PDF download parameters")
    request = Request(url, headers={
        "User-Agent": "urban-ledger/1.0 (+https://github.com/BootGeekun/urban-ledger)",
        "Accept": content_type,
        "Accept-Encoding": "identity",
        "Cache-Control": "no-cache",
    })
    deadline = monotonic() + 50
    with source_transport():
        try:
            with build_opener(NoRedirect()).open(request, timeout=25) as response:
                if (response.status != 200 or response.geturl() != url or response.headers.get_content_type() != content_type
                        or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                    raise ManualReview(f"Unexpected Osaka City response format: {url}")
                length = response.headers.get("Content-Length")
                if length is not None and (not length.isdecimal() or not 0 < int(length) <= limit):
                    raise ManualReview(f"Unexpected Osaka City response length: {url}")
                body = bytearray()
                while len(body) <= limit:
                    if monotonic() > deadline:
                        raise RetrySource(f"Timed out reading Osaka City response: {url}")
                    block = response.read1(min(65536, limit + 1 - len(body)))
                    if not block:
                        break
                    body.extend(block)
        except HTTPError as error:
            error.close()
            if 300 <= error.code < 400:
                raise ManualReview(f"Osaka City source URL moved (HTTP {error.code}): {url}") from error
            if error.code in (404, 410):
                if url != SOURCE:
                    raise RetrySource(f"Partial Osaka City publication: linked PDF unavailable (HTTP {error.code}): {url}") from error
                raise ManualReview(f"Osaka City index unavailable (HTTP {error.code}): {url}") from error
            if is_transient(error):
                raise
            raise ManualReview(f"Unexpected Osaka City HTTP status {error.code}: {url}") from error
        except URLError as error:
            if is_transient(error):
                raise
            raise ManualReview(f"Could not verify the Osaka City connection: {url}") from error
    if len(body) > limit:
        raise ManualReview(f"Osaka City response exceeds the size limit: {url}")
    if length is not None and len(body) != int(length):
        raise RetrySource(f"Incomplete Osaka City response: {url}")
    if not body:
        raise ManualReview(f"Unexpected Osaka City response length: {url}")
    return bytes(body)


def parse_listing(body):
    html = body.decode("utf-8")
    title = '固定資産税路線価及び標準宅地一覧表'
    document_base = re.findall(r'<base\b[^>]*\bhref="([^"]+)"', html)
    update = re.findall(r'<div class="page_day01"><p>([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日</p></div>', html)
    base_year = re.findall(r"<h2>令和([1-9][0-9]*)基準年度分</h2>", html)
    blocks = [block for block in ATTACHMENT_BLOCK.findall(html) if "区別の標準宅地一覧" in block]
    if f'<meta property="og:title" content="{title}" />' not in html or len(update) != 1 or len(base_year) != 1:
        raise ValueError("Unexpected Osaka City standard land index title, date or base fiscal year")
    if document_base and document_base != [CITY_BASE]:
        raise ValueError("Unexpected Osaka City standard land index base URL")
    if not blocks and re.search(r"標準宅地一覧表[^。]{0,50}(?:準備中|掲載予定|公表予定)", re.sub(r"<[^>]+>", "", html)):
        raise PublicationPending("Awaiting Osaka City standard land publication. The city lists the tables as pending.")
    if len(blocks) != 1:
        raise ValueError("Unexpected Osaka City standard land attachment block")
    block, = blocks
    license_note = LICENSE_BLOCK.search(block)
    if license_note is None or f'href="{LICENSE}"' not in license_note[1]:
        raise ValueError("Missing CC BY 4.0 on the Osaka City standard land attachment block")

    urls = {}
    sizes_kib = {}
    links = block[:license_note.start()]
    parsed_links = LINK.findall(links)
    if len(parsed_links) != len(re.findall(r"<a\b", links)):
        raise ValueError("Unexpected link markup in Osaka City standard land attachment block")
    for href, contents in parsed_links:
        label = unescape(re.sub(r"<[^>]+>", "", contents)).strip()
        item = PDF_LABEL.fullmatch(label)
        if item is None or item[1] in urls or (item[1] not in WARD_CODES and item[1] != GUIDE):
            raise ValueError(f"Unexpected or duplicate Osaka City attachment label: {label}")
        name = item[1]
        url = urljoin(CITY_BASE, unescape(href))
        attachment_filename(url, guide=name == GUIDE)
        urls[name] = url
        if item[2] is not None:
            sizes_kib[name] = item[2]
    if len(set(urls.values())) != len(urls):
        raise ValueError("Duplicate Osaka City PDF URLs")
    missing = {GUIDE, *WARD_CODES} - urls.keys()
    if missing:
        raise RetrySource(f"Partial Osaka City publication: missing links for {', '.join(sorted(missing))}")
    return Listing(date(*map(int, update[0])).isoformat(), 2018 + int(base_year[0]), urls, sizes_kib)


def read_listing(body):
    listing = parse_listing(body)
    guide = listing.urls[GUIDE]
    return listing.updated_on, listing.base_year, guide, {name: listing.urls[name] for name in WARD_CODES}


def fetch_listing():
    with validate_source(), source_transport():
        body = fetch(SOURCE, "text/html", MAX_HTML_BYTES)
        return parse_listing(body), sha256(body).hexdigest()


def read_pdf(url):
    with validate_source(), source_transport():
        data = fetch(url, "application/pdf", MAX_PDF_BYTES)
        if not data.startswith(b"%PDF-"):
            raise ValueError(f"Osaka City attachment is not a PDF: {url}")
    return data


def read_pdfs(listing, names):
    with ThreadPoolExecutor(max_workers=4) as workers:
        sources = workers.map(read_pdf, (listing.urls[name] for name in names))
        return dict(zip(names, sources, strict=True))


def pdf_reference(url, data):
    return {"file": url.rsplit("/", 1)[-1], "url": url, "sha256": sha256(data).hexdigest(), "bytes": len(data)}


def matches_display_size(listing, name, size):
    displayed = listing.sizes_kib.get(name)
    # The city displays two decimal places in KiB, so the rounding interval is 5.12 bytes.
    return displayed is None or abs(int(displayed.replace(".", "")) * 1024 - size * 100) <= 512


def write_snapshot(directory, listing, listing_sha, retrieved_on, data):
    with validate_source():
        for name, body in data.items():
            if not matches_display_size(listing, name, len(body)):
                raise RetrySource(f"Partial Osaka City publication: {name} PDF size disagrees with the index")
        years = guide_years(data[GUIDE])
        if years[0] != listing.base_year:
            if (years[0] - listing.base_year) % 3 == 0:
                raise RetrySource(f"Partial Osaka City publication: index base {listing.base_year} disagrees with guide years {years}")
            raise ValueError(f"Unexpected Osaka City adjustment-rate years for base {listing.base_year}: {years}")
        refs = {name: pdf_reference(listing.urls[name], content) for name, content in data.items()}
        metadata = {
            "dataset": DATASET,
            "source": SOURCE,
            "license": LICENSE,
            "siteUpdatedOn": listing.updated_on,
            "retrievedOn": retrieved_on.isoformat(),
            "baseFiscalYear": listing.base_year,
            "years": years,
            "listingSha256": listing_sha,
            "guide": refs[GUIDE],
            "wards": [
                {"areaCode": code, "areaName": name, **refs[name]}
                for name, code in sorted(WARD_CODES.items(), key=lambda ward: ward[1])
            ],
        }
        directory.mkdir()
        for name, content in data.items():
            (directory / refs[name]["file"]).write_bytes(content)
        (directory / "manifest.json").write_bytes(json_bytes(metadata))
        release = build_release(directory)
    return metadata, release


def collect(output):
    if output.exists():
        raise FileExistsError(f"Use a new output directory to retain previous Osaka City PDFs: {output}")
    listing, _ = fetch_listing()
    pdfs = read_pdfs(listing, list(listing.urls))
    observed, listing_sha = fetch_listing()
    if observed != listing:
        raise RetrySource("The Osaka City index changed during retrieval")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        directory = Path(temporary) / "snapshot"
        metadata, _ = write_snapshot(directory, listing, listing_sha, datetime.now(JAPAN).date(), pdfs)
        directory.rename(output)
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=RAW)
    args = parser.parse_args()
    metadata = collect(args.output)
    print(f"Archived {len(metadata['wards'])} Osaka City ward PDFs and the guide in {args.output}")


if __name__ == "__main__":
    main()
