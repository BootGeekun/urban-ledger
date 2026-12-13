"""Read Yokohama City's statutory urban planning inspection register."""

from datetime import date, datetime
import re
import unicodedata
from urllib.parse import urljoin

from inspection_fields import has_contact_details, load_inspection


SOURCE_ID = "yokohama-planning-inspections"
ORIGIN = "https://www.city.yokohama.lg.jp"
DIRECTORY = "/business/bunyabetsu/kenchiku/toshikeikaku/tetsuduki/04-zyuran-h/"
SOURCE_URL = ORIGIN + DIRECTORY + "houteijyuurann.html"
SOURCES = {SOURCE_ID: {
    "url": SOURCE_URL,
    "project": "横浜市の都市計画案縦覧",
    "publisher": "横浜市",
    "areaCodes": ["14100"],
}}
TITLE = "都市計画案縦覧"
NO_NOTICES = "現在、縦覧を行っている案件はありません。"
CAPTION = "都市計画案縦覧のお知らせ"
COLUMNS = ["件名", "縦覧期間"]
FIELDS = {"id", "title", "noticeUrl", "inspectionStartsOn", "inspectionEndsOn"}
FILENAME = r"([a-zA-Z0-9][a-zA-Z0-9_-]{0,127})\.html"
NOTICE_URL = re.compile(re.escape(ORIGIN + DIRECTORY) + FILENAME)
NOTICE_HREF = re.compile(
    rf"(?:(?:{re.escape(ORIGIN)})?{re.escape(DIRECTORY)}|\./)?{FILENAME}"
)
DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
DISPLAY_DATE = re.compile(
    r"(令和(?:元|[1-9][0-9]?)|[0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日"
    r"(?:\(([月火水木金土日])(?:曜日)?\))?"
)
MAX_BYTES = 1024 * 1024


def notice_id(url, starts):
    match = NOTICE_URL.fullmatch(url) if isinstance(url, str) else None
    if not match or match[1].lower() in {"index", "houteijyuurann"}:
        raise ValueError("Unexpected Yokohama inspection notice link")
    return f"{match[1]}-{starts}"


def checked_title(title):
    if not isinstance(title, str) or not 1 <= len(title) <= 180 or title != " ".join(title.split()):
        raise ValueError("Unexpected Yokohama inspection title")
    if (
        title in {TITLE, CAPTION, "こちら", "詳しくはこちら", "詳細", "詳細はこちら"}
        or not any(marker in title for marker in ("都市計画", "縦覧"))
        or has_contact_details(title)
    ):
        raise ValueError("Unexpected Yokohama inspection title")
    return title


def date_from_label(value):
    match = DISPLAY_DATE.fullmatch(value)
    if not match:
        raise ValueError("Unexpected Yokohama inspection date")
    year, month, day, weekday = match.groups()
    if year.startswith("令和"):
        year = 2019 if year == "令和元" else 2018 + int(year[2:])
    result = date(int(year), int(month), int(day))
    if weekday is not None and weekday != "月火水木金土日"[result.weekday()]:
        raise ValueError("Yokohama inspection date and weekday differ")
    return result.isoformat()


def inspection_period(label):
    text = "".join(unicodedata.normalize("NFKC", label).split())
    match = re.fullmatch(r"(.+?)から(.+?)まで", text)
    if not match:
        raise ValueError("Unexpected Yokohama inspection period")
    starts, ends = map(date_from_label, match.groups())
    if starts > ends:
        raise ValueError("Reversed Yokohama inspection period")
    return starts, ends


