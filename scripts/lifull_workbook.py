"""Extract relative signals from the public LIFULL HOME'S market report, not listings."""

from datetime import date, timedelta
from decimal import Decimal, DecimalException, ROUND_HALF_UP
from hashlib import sha256
from io import BytesIO
import json
import re
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as CompressionError

from kinki_station_prices import xlsx_value
from osaka_city_retail import MAIN_NS, OFFICE_NS, PACKAGE_NS, read_xml, rich_text


MAX_WORKBOOK_BYTES = 24 * 1024**2
SEGMENTS = {"family": "ファミリー", "single": "シングル"}
# Only exact administrative areas. "大阪市以外", sub-city groups and the
# whole Kinki / capital markets cannot stand in for a city or a prefecture.
PREFECTURES = {"11": "埼玉県", "12": "千葉県", "13": "東京都", "14": "神奈川県",
               "23": "愛知県", "26": "京都府", "27": "大阪府", "28": "兵庫県"}
CITIES = {"01100": "札幌市", "04100": "仙台市", "14100": "横浜市", "14130": "川崎市",
          "23100": "名古屋市", "26100": "京都市", "27100": "大阪市", "28100": "神戸市",
          "34100": "広島市", "40130": "福岡市"}
AREAS = {**PREFECTURES, **CITIES}
PARENTS = {**PREFECTURES, "01": "北海道", "04": "宮城県", "34": "広島県", "40": "福岡県"}
AREA_LABELS = {(PARENTS[code[:2]], "全域" if code in PREFECTURES else name): code for code, name in AREAS.items()}
COLUMNS = ("都道府県", "エリア1", "エリア2", "エリア3")
METRICS = ("価格", "専有面積", "築年数")
METRIC_LIMITS = {"賃料": 10000000, "価格": 1000000, "専有面積": 1000, "築年数": 200}


class PendingMonth(ValueError):
    """The shared download and the resale announcement may roll over separately."""


def months(through, count=6):
    last = date.fromisoformat(through + "-01")
    result = []
    for _ in range(count):
        result.insert(0, last.isoformat()[:7])
        last = (last - timedelta(days=1)).replace(day=1)
    return result


def _index(archive):
    entries = archive.infolist()
    if (len(entries) > 512 or len({entry.filename for entry in entries}) != len(entries)
            or sum(entry.file_size for entry in entries) > 150 * 1024**2
            or any(entry.compress_type not in (ZIP_DEFLATED, ZIP_STORED) or entry.flag_bits & 1
                   or entry.filename.startswith(("xl/externalLinks/", "xl/embeddings/"))
                   or entry.filename.lower().endswith(".bin")
                   or entry.file_size > 6 * 1024**2 for entry in entries)):
        raise ValueError("Invalid or oversized LIFULL workbook archive")
    book = read_xml(archive, "xl/workbook.xml")
    props = book.find(MAIN_NS + "workbookPr")
    if props is not None and props.get("date1904", "0") not in ("0", "false"):
        raise ValueError("Unrecognized Excel date system")
    links = read_xml(archive, "xl/_rels/workbook.xml.rels").findall(PACKAGE_NS + "Relationship")
    rels = {item.get("Id"): item for item in links}
    if len(rels) != len(links):
        raise ValueError("Duplicate worksheet relationship")
    paths = {}
    for sheet in book.findall(f"{MAIN_NS}sheets/{MAIN_NS}sheet"):
        name = sheet.get("name")
        rel = rels.get(sheet.get(OFFICE_NS + "id"))
        if (not name or name in paths or rel is None or rel.get("TargetMode") is not None
                or sheet.get("state", "visible") != "visible"
                or rel.get("Type") != OFFICE_NS[1:-1] + "/worksheet"
                or not re.fullmatch(r"worksheets/sheet[1-9][0-9]*\.xml", rel.get("Target", ""))):
            raise ValueError("Unexpected LIFULL worksheet reference")
        paths[name] = "xl/" + rel.get("Target")
    if len(set(paths.values())) != len(paths):
        raise ValueError("Duplicate LIFULL worksheet target")
    # The sheets only say "price". The contents sheet is where the publisher
    # explicitly identifies the aggregates as means, not medians or totals.
    contents = read_xml(archive, paths["目次"])
    links = contents.findall(f"{MAIN_NS}hyperlinks/{MAIN_NS}hyperlink")
    for side in ("掲載", "反響"):
        for metric in METRICS:
            for label in SEGMENTS.values():
                location = f"'{side}{metric}_マンション{label}'!A1"
                names = [link.get("display") for link in links if link.get("location") == location]
                if names != [f"{side}物件平均{metric}"]:
                    raise ValueError("Unconfirmed LIFULL aggregation method")
    strings = [rich_text(node) for node in read_xml(archive, "xl/sharedStrings.xml").findall(MAIN_NS + "si")]
    return paths, strings


