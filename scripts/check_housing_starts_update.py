#!/usr/bin/env python3
"""Check the e-Stat housing starts Table 18 listing without downloading workbooks."""

import argparse
from datetime import date
from gzip import GzipFile
from hashlib import sha256
from html.parser import HTMLParser
from io import BytesIO
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen

from housing_starts_source import FIRST_YEAR, RAW, validate_years
from source_update_errors import ManualReview, TRANSPORT_ERRORS, fail, source_transport, validate_source


FILE_LIST = "https://www.e-stat.go.jp/stat-search/files"
QUERY = {
    "layout": "dataset", "cycle": "7", "toukei": "00600120", "tstat": "000001016966", "tclass1val": "0",
    "metadata": "1", "data": "0", "query": '"利用関係別、構造別、建て方別／戸数、床面積"',
}
PAGE_SIZE = 50
MAX_PAGES = 2
MAX_BYTES = 1024 * 1024
OBSERVATION = "listing-observation.json"


def normalized(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


TITLE = normalized("（新設住宅）利用関係別、構造別、建て方別／戸数、床面積")


def page_url(page):
    return f"{FILE_LIST}?{urlencode({'page': page, **QUERY})}"


class Listing(HTMLParser):
    def __init__(self, body, *, file_type="EXCEL"):
        super().__init__()
        self.file_type = file_type
        self.download_field = file_type.lower()
        self.articles = []
        self.totals = []
        self.pages = []
        self.article = None
        self.capture = None
        self.feed(body)
        self.close()

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        classes = (attrs.get("class") or "").split()
        if tag == "article" and "stat-resource_list-item-dataset" in classes:
            self.article = {"labels": [], "fields": [], "details": [], self.download_field: []}
        if tag == "a" and self.article is not None:
            if attrs.get("data-key") == "uid":
                self.article["details"].append(attrs)
            if attrs.get("data-file_type") == self.file_type:
                self.article[self.download_field].append(attrs)
        if self.capture is not None:
            return
        if "js-total_resource" in classes:
            self.capture = (tag, self.totals, [])
        elif "stat-paginate-index" in classes:
            self.capture = (tag, self.pages, [])
        elif self.article is not None:
            if tag == "li" and "stat-resource_list-detail-item" in classes:
                self.capture = (tag, self.article["fields"], [])
            elif tag == "span" and "stat-separator" in classes:
                self.capture = (tag, self.article["labels"], [])

    def handle_data(self, value):
        if self.capture is not None:
            self.capture[2].append(value)

    def handle_endtag(self, tag):
        if self.capture is not None and self.capture[0] == tag:
            _, target, parts = self.capture
            target.append(normalized("".join(parts)))
            self.capture = None
        if tag == "article" and self.article is not None:
            self.articles.append(self.article)
            self.article = None


def read_page(page, *, url=None):
    url = url or page_url(page)
    request = Request(url, headers={"Accept-Encoding": "gzip", "Cache-Control": "no-cache"})
    with urlopen(request, timeout=20) as response:
        if (response.geturl() != url or response.status != 200 or response.headers.get_content_type() != "text/html"):
            raise ManualReview(f"Unexpected e-Stat listing response for page {page}")
        encoding = response.headers.get("Content-Encoding", "identity")
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES or encoding not in {"identity", "gzip"}:
        raise ManualReview(f"Unexpected e-Stat HTML body for page {page}")
    with validate_source(EOFError, OSError):
        if encoding == "gzip":
            with GzipFile(fileobj=BytesIO(raw)) as expanded:
                raw = expanded.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ManualReview(f"Expanded e-Stat HTML exceeds the limit for page {page}")
        return raw.decode("utf-8")


def row_reference(row, query=QUERY, *, file_type="EXCEL"):
    downloads = row[file_type.lower()]
    if len(row["details"]) != 1 or len(downloads) != 1:
        raise ValueError("missing or multiple table links")
    detail, asset = row["details"][0], downloads[0]
    file_kind = {"EXCEL": "0", "CSV": "1"}[file_type]
    url = urlsplit(detail["href"])
    links = parse_qs(url.query)
    stat_id, = links["stat_infid"]
    download = urlsplit(asset["href"])
    if (url.scheme or url.netloc or url.fragment or url.path != "/stat-search/files"
            or any(links.get(key) != [query[key]] for key in ("cycle", "toukei", "tstat", "tclass1", "tclass2", "tclass2val")
                   if key in query)
            or not re.fullmatch(r"\d{12}", stat_id) or detail["data-value"] != stat_id
            or download.scheme or download.netloc or download.fragment
            or download.path != "/stat-search/file-download"
            or parse_qs(download.query) != {"statInfId": [stat_id], "fileKind": [file_kind]}):
        raise ValueError("unexpected e-Stat table or download link")
    file_id = asset["data-file_id"]
    release_count = asset["data-release_count"]
    if not re.fullmatch(r"\d{12}", file_id) or not re.fullmatch(r"[1-9]\d*", release_count):
        raise ValueError("missing or invalid e-Stat download revision metadata")
    return {"statisticalTableId": stat_id, "fileId": file_id, "releaseCount": int(release_count)}


def from_listing(fetch=read_page):
    first = Listing(fetch(1))
    if len(first.totals) != 1 or not re.fullmatch(r"[1-9]\d*", first.totals[0]):
        raise ManualReview("Missing or invalid e-Stat listing total")
    total = int(first.totals[0])
    pages = (total + PAGE_SIZE - 1) // PAGE_SIZE
    if pages > MAX_PAGES:
        raise ManualReview(f"e-Stat listing exceeds the {MAX_PAGES}-page limit ({pages} pages)")

    observed = {}
    unknown = []
    for number in range(1, pages + 1):
        listing = first if number == 1 else Listing(fetch(number))
        expected = min(PAGE_SIZE, total - (number - 1) * PAGE_SIZE)
        recognized_page = set(listing.pages) == {f"{number}/{pages}ページ"}
        if (listing.totals != first.totals or len(listing.articles) != expected
                or ((listing.pages or pages > 1) and not recognized_page)):
            raise ManualReview(f"Inconsistent e-Stat listing or unrecognized page structure on page {number}")

        for row in listing.articles:
            labels, fields = row["labels"], row["fields"]
            if not labels or len(fields) < 4:
                raise ManualReview(f"Unrecognized e-Stat table card on page {number}")
            if labels[0] != "18":
                continue
            period = fields[2].removeprefix("調査年月")
            match = re.fullmatch(r"(\d{4})年", period)
            if not match:
                if re.fullmatch(r"\d{4}年(?:度|\d{1,2}月(?:分)?)", period):
                    continue
                unknown.append({"period": period, "reason": "unrecognized_period"})
                continue
            year = int(match[1])
            try:
                if (labels != ["18", TITLE] or fields[:2] != ["建築着工統計調査", "住宅着工統計"]
                        or not fields[2].startswith("調査年月") or not fields[3].startswith("公開(更新)日")):
                    raise ValueError("unexpected table 18 title or metadata")
                updated = date.fromisoformat(fields[3].removeprefix("公開(更新)日"))
                if updated.year <= year:
                    raise ValueError("publication predates the end of the survey year")
                record = {"year": year, "publishedOrUpdated": updated.isoformat(), **row_reference(row)}
            except (ValueError, KeyError, TypeError) as error:
                unknown.append({"year": year, "reason": "unverified_table", "detail": str(error)})
            else:
                observed.setdefault(year, []).append(record)
    return observed, unknown, pages


def revision_for(candidates):
    return sha256(json.dumps(candidates, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def compare(retained, baseline, listing, expect_through=None):
    years = validate_years(retained)
    observed, unknown, pages = listing
    unknown = list(unknown)
    held = {row["year"]: row for row in retained}
    before = {row["year"]: row for row in baseline}
    if len(before) != len(baseline):
        raise ManualReview("Duplicate years in the stored e-Stat listing observation")
    candidates = []
    confirmed = []
    if expect_through is not None and expect_through != years[-1] + 1:
        raise ManualReview(f"The next supported year is {years[-1] + 1}")
    expected = set(years)
    if expect_through is not None:
        expected.add(expect_through)
    for year in sorted(expected | observed.keys()):
        rows = observed.get(year, [])
        if any(item.get("year") == year for item in unknown):
            continue
        if len(rows) != 1:
            unknown.append({"year": year, "reason": "missing" if not rows else "multiple", "matches": rows})
            continue
        row = rows[0]
        if not FIRST_YEAR <= year <= years[-1] + 1:
            unknown.append({"year": year, "reason": "unsupported_year"})
            continue
        confirmed.append(row)
        if year not in held:
            candidates.append({"kind": "new", **row})
            continue
        identity = ("statisticalTableId", "publishedOrUpdated")
        if any(row[key] != held[year][key] for key in identity):
            candidates.append({"kind": "corrected", **row})
        elif year not in before or any(before[year][key] != held[year][key] for key in identity):
            unknown.append({"year": year, "reason": "unverified_baseline"})
        elif any(row[key] != before[year][key] for key in ("fileId", "releaseCount")):
            candidates.append({"kind": "corrected", **row})
    return {"changed": bool(candidates), "needsReview": bool(unknown), "retainedThrough": years[-1],
            "revision": revision_for(candidates),
            "pages": pages, "candidates": candidates, "unknown": unknown,
            "observation": {"observedOn": date.today().isoformat(), "source": page_url(1), "files": confirmed}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=RAW / "manifest.json")
    parser.add_argument("--baseline", type=Path, default=RAW / OBSERVATION)
    parser.add_argument("--expect-through", type=int, help="require the next calendar year after its announced release")
    args = parser.parse_args()
    try:
        retained = json.loads(args.manifest.read_text(encoding="utf-8"))["files"]
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))["files"]
        with source_transport():
            report = compare(retained, baseline, from_listing(), args.expect_through)
        print(json.dumps(report, ensure_ascii=False))
        return ManualReview.exit_status if report["needsReview"] else 0
    except (OSError, ValueError, KeyError, TypeError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


if __name__ == "__main__":
    raise SystemExit(main())
