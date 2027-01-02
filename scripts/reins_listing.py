"""Locate the official REINS contract and activity monthlies."""

from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from http.client import IncompleteRead
import re
from time import monotonic, time
from unicodedata import normalize
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from source_update_errors import RetrySource, content_length_header


ORIGIN = "https://www.retpc.jp"
SOURCE = f"{ORIGIN}/chosa/reins/"
HOME = f"{ORIGIN}/"
JST = timezone(timedelta(hours=9))
ARCHIVE = f"{SOURCE}reins_bn/reins_bn"
UPLOADS = f"{ORIGIN}/wp-content/uploads/reins"
YEAR_SUFFIX = r"(?:1[89]|[2-9][0-9])"
YEAR = f"20{YEAR_SUFFIX}"
NUMBER = r"(?:0[1-9]|1[0-2])"
MONTH = re.compile(fr"{YEAR}-{NUMBER}")
YEAR_URL = re.compile(fr"{re.escape(ARCHIVE)}{YEAR}/")
PDF_URL = re.compile(fr"{re.escape(UPLOADS)}/(bukken|katsuyo)/\1{YEAR_SUFFIX}{NUMBER}\.pdf")
TITLE = {
    "reins-monthly": ("bukken", r"指定流通機構の(?:成約)?物件動向について"),
    "reins-activity": ("katsuyo", r"指定流通機構の活用状況について"),
}
MONTH_LABEL = r"(?:平成(?:元|[0-9]{1,2})|令和(?:元|[0-9]{1,2})|[0-9]{4})年[0-9]{1,2}月"
HTML_LIMIT = 1024 * 1024
PDF_LIMIT = 8 * 1024 * 1024
SOCKET_TIMEOUT = 20
READ_TIMEOUT = 40


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _ClosureNotice(HTMLParser):
    """Read only the publisher's dated website notice, not office or phone hours."""

    def __init__(self, body):
        super().__init__()
        self.blocks = []
        self.tag = None
        self.feed(body.decode("utf-8-sig"))
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag in ("h1", "h2", "p"):
            self.tag, self.parts = tag, []

    def handle_data(self, data):
        if self.tag:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == self.tag:
            self.blocks.append((tag, "".join(normalize("NFKC", "".join(self.parts)).split())))
            self.tag = None

    def reopening(self, now):
        title = ("h1", "Webサイト休止のお知らせ")
        label = ("h2", "■Webサイト休止期間")
        if self.blocks.count(title) != 1 or self.blocks.count(label) != 1:
            return None
        i = self.blocks.index(label)
        stamp = r"([0-9]{1,2})/([0-9]{1,2})[(]([月火水木金土日])[)]([0-9]{1,2}):([0-9]{2})"
        window = re.compile(f"{stamp}~{stamp}")
        signature = re.compile(r"令和([0-9]{1,2})年([0-9]{1,2})月([0-9]{1,2})日[(]公財[)]不動産流通推進センター")
        paragraphs = [(n, text) for n, (tag, text) in enumerate(self.blocks) if tag == "p"]
        periods = [(n, m) for n, text in paragraphs if (m := window.fullmatch(text))]
        signed = [(n, m) for n, text in paragraphs if (m := signature.fullmatch(text))]
        if (i <= self.blocks.index(title) or len(periods) != 1 or periods[0][0] != i + 1
                or len(signed) != 1 or signed[0][0] <= i + 1):
            return None
        period = periods[0][1]
        era, month, day = map(int, signed[0][1].groups())
        issued = date(2018 + era, month, day)
        # The year is omitted from the range. Only trust a start matching the signed date.
        m, d, weekday, h, minute, em, ed, end_weekday, eh, eminute = period.groups()
        start = datetime(issued.year, int(m), int(d), int(h), int(minute), tzinfo=JST)
        end = datetime(issued.year + (int(em) < int(m)), int(em), int(ed), int(eh), int(eminute), tzinfo=JST)
        days = "月火水木金土日"
        if (start.date() == issued and start <= now < end and end - start <= timedelta(days=31)
                and days[start.weekday()] == weekday and days[end.weekday()] == end_weekday):
            return end
        return None


def fetch(url):
    """Read a bounded response from an allowlisted official URL."""
    pdf = PDF_URL.fullmatch(url) is not None
    if not pdf and url != SOURCE and not YEAR_URL.fullmatch(url):
        raise ValueError(f"Unexpected REINS URL: {url}")
    try:
        return _read(url, pdf)
    except HTTPError as error:
        # Never fetch a Location supplied by the server. Only the exact listing
        # redirect to the official home page can trigger a separate notice read.
        if (url != SOURCE or error.code != 302 or error.url != SOURCE or not error.headers
                or error.headers.get_all("Location") != [HOME]):
            raise
        error.close()
        body = _read(HOME, False)
        try:
            end = _ClosureNotice(body).reopening(datetime.fromtimestamp(time(), JST))
        except ValueError:
            end = None
        if end is None:
            raise
        raise RetrySource.until(f"RETPC website closed until {end.isoformat()}", int(end.timestamp())) from error