def _date(serial):
    # The official file contains Excel serials with a fractional time of day.
    if not isinstance(serial, Decimal) or not 43000 < serial < 70000:
        raise ValueError("Invalid LIFULL month cell")
    value = date(1899, 12, 30) + timedelta(days=int(serial))
    if value.day != 1:
        raise ValueError("Expected a first-of-month column")
    return value.isoformat()[:7]


def _cells(row, strings):
    n = row.get("r", "")
    if not re.fullmatch("[1-9][0-9]{0,3}", n) or row.get("hidden", "0") not in ("0", "false"):
        raise ValueError("Invalid or hidden LIFULL row")
    values = {}
    for cell in row.findall(MAIN_NS + "c"):
        match = re.fullmatch(r"([A-Z]{1,2})" + n, cell.get("r", ""))
        if not match:
            raise ValueError("Invalid LIFULL column")
        letters = match.group(1)
        index = (ord(letters[-1]) - 64) + (26 * (ord(letters[0]) - 64) if len(letters) == 2 else 0)
        if index in values or index > 260:
            raise ValueError("Duplicate or unexpected LIFULL column")
        values[index] = xlsx_value(cell, strings)
    return values


def _table(sheet, strings, metric, through, *, window=6):
    rows = sheet.findall(f"{MAIN_NS}sheetData/{MAIN_NS}row")
    if (sheet.tag != MAIN_NS + "worksheet" or not rows or len(rows) > 2000 or rows[0].get("r") != "1"
            or any(c.get("hidden", "0") not in ("0", "false") for c in sheet.findall(f"{MAIN_NS}cols/{MAIN_NS}col"))):
        raise ValueError("Unexpected LIFULL sheet layout")
    header = _cells(rows[0], strings)
    if tuple(header.get(i) for i in range(1, 5)) != COLUMNS:
        raise ValueError("The area columns have changed")
    last = max(k for k, cell in header.items() if cell is not None)
    period = _date(header[last])
    if window not in (6, 24) or last < 4 + window or [_date(header.get(k)) for k in range(5, last + 1)] != months(period, last - 4):
        raise ValueError("Expected consecutive months through the announced period")
    if period != through:
        if months(max(through, period), 2)[0] == min(through, period):
            raise PendingMonth("LIFULL workbook and announcement are one month apart")
        raise ValueError("LIFULL workbook month does not match the resale announcement")
    prefecture, previous, result = None, 1, {}
    for row in rows[1:]:
        # Some sheets have hundreds of entirely blank styled rows.
        if not any(len(cell) for cell in row):
            continue
        cells = _cells(row, strings)
        number = int(row.get("r"))
        if number <= previous or any(col > last and val is not None for col, val in cells.items()):
            raise ValueError("Ambiguous LIFULL data row")
        previous = number
        province, whole, city, district = (cells.get(k) for k in range(1, 5))
        if province is not None:
            prefecture = province
        if (not any((province, whole, city, district)) or city and whole
                or any(label is not None and (not isinstance(label, str) or not label)
                       for label in (province, whole, city, district))):
            raise ValueError("Missing or ambiguous LIFULL area")
        if district is not None:
            continue
        code = AREA_LABELS.get((prefecture, whole or city))
        if not code:
            continue
        if code in result or (code in PREFECTURES) != bool(whole):
            raise ValueError("Duplicated or misplaced LIFULL area")
        values = [cells.get(k) for k in range(last - window + 1, last + 1)]
        for v in values:
            if v is not None and (not isinstance(v, Decimal) or not 0 <= v <= METRIC_LIMITS[metric]
                                  or (metric != "築年数" and v < 1) or v.as_tuple().exponent < -40):
                raise ValueError("Invalid LIFULL measurement")
        result[code] = values
    if result.keys() != AREAS.keys():
        raise ValueError("A supported LIFULL city or prefecture is missing")
    return result


