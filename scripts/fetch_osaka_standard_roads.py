#!/usr/bin/env python3
"""Archive Osaka City ward PDFs and their hashes after checking the attachment license."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import urljoin
from urllib.request import Request, build_opener

from osaka_city_retail import JAPAN, MAX_HTML_BYTES, NoRedirect, WARD_CODES
from publish_osaka_standard_roads import (
    ATTACHMENTS, DATASET, LICENSE, MAX_PDF_BYTES, RAW, SOURCE, build_release, condensed, pdf_text,
)


CITY_BASE = "https://www.city.osaka.lg.jp/zaisei/"
ATTACHMENT_BLOCK = re.compile(r'<div class="mol_attachfileblock">(.*?)</div>', re.DOTALL)
LICENSE_BLOCK = re.compile(r'<ul class="mol_ccbytop"[^>]*>(.*?)</ul>', re.DOTALL)
LINK = re.compile(r'<a href="([^"]+)">(.+?)</a>', re.DOTALL)


def fetch(url, content_type, limit):
    request = Request(url, headers={
        "User-Agent": "urban-ledger/1.0 (+https://github.com/BootGeekun/urban-ledger)",
        "Accept": content_type,
        "Accept-Encoding": "identity",
    })
    with build_opener(NoRedirect()).open(request, timeout=25) as response:
        if (response.status != 200 or response.geturl() != url or response.headers.get_content_type() != content_type
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
            raise ValueError(f"Unexpected Osaka City response: {url}")
        body = response.read(limit + 1)
        if not 0 < len(body) <= limit:
            raise ValueError(f"Unexpected Osaka City response length: {url}")
    return body


def read_listing(body):
    html = body.decode("utf-8")
    title = '固定資産税路線価及び標準宅地一覧表'
    update = re.search(r'<div class="page_day01"><p>([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日</p></div>', html)
    base_year = re.search(r"<h2>令和([0-9]+)基準年度分</h2>", html)
    blocks = [block for block in ATTACHMENT_BLOCK.findall(html) if "区別の標準宅地一覧" in block]
    if f'<meta property="og:title" content="{title}" />' not in html or not update or not base_year or len(blocks) != 1:
        raise ValueError("Unexpected Osaka City standard land index")
    block = blocks[0]
    license_note = LICENSE_BLOCK.search(block)
    if license_note is None or f'href="{LICENSE}"' not in license_note[1]:
        raise ValueError("Missing CC BY 4.0 on the Osaka City standard land attachment block")

    wards = {}
    guide = None
    for href, contents in LINK.findall(block[:license_note.start()]):
        label = unescape(re.sub(r"<[^>]+>", "", contents)).split("(PDF形式", 1)[0]
        url = urljoin(CITY_BASE, unescape(href))
        if label == "標準宅地一覧表のみかた":
            if guide is not None or not re.fullmatch(re.escape(ATTACHMENTS) + r"R[0-9]+\.pdf", url):
                raise ValueError("Unexpected Osaka City standard land guide")
            guide = url
        else:
            if (label not in WARD_CODES or label in wards
                    or not re.fullmatch(re.escape(ATTACHMENTS) + r"[0-9]{2}\.pdf", url)):
                raise ValueError(f"Unexpected Osaka City ward attachment: {label}")
            wards[label] = url
    if guide is None or set(wards) != set(WARD_CODES) or len(set(wards.values())) != len(wards):
        raise ValueError("Missing or duplicate Osaka City ward PDFs")
    return date(*map(int, update.groups())).isoformat(), 2018 + int(base_year[1]), guide, wards


def download_pdf(directory, url):
    data = fetch(url, "application/pdf", MAX_PDF_BYTES)
    if not data.startswith(b"%PDF-"):
        raise ValueError(f"Osaka City attachment is not a PDF: {url}")
    filename = url.rsplit("/", 1)[-1]
    (directory / filename).write_bytes(data)
    return {"file": filename, "url": url, "sha256": sha256(data).hexdigest(), "bytes": len(data)}


def collect(output):
    if output.exists():
        raise FileExistsError(f"Use a new output directory to retain previous Osaka City PDFs: {output}")
    updated_on, base_year, guide_url, ward_urls = read_listing(fetch(SOURCE, "text/html", MAX_HTML_BYTES))
    retrieved_on = datetime.now(JAPAN).date().isoformat()
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        directory = Path(temporary) / "snapshot"
        directory.mkdir()
        guide = download_pdf(directory, guide_url)
        guide_text = condensed(pdf_text((directory / guide["file"]).read_bytes()))
        years = [2018 + int(year) for year in re.findall(r"「令和([0-9]+)年度修正率」欄", guide_text)]
        with ThreadPoolExecutor(max_workers=4) as workers:
            sources = workers.map(lambda url: download_pdf(directory, url), ward_urls.values())
        entries = [
            {"areaCode": WARD_CODES[name], "areaName": name, **entry}
            for name, entry in zip(ward_urls, sources, strict=True)
        ]
        metadata = {
            "dataset": DATASET,
            "source": SOURCE,
            "license": LICENSE,
            "siteUpdatedOn": updated_on,
            "retrievedOn": retrieved_on,
            "baseFiscalYear": base_year,
            "years": years,
            "guide": guide,
            "wards": sorted(entries, key=lambda entry: entry["areaCode"]),
        }
        (directory / "manifest.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        build_release(directory)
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
