#!/usr/bin/env python3
"""Audit the retained MLIT redevelopment or district-plan sources."""

import argparse
from datetime import date
import gzip
from hashlib import sha256
from html.parser import HTMLParser
from http.client import HTTPException
from io import BytesIO
import json
from pathlib import Path
import re
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zlib import error as CompressionError

from publish_urban_district_plans import DATASET as DISTRICT_DATASET, RAW as DISTRICT_RAW
from publish_urban_district_plans_comparison import PREVIOUS_AS_OF as PREVIOUS_DISTRICT_AS_OF
from publish_urban_redevelopment import DATASET, MLIT, RAW


INDEX = MLIT + "genkyou.html"
YEAR_PAGE = re.compile(re.escape(MLIT) + r"toshi_tosiko_tk_[0-9]{6}\.html")
XLS_URL = re.compile(re.escape(MLIT) + r"content/[0-9]{9}\.xls")
SHA256 = re.compile(r"[a-f0-9]{64}")
XLS_SIGNATURE = bytes.fromhex("d0cf11e0a1b11ae1")
HTML_LIMIT = 256 * 1024
XLS_LIMIT = 4 * 1024 * 1024
SEPARATORS = {"br", "div", "p", "li", "td", "h1", "h2", "h3", "h4"}
IGNORED = {"script", "style", "head"}