def _round(value):
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) or 0.0


def _change(before, after):
    return None if before is None or after is None else _round((after / before - 1) * 100)


def _quarters(series):
    # The factor of 1/3 cancels. Never substitute zero or skip a missing month.
    if None in series:
        return None
    return _change(sum(series[:3]), sum(series[3:]))


def _summary(series, code, six):
    listed, responses = (series[side, "価格"][code] for side in ("掲載", "反響"))
    if any(all(v is None for v in row) for row in (listed, responses)):
        raise ValueError("An entire LIFULL price series is empty")

    def difference(metric):
        a, b = (series[side, metric][code][-1] for side in ("掲載", "反響"))
        return None if a is None or b is None else _round(b - a)

    return {"rows": [{"month": m, "gapPct": _change(a, b)} for m, a, b in zip(six, listed, responses, strict=True)],
            "listingChangePct": _quarters(listed), "responseChangePct": _quarters(responses),
            "sizeGapM2": difference("専有面積"), "ageGapYears": difference("築年数")}


def _fingerprint(series, segment, values):
    # Hash all 216 unrounded input cells per month together. Never store the
    # absolute prices or an easily enumerable hash per individual measurement.
    for (side, metric), by_area in series.items():
        for code in sorted(by_area):
            for bucket, number in zip(values.values(), by_area[code], strict=True):
                if number is None:
                    normalized = None
                else:
                    # Decimal.normalize() rounds to the context's precision.
                    raw = format(number, "f") if number else "0"
                    normalized = raw.rstrip("0").rstrip(".") if "." in raw else raw
                bucket.append([segment, side, metric, code, normalized])


def extract(body, through):
    if not 0 < len(body) <= MAX_WORKBOOK_BYTES or not body.startswith(b"PK\x03\x04"):
        raise ValueError("Not a LIFULL Excel workbook")
    six = months(through)
    output = {code: {} for code in AREAS}
    values = {month: [] for month in six}
    try:
        with ZipFile(BytesIO(body)) as archive:
            paths, strings = _index(archive)
            for segment, name in SEGMENTS.items():
                series = {}
                for side in ("掲載", "反響"):
                    for metric in METRICS:
                        member = paths[f"{side}{metric}_マンション{name}"]
                        series[side, metric] = _table(read_xml(archive, member), strings, metric, through)
                for code in AREAS:
                    output[code][segment] = _summary(series, code, six)
                _fingerprint(series, segment, values)
    except PendingMonth:
        raise
    except (BadZipFile, KeyError, IndexError, TypeError, ParseError, CompressionError, DecimalException,
            ValueError, OverflowError) as exc:
        raise ValueError(f"Cannot read LIFULL market report: {exc}") from exc
    if any(values[month] == values[through] for month in six[:-1]):
        raise ValueError("The latest LIFULL column exactly duplicates a previous month across all 216 inputs")
    fingerprints = {month: sha256(json.dumps([month, sorted(rows)], separators=(",", ":")).encode()).hexdigest()
                    for month, rows in values.items()}
    return {"areas": output, "monthSha256": fingerprints}