def collect(source, get):
    from lxml import etree, html

    if source != SOURCE_ID:
        raise ValueError("Unexpected Yokohama data source")
    body = get(SOURCE_URL)
    if not 0 < len(body) <= MAX_BYTES or b"</main>" not in body.lower():
        raise ValueError("Invalid Yokohama inspection register size")
    try:
        body.decode("utf-8-sig")
        page = html.fromstring(body, parser=html.HTMLParser(encoding="utf-8"))
    except (UnicodeError, etree.ParserError):
        raise ValueError("Unreadable Yokohama inspection register") from None

    headings = page.xpath("//main//h1")
    identity = page.xpath("//meta[@property='og:url']/@content")
    sections = page.xpath("//main//div[contains(concat(' ',normalize-space(@class),' '),' contents-area ')]")
    if (len(headings) != 1 or headings[0].text_content().strip() != TITLE or identity != [SOURCE_URL]
            or len(sections) != 1 or [h.text_content().strip() for h in sections[0].xpath(".//h2")] != [CAPTION]):
        raise ValueError("Unexpected Yokohama inspection register")
    section = sections[0]
    tables = page.xpath("//main//table")
    # Never infer zero from an absent or empty table. Require the city's explicit message.
    message = "".join(section.text_content().split())
    if not tables and not section.xpath(".//a") and message in (CAPTION + NO_NOTICES, CAPTION + "・" + NO_NOTICES):
        return []
    if (len(tables) != 1 or tables != section.xpath(".//table")
            or tables[0].xpath("normalize-space(caption)") != CAPTION or NO_NOTICES in message):
        raise ValueError("Unexpected Yokohama inspection table")
    table = tables[0]
    rows = table.xpath("./tr|./thead/tr|./tbody/tr")
    outside = "".join("".join(section.xpath(".//text()[not(ancestor::table)]")).split())
    # Avoid a partial register if a notice moves to a footer or outside the table.
    if (outside != CAPTION or rows != table.xpath(".//tr")
            or section.xpath(".//a") != table.xpath(".//tr/td[1]//a")):
        raise ValueError("Unrecognized content in Yokohama inspection register")
    if not rows or [cell.text_content().strip() for cell in rows[0].xpath("./th|./td")] != COLUMNS:
        raise ValueError("Unexpected Yokohama inspection register columns")

    notices = []
    urls = set()
    for row in rows[1:]:
        cells = row.xpath("./th|./td")
        if len(cells) != 2 or any(cell.tag != "td" or cell.get("colspan", "1") != "1"
                                  or cell.get("rowspan", "1") != "1" for cell in cells):
            raise ValueError("Unexpected Yokohama inspection register row")
        links = cells[0].xpath(".//a")
        if len(links) != 1 or not NOTICE_HREF.fullmatch(links[0].get("href", "")):
            raise ValueError("Unexpected Yokohama inspection notice link")
        url = urljoin(SOURCE_URL, links[0].get("href"))
        if url in urls:
            raise ValueError("Duplicate Yokohama inspection notice link")
        urls.add(url)
        starts, ends = inspection_period(cells[1].text_content())
        notices.append({
            "id": notice_id(url, starts),
            "title": checked_title(" ".join(links[0].text_content().split())),
            "noticeUrl": url,
            "inspectionStartsOn": starts,
            "inspectionEndsOn": ends,
        })
    if not notices:
        raise ValueError("Missing Yokohama inspection notices")
    return notices


def checked_iso(value, pattern, parser):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError("Unexpected Yokohama inspection timestamp")
    parser(value)
    return value


def observed_at(value):
    return checked_iso(value, DATE + r"T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", datetime.fromisoformat)


def validate_record(record):
    source = SOURCES[SOURCE_ID]
    fields = {"schemaVersion", "source", "baselineObservedAt", "observedAt",
              "projects", "pdfFingerprints", "originals", *source}
    if (
        not isinstance(record, dict) or record.keys() != fields
        or type(record["schemaVersion"]) is not int or record["schemaVersion"] != 1
        or record["source"] != SOURCE_ID or any(record[key] != value for key, value in source.items())
        or record["pdfFingerprints"] != {} or record["originals"] != []
        or not isinstance(record["projects"], list)
    ):
        raise ValueError("Unexpected Yokohama inspection candidate fields")
    observed = observed_at(record["observedAt"])
    baseline = observed_at(record["baselineObservedAt"])
    if baseline > observed or (not record["projects"] and baseline != observed):
        raise ValueError("Unexpected Yokohama inspection candidate timestamp")

    ids = set()
    listed = set()
    for row in record["projects"]:
        if (not isinstance(row, dict) or row.keys() != FIELDS | {"firstObservedAt", "listed"}
                or type(row["listed"]) is not bool):
            raise ValueError("Unexpected Yokohama inspection candidate row")
        starts = checked_iso(row["inspectionStartsOn"], DATE, date.fromisoformat)
        ends = checked_iso(row["inspectionEndsOn"], DATE, date.fromisoformat)
        first = observed_at(row["firstObservedAt"])
        url = row["noticeUrl"]
        key = notice_id(url, starts)
        if starts > ends or not baseline <= first <= observed or row["id"] != key or key in ids:
            raise ValueError("Inconsistent Yokohama inspection candidate row")
        checked_title(row["title"])
        ids.add(key)
        if not row["listed"] and first == observed:
            raise ValueError("A new Yokohama inspection must be listed")
        if row["listed"]:
            if url in listed:
                raise ValueError("Duplicate Yokohama inspection notice link")
            listed.add(url)


def validate_candidate(content: bytes, name: str):
    """Accept only the public fields from a dated Yokohama register observation."""
    try:
        validate_record(load_inspection(content, name))
    except (RecursionError, UnicodeError, ValueError):
        raise ValueError("Invalid Yokohama inspection candidate") from None