def normalized(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


class Listing(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.lines = []
        self.parts = []
        self.links = []
        self.anchor = None
        self.ignored = 0
        self.feed(body.decode("utf-8-sig"))
        self.close()
        self.end_line()

    def end_line(self):
        text = normalized("".join(self.parts))
        if text:
            self.lines.append((text, self.links))
        self.parts = []
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag in IGNORED:
            self.ignored += 1
        if self.ignored:
            return
        if tag in SEPARATORS:
            self.end_line()
        if tag == "a":
            self.anchor = (dict(attrs).get("href", ""), [])

    def handle_endtag(self, tag):
        if tag in IGNORED and self.ignored:
            self.ignored -= 1
            return
        if self.ignored:
            return
        if tag == "a" and self.anchor is not None:
            href, parts = self.anchor
            self.links.append((normalized("".join(parts)), href))
            self.anchor = None
        if tag in SEPARATORS:
            self.end_line()

    def handle_data(self, data):
        if self.ignored:
            return
        self.parts.append(data)
        if self.anchor is not None:
            self.anchor[1].append(data)


def unique_position(lines, label):
    matches = [position for position, (text, _) in enumerate(lines) if text.lstrip("・") == label]
    if len(matches) != 1:
        raise ValueError(f"Expected one official heading: {label}")
    return matches[0]


def parse_index(body):
    lines = Listing(body).lines
    start = unique_position(lines, "【調査結果】")
    years = {}
    for text, links in lines[start + 1:]:
        match = re.fullmatch(r"令和([0-9]+)年調査結果", text)
        if not match:
            continue
        year = 2018 + int(match[1])
        url = urljoin(INDEX, links[0][1]) if len(links) == 1 and links[0][0] == text else ""
        if year in years or not YEAR_PAGE.fullmatch(url):
            raise ValueError(f"Ambiguous or unfamiliar official annual page for {year}")
        years[year] = url
    if not years:
        raise ValueError("No recognizable annual pages below the official results heading")
    return years


def section(lines, heading, ends):
    start = unique_position(lines, heading)
    end = next((i for i in range(start + 1, len(lines)) if ends.match(lines[i][0].lstrip("・"))), len(lines))
    return lines[start + 1:end]


def parse_edition(body, page_url, as_of, *, district_plans=False):
    lines = Listing(body).lines
    reference = date.fromisoformat(as_of)
    era = reference.year - 2018
    unique_position(lines, f"○令和{era}年調査結果(令和{era}年{reference.month}月{reference.day}日現在)")
    if district_plans:
        table = section(lines, "No11地区計画等", re.compile(r"No[0-9]+"))
        title, number, chapter_number, table_name = "(1)地区計画", "(1)", 11, "district-plan"
    else:
        chapter = section(lines, "No9市街地開発事業", re.compile(r"No[0-9]+"))
        table = section(chapter, "(4)市街地再開発事業", re.compile(r"\([0-9]+\)"))
        title, number, chapter_number, table_name = "[1]市街地再開発事業", "(4) [1]", 9, "redevelopment"
    candidates = [(text, links) for text, links in table if text.startswith(title)
                  or (district_plans and any(label == title for label, _ in links))]
    if len(candidates) != 1:
        raise ValueError(f"Expected one {number} {table_name} table within chapter No.{chapter_number}")
    text, links = candidates[0]
    url = urljoin(page_url, links[0][1]) if len(links) == 1 and links[0][0] == title else ""
    if not text.startswith(title) or not XLS_URL.fullmatch(url):
        raise ValueError(f"The official {number} table has no recognized individual XLS link")
    note = text[len(title):]
    label = re.fullmatch(r"\(R([0-9]+)\.([0-9]+)\.([0-9]+)(?:修正|訂正)\)", note)
    if note and not label:
        raise ValueError("Unrecognized official correction notation for the individual XLS")
    corrected = date(2018 + int(label[1]), int(label[2]), int(label[3])).isoformat() if label else None
    if corrected and corrected < as_of:
        raise ValueError("The displayed correction predates the survey")
    return {"source": page_url, "archiveSource": url, "correctedOn": corrected, "correctionLabel": note}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SourceReadError(OSError):
    pass


def fetch(url, *, xls=False):
    headers = {"Accept-Encoding": "identity" if xls else "gzip", "User-Agent": "urban-ledger-source-audit/1.0"}
    request = Request(url, headers=headers)
    with build_opener(NoRedirect()).open(request, timeout=30) as response:
        limit = XLS_LIMIT if xls else HTML_LIMIT
        body = response.read(limit + 1)
        if not body or len(body) > limit or response.status != 200:
            raise SourceReadError("Unexpected response status or body size")
        declared_length = response.headers.get("Content-Length")
        if declared_length is not None and declared_length != str(len(body)):
            raise SourceReadError("Response body length differs from Content-Length")
        encoding = response.headers.get("Content-Encoding", "identity").lower()
        if not xls and encoding == "gzip":
            with gzip.GzipFile(fileobj=BytesIO(body)) as compressed:
                body = compressed.read(limit + 1)
        elif encoding != "identity":
            raise SourceReadError("Unexpected Content-Encoding")
        if not body or len(body) > limit or (xls and not body.startswith(XLS_SIGNATURE)):
            raise SourceReadError("Unexpected response size or XLS file signature")
        return body


def read_accepted(directory, dataset=DATASET):
    entry = json.loads((directory / "manifest.json").read_bytes())
    as_of = entry["asOf"]
    corrected_on = entry.get("correctedOn")
    if (entry["dataset"] != dataset or date.fromisoformat(as_of).isoformat() != as_of
            or not as_of.endswith("-03-31") or not YEAR_PAGE.fullmatch(entry["source"])
            or (corrected_on is None and dataset != DISTRICT_DATASET)
            or (corrected_on is not None and (date.fromisoformat(corrected_on).isoformat() != corrected_on
                                              or corrected_on < as_of))
            or not XLS_URL.fullmatch(entry["archiveSource"]) or not SHA256.fullmatch(entry["archiveSha256"])
            or Path(entry["file"]).name != entry["file"] or not entry["file"].endswith(".xls")
            or type(entry["archiveBytes"]) is not int or not 0 < entry["archiveBytes"] <= XLS_LIMIT):
        raise ValueError("Invalid accepted edition manifest")
    archive = directory / entry["file"]
    if (archive.stat().st_size != entry["archiveBytes"]
            or sha256(archive.read_bytes()).hexdigest() != entry["archiveSha256"]):
        raise ValueError(f"Retained archive differs from the accepted manifest: {archive}")
    return {**entry, "correctedOn": corrected_on}


def accepted_editions(raw):
    current = read_accepted(raw)
    previous_date = current["previousAsOf"]
    if date.fromisoformat(previous_date).isoformat() != previous_date or previous_date >= current["asOf"]:
        raise ValueError("Invalid previous survey date")
    previous = read_accepted(raw.parent / previous_date)
    if previous["asOf"] != previous_date:
        raise ValueError("The previous manifest does not match the accepted reference date")
    return current, previous


def accepted_district_editions(raw, include_previous):
    current = read_accepted(raw, DISTRICT_DATASET)
    if not include_previous:
        return (current,)
    previous = read_accepted(raw.parent / PREVIOUS_DISTRICT_AS_OF, DISTRICT_DATASET)
    if previous["asOf"] != PREVIOUS_DISTRICT_AS_OF or previous["asOf"] >= current["asOf"]:
        raise ValueError("The previous district-plan manifest does not match the comparison dates")
    return current, previous


def error_details(error):
    if isinstance(error, HTTPError):
        return f"HTTP {error.code}"
    return str(error) if isinstance(error, SourceReadError) else type(error).__name__


TRANSPORT_FAILURES = (URLError, OSError, EOFError, HTTPException, CompressionError)


def audit(entries, request=fetch):
    known = {int(entry["asOf"][:4]) for entry in entries}
    pages = {}
    try:
        pages = parse_index(request(INDEX))
        new_years = [{"year": year, "source": url} for year, url in sorted(pages.items()) if year > max(known)]
        missing_years = sorted(known - pages.keys())
        index = {"status": "table_unknown" if missing_years else "new_year" if new_years else "unchanged",
                 "newYears": new_years, "missingAcceptedYears": missing_years}
    except TRANSPORT_FAILURES as error:
        index = {"status": "http_failed", "detail": error_details(error)}
    except ValueError as error:
        index = {"status": "table_unknown", "detail": str(error)}

    results = []
    for entry in entries:
        as_of = entry["asOf"]
        page = pages.get(int(as_of[:4]), entry["source"])
        result = {"asOf": as_of, "source": page, "accepted": {key: entry[key] for key in
                  ("source", "archiveSource", "correctedOn", "archiveSha256")}}
        results.append(result)
        try:
            table = parse_edition(request(page), page, as_of, district_plans=entry.get("dataset") == DISTRICT_DATASET)
        except TRANSPORT_FAILURES as error:
            result.update(status="http_failed", stage="catalogue", detail=error_details(error))
            continue
        except ValueError as error:
            result.update(status="table_unknown", detail=str(error))
            continue
        result.update(table)
        locator_changed = any(table[key] != entry[key] for key in ("source", "archiveSource"))
        correction_changed = table["correctedOn"] != entry["correctedOn"]
        try:
            archive = request(table["archiveSource"], xls=True)
        except TRANSPORT_FAILURES as error:
            result.update(status="http_failed", stage="archive", detail=error_details(error))
            continue
        digest = sha256(archive).hexdigest()
        result.update(observedArchiveSha256=digest, observedArchiveBytes=len(archive))
        if digest != entry["archiveSha256"]:
            same_correction_date = not correction_changed and table["correctedOn"] is not None
            result["status"] = "same_day_content_change" if same_correction_date else "content_change"
        else:
            result["status"] = ("locator_changed" if locator_changed else
                                "correction_date_only" if correction_changed else "same_sha256")
    statuses = {index["status"], *(result["status"] for result in results)}
    outcome = ("incomplete" if statuses & {"table_unknown", "http_failed"} else
               "review" if statuses - {"unchanged", "same_sha256"} else "unchanged")
    return {"status": outcome, "index": index, "editions": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--district-plans", action="store_true", help="Audit the current district-plan survey")
    modes.add_argument("--district-plans-comparison", action="store_true", help="Audit both district-plan comparison surveys")
    parser.add_argument("--raw", type=Path, help="Directory of the accepted latest survey manifest")
    args = parser.parse_args()
    try:
        if args.district_plans or args.district_plans_comparison:
            entries = accepted_district_editions(args.raw or DISTRICT_RAW, args.district_plans_comparison)
        else:
            entries = accepted_editions(args.raw or RAW)
        report = audit(entries)
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit({"unchanged": 0, "review": 1, "incomplete": 2}[report["status"]])


if __name__ == "__main__":
    main()
