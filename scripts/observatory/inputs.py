"""Small readers for allowlisted public files, without credentials, scripts or Excel formula evaluation."""

import csv
from datetime import date
from hashlib import sha256
from html.parser import HTMLParser
from http.client import IncompleteRead
from io import BytesIO, StringIO
import json
import math
import re
from unicodedata import normalize
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, HTTPRedirectHandler, build_opener
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_STORED, ZIP_DEFLATED

from source_update_errors import content_length_header, source_transport


def require(ok, message):
    if not ok:
        raise ValueError(message)


def compact(value):
    return re.sub(r"\s+", "", normalize("NFKC", "" if value is None else str(value)))


def text(data):
    for codec in ("utf-8-sig", "cp932", "euc-jp"):
        try:
            return data.decode(codec)
        except UnicodeError:
            continue
    raise ValueError("Unknown source encoding")


def raw_json(value):
    return (
        json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode()


def digest(value):
    return sha256(raw_json(value)).hexdigest()


def number(value, *, nullable=False, integer=True, maximum=10**9):
    clean = compact(str(value))
    if nullable and clean in {"", "-", "—", "…", "X", "...", "*", "***", "None"}:
        return None
    require(
        re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", clean),
        "Unexpected numerical label",
    )
    result = float(clean.replace(",", ""))
    require(
        math.isfinite(result) and result <= maximum and (not integer or result.is_integer()),
        "Unexpected unit or range",
    )
    return int(result) if integer else result


def japanese_date(label):
    match = re.search(r"(令和|平成|R|H)?(元|[0-9]{1,4})[年.](\d{1,2})[月.](\d{1,2})", compact(label))
    require(match, "Missing official reference date")
    era, year, month, day = match.groups()
    y = (1 if year == "元" else int(year)) + (2018 if era in ("令和", "R") else 1988 if era else 0)
    require(1990 <= y <= 2150, "Unrecognized reference year")
    return date(y, int(month), int(day)).isoformat()


def columns(header, names):
    # A moved field is safe only when the exact label, including its unit, is unique.
    labels = list(map(compact, header))
    result = []
    for name in names:
        require(labels.count(compact(name)) == 1, f"Expected one column for {name}")
        result.append(labels.index(compact(name)))
    return result


def csv_rows(data):
    rows = list(csv.reader(StringIO(text(data), newline=""), strict=True))
    require(1 < len(rows) < 200000 and all(len(r) < 600 for r in rows), "Invalid CSV dimensions")
    return rows


class DocumentBase(HTMLParser):
    """Only an explicitly expected base may change the meaning of a relative attachment."""

    def __init__(self):
        super().__init__()
        self.bases = []

    def handle_starttag(self, tag, attrs):
        if tag == "base":
            self.bases.extend(v for k, v in attrs if k == "href")


def local_base(body, url, expected):
    doc = DocumentBase()
    doc.feed(text(body))
    doc.close()
    require(
        doc.bases == [expected]
        and url.startswith(expected)
        and expected.endswith("/")
        and urlsplit(expected).scheme == "https",
        "Check document base before following attachments",
    )
    return expected


class Page(HTMLParser):
    def __init__(self, data, base):
        super().__init__()
        self.links, self.rows, self.articles = [], [], []
        self.row_links, self._row_links = [], []
        self.base, self._a, self._row, self._cell, self._article = base, None, None, None, None
        self.feed(text(data))
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "a" and (href := dict(attrs).get("href")):
            self._a = (urljoin(self.base, href), [])
        if tag == "tr":
            self._row = []
            self._row_links = []
        if tag in ("td", "th") and self._row is not None:
            self._cell = []
        if tag == "article":
            self._article = ([], [])
        if tag in ("br", "p", "div") and self._cell is not None:
            self._cell.append("\n")

    def handle_data(self, data):
        if self._a is not None:
            self._a[1].append(data)
        if self._cell is not None:
            self._cell.append(data)
        if self._article is not None:
            self._article[1].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._a is not None:
            link = (self._a[0], " ".join("".join(self._a[1]).split()))
            self.links.append(link)
            if self._row is not None:
                self._row_links.append(link)
            if self._article is not None:
                self._article[0].append(link[0])
            self._a = None
        if tag in ("td", "th") and self._cell is not None:
            self._row.append("".join(self._cell).strip())
            self._cell = None
        if tag == "tr" and self._row:
            self.rows.append(self._row)
            self.row_links.append(self._row_links)
            self._row = None
        if tag == "article" and self._article is not None:
            self.articles.append((self._article[0], compact("".join(self._article[1]))))
            self._article = None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def allowed(url, roots):
    parts = urlsplit(url)
    # Match a complete audited origin and a path boundary, never a host suffix.
    return (
        url.isascii()
        and len(url) <= 700
        and parts.scheme == "https"
        and not parts.fragment
        and not re.search(r"[\x00-\x20\\]|\.\.|%2e|%2f|%5c", url, re.I)
        and any(url == root or (root.endswith("/") and url.startswith(root)) for root in roots)
    )


def download(url, limit):
    request = Request(
        url,
        headers={
            "User-Agent": "urban-ledger/1.0 (+https://github.com/BootGeekun/urban-ledger)",
            "Accept-Encoding": "identity",
        },
    )
    with source_transport(), build_opener(NoRedirect).open(request, timeout=26) as response:
        require(
            response.status == 200
            and response.url == url
            and response.headers.get("Content-Encoding", "identity") == "identity",
            "Incomplete official response",
        )
        length = content_length_header(response.headers)
        if length is not None:
            require(re.fullmatch(r"[0-9]{1,10}", length) and 0 < int(length) <= limit,
                    "Invalid or oversized public file length")
        data = response.read(limit + 1)
        if length is not None:
            # read(n) can stop at EOF without raising. Preserve the transport
            # retry hint so a dropped connection cannot quarantine this edition.
            if len(data) < int(length):
                raise IncompleteRead(data, int(length) - len(data))
            require(len(data) == int(length), "Unexpected public file size")
        return data


class Reader:
    def __init__(self, roots, fetch=download):
        self.roots, self.fetch, self.sources = roots, fetch, {}
        self.previous_listing = None
        self.remaining = 128 * 1024**2

    def __call__(self, url, limit=12 * 1024**2):
        require(allowed(url, self.roots), "Unregistered source URL or redirect")
        require(
            len(self.sources) < 55 and url not in self.sources, "Duplicate request or too many requests"
        )
        size = min(limit, self.remaining)
        data = self.fetch(url, size)
        require(0 < len(data) <= size, "Public download outside size limits")
        self.remaining -= len(data)
        self.sources[url] = {"url": url, "sha256": sha256(data).hexdigest(), "bytes": len(data)}
        return data

    def page(self, url):
        return Page(self(url), url)

    def ckan(self, url):
        result = json.loads(self(url))
        require(
            result.get("success") is True and result["result"]["state"] == "active", "Dataset inactive"
        )
        item = result["result"]
        require(
            item["license_id"] in ("cc-by", "cc-by-40-intl", "cc-by-4.0", "CC-BY-4.0"),
            "Unexpected catalogue license",
        )
        return item


class Workbook:
    """Bound the archive before reading selected sheets. Return one-based, sparse rows."""

    def __init__(self, body, *, large_table=False):
        self.large_table = large_table
        self.zip = ZipFile(BytesIO(body))
        entries = self.zip.infolist()
        require(
            len(entries) < 3000
            and len({x.filename for x in entries}) == len(entries)
            and sum(x.file_size for x in entries) < (200 if large_table else 160) * 1024**2
            and all(
                x.compress_type in (ZIP_STORED, ZIP_DEFLATED) and not x.flag_bits & 1 for x in entries
            ),
            "Suspicious workbook archive",
        )
        rels = self.xml("xl/_rels/workbook.xml.rels")
        paths = {e.get("Id"): e.get("Target") for e in rels if e.get("TargetMode") is None}
        self.sheets = {}
        for e in self.xml("xl/workbook.xml").findall("./{*}sheets/{*}sheet"):
            rid = next(v for k, v in e.items() if k.endswith("}id"))
            path = paths.get(rid, "")
            require(
                re.fullmatch(r"(?:/xl/)?worksheets/sheet\d+\.xml", path)
                and e.get("name") not in self.sheets,
                "Invalid Excel worksheet link",
            )
            self.sheets[e.get("name")] = path[1:] if path.startswith("/") else "xl/" + path
        require(
            0 < len(self.sheets) <= 500 and len(set(self.sheets.values())) == len(self.sheets),
            "Invalid worksheets",
        )
        self.strings = []
        if "xl/sharedStrings.xml" in self.zip.namelist():
            self.strings = [self.rich(cell) for cell in self.xml("xl/sharedStrings.xml")]

    def xml(self, path):
        require(self.zip.getinfo(path).file_size <= 30 * 1024**2, "Oversized worksheet")
        data = self.zip.read(path)
        require(
            b"<!DOCTYPE" not in data and b"<!ENTITY" not in data and b"\0" not in data,
            "External entities disabled",
        )
        return ET.fromstring(data)

    @staticmethod
    def rich(cell):
        return "".join(node.text or "" for node in cell.findall("./{*}t") + cell.findall("./{*}r/{*}t"))

    def row(self, row, idx):
        values = {}
        for c in row.findall("./{*}c"):
            match = re.fullmatch(r"([A-Z]{1,3})([0-9]+)", c.get("r", ""))
            require(match and int(match[2]) == idx, "Unexpected Excel address")
            col = 0
            for ch in match[1]:
                col = col * 26 + ord(ch) - 64
            require(col <= 500 and col not in values, "Duplicate or very wide cell")
            value = c.findtext("./{*}v")
            kind = c.get("t", "n")
            if kind == "s":
                require(value and value.isdigit(), "Missing shared string")
                value = self.strings[int(value)]
            if kind == "inlineStr":
                value = self.rich(c.find("./{*}is"))
            if value is not None:
                values[col] = value
        return [values.get(i, "") for i in range(1, max(values) + 1)] if values else []

    def rows(self, name=None):
        result = {}
        sheet = self.xml(self.sheets[name or next(iter(self.sheets))])
        seen = set()
        for row in sheet.findall("./{*}sheetData/{*}row"):
            idx = int(row.get("r"))
            require(0 < idx < 100000 and idx not in seen, "Invalid Excel row")
            seen.add(idx)
            cells = self.row(row, idx)
            if cells:
                result[idx] = cells
        return result

    def stream(self, name):
        """Read the one large e-Stat sheet in bounded chunks and release cells after each row."""
        require(self.large_table and list(self.sheets) == [name], "Unexpected large survey layout")
        path = self.sheets[name]
        require(self.zip.getinfo(path).file_size <= 192 * 1024**2, "Oversized national sheet")
        parser = ET.XMLPullParser(events=("end",))
        tail = b""
        last = 0
        with self.zip.open(path) as source:
            while block := source.read(64 * 1024):
                data = tail + block
                require(
                    b"<!DOCTYPE" not in data and b"<!ENTITY" not in data and b"\0" not in data,
                    "External entities disabled",
                )
                tail = data[-10:]
                parser.feed(block)
                for _, node in parser.read_events():
                    if node.tag.rsplit("}", 1)[-1] != "row":
                        continue
                    idx = int(node.get("r"))
                    require(last < idx <= 230000, "Large workbook has unfamiliar dimensions")
                    last = idx
                    yield idx, self.row(node, idx)
                    node.clear()
        parser.close()