def _read(url, pdf):
    limit = PDF_LIMIT if pdf else HTML_LIMIT
    request = Request(url, headers={
        "Accept-Encoding": "identity",
        "User-Agent": "urban-ledger-source-audit/1.0",
    })
    deadline = monotonic() + READ_TIMEOUT
    with build_opener(NoRedirect()).open(request, timeout=SOCKET_TIMEOUT) as response:
        if (response.geturl() != url or response.status != 200
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
            raise ValueError(f"Unexpected REINS response: {url}")
        if url == HOME and response.headers.get("Content-Type", "").split(";")[0].strip().lower() != "text/html":
            raise ValueError("Expected an HTML notice on the RETPC home page")
        length = content_length_header(response.headers)
        if length is not None and (not length.isdecimal() or not 0 < int(length) <= limit):
            raise ValueError(f"Invalid REINS response size: {url}")
        body = bytearray()
        while len(body) <= limit:
            if monotonic() >= deadline:
                raise TimeoutError(f"Timed out reading the REINS response: {url}")
            block = response.read1(min(65536, limit + 1 - len(body)))
            if not block:
                break
            body.extend(block)
    if length is not None and len(body) < int(length):
        raise IncompleteRead(bytes(body), int(length) - len(body))
    if (not 0 < len(body) <= limit or (length is not None and len(body) != int(length))
            or (pdf and not body.startswith(b"%PDF"))):
        raise ValueError(f"Invalid REINS response body: {url}")
    return bytes(body)


class Links(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.entries = []
        self.anchor = None
        self.feed(body.decode("utf-8-sig"))
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            hrefs = [value for name, value in attrs if name == "href"]
            self.anchor = (hrefs[0] if len(hrefs) == 1 else None, [])

    def handle_data(self, data):
        if self.anchor is not None:
            self.anchor[1].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor is not None:
            href, parts = self.anchor
            label = "".join(normalize("NFKC", "".join(parts)).split())
            self.entries.append((href, label))
            self.anchor = None


def label_month(label):
    year, number = label[:-1].split("年")
    era = year[:2]
    if era in {"平成", "令和"}:
        era_year = 1 if year[2:] == "元" else int(year[2:])
        year = era_year + (1988 if era == "平成" else 2018)
        month = f"{year:04d}-{int(number):02d}"
        if era_year < 1 or (era == "平成") != (month < "2019-05"):
            raise ValueError(f"Invalid REINS era month: {label}")
    else:
        month = f"{year}-{int(number):02d}"
    if not MONTH.fullmatch(month):
        raise ValueError(f"Invalid REINS month label: {label}")
    return month


def report_url(dataset, month):
    kind, _ = TITLE[dataset]
    if not MONTH.fullmatch(month):
        raise ValueError(f"Invalid REINS month: {month}")
    return f"{UPLOADS}/{kind}/{kind}{month[2:4]}{month[5:]}.pdf"


def points_to(href, url):
    return href in (url, url.removeprefix(ORIGIN))


def latest_month(dataset, *, fetch=fetch):
    _, title = TITLE[dataset]
    monthly_title = re.compile(fr"{title}\(({MONTH_LABEL})\)")
    months = []
    for href, label in Links(fetch(SOURCE)).entries:
        match = monthly_title.fullmatch(label)
        if match:
            month = label_month(match[1])
            if not points_to(href, report_url(dataset, month)):
                raise ValueError(f"{dataset} {month}: latest report points to an unexpected URL")
            months.append(month)
    if len(months) != 1:
        raise ValueError(f"{dataset}: expected one latest monthly report, found {len(months)}")
    return months[0]


def report_links(dataset, months, latest, *, fetch=fetch):
    report_url(dataset, latest)
    reports = {month: report_url(dataset, month) for month in months}
    if any(month > latest for month in reports):
        raise ValueError(f"{dataset}: requested issue is newer than {latest}")
    archives = {}
    for month, url in reports.items():
        if month == latest:
            continue
        year = month[:4]
        if year not in archives:
            archives[year] = Links(fetch(f"{ARCHIVE}{year}/")).entries
        labels = [label for href, label in archives[year] if points_to(href, url)]
        if (len(labels) != 1 or not re.fullmatch(MONTH_LABEL, labels[0])
                or label_month(labels[0]) != month):
            raise ValueError(f"{dataset} {month}: report link could not be verified in the official archive")
    return reports
