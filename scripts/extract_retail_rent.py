"""Extract monthly private-rent prices (item 3001) from archived e-Stat responses.

The viewer uses "***" for some area-months outside publication coverage.
Exclude those cells only where the official area label supplies a coverage
restriction. Other "***" cells retain their original marker as unavailable.
"""

import argparse
import csv
from dataclasses import dataclass
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from unicodedata import normalize

from source_update_errors import ManualReview, fail, validate_source


DATA = Path(__file__).resolve().parents[1] / "data"
RAW = DATA / "raw/rent/retail-prices"
OUTPUT = DATA / "derived/rent/retail-prices/monthly.csv"
ITEM = "3001"
UNIT = "円/月・3.3㎡"
FIELDS = (
    "month", "area", "area_code", "item_code", "unit", "value", "source_url",
    "status", "source_marker", "source_file",
)
MONTH_LABEL = r"(\d{4})年(0?[1-9]|1[0-2])月"
PRICE = re.compile(r"(?:[1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)")
NO_COVERAGE = ("", "...", "…")
UNAVAILABLE = ("***", "-")

@dataclass(frozen=True)
class RetailTable:
    areas: dict[str, str]
    rows: dict[str, tuple[str, ...]]


class TableParser(HTMLParser):
    """Collect dated price cells and coded area headers from the DB view."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_table = False
        self.table_count = 0
        self.section = None
        self.row = None
        self.cell_text = None
        self.cell_code = None
        self.headers = []
        self.body = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "table" and "stat-dbview-display-table-view" in attributes.get("class", "").split():
            self.in_table = True
            self.table_count += 1
        elif self.in_table:
            if tag in ("thead", "tbody"):
                self.section = tag
            elif self.section and tag == "tr":
                self.row = []
            elif self.row is not None and tag in ("th", "td"):
                self.cell_text = []
                self.cell_code = attributes.get("data-unique")

    def handle_data(self, data):
        if self.cell_text is not None:
            self.cell_text.append(data)

    def handle_endtag(self, tag):
        if not self.in_table:
            return
        if tag in ("th", "td") and self.cell_text is not None:
            text = " ".join("".join(self.cell_text).split())
            self.row.append((tag, self.cell_code, text))
            self.cell_text = None
        elif tag == "tr" and self.row is not None:
            target = self.headers if self.section == "thead" else self.body
            target.append(self.row)
            self.row = None
        elif tag == self.section:
            self.section = None
        elif tag == "table":
            self.in_table = False


def iso_month(code):
    match = re.fullmatch(r"(\d{4})00(0[1-9]|1[0-2])\2", code)
    if match is None:
        raise ValueError(f"Not an e-Stat monthly time code: {code!r}")
    return f"{match[1]}-{match[2]}"


def label_month(match):
    return f"{match[1]}-{int(match[2]):02d}"


def read_table(payload, stat_data_id):
    """Read the viewer table and check its identity and requested dimensions."""
    request = payload["requestData"]
    expected = {
        "rowDispTableNm1": f"S4ARF_{stat_data_id}_TIME",
        "colDispTableNm1": f"S4ARF_{stat_data_id}_AREA",
        "colDispTableNm2": f"S4ARF_{stat_data_id}_BUN01",
        "etcDispTableNm2": f"S4ARF_{stat_data_id}_BUN02",
        "colItemList2": "0020",  # price in yen
        "etcItem1": "10",  # published data
        "etcItem2": "0" + ITEM,
        "replaceSpChars": "0",
    }
    if any(str(request.get(key)) != value for key, value in expected.items()):
        raise ValueError(f"Unexpected e-Stat table selection for {stat_data_id}")
    if any(str(payload["moveData"][direction]) != "0" for direction in (
        "rightMoveFlg", "underMoveFlg", "leftMoveFlg", "upMoveFlg",
    )):
        raise ValueError("The e-Stat response has additional pages")

    table = TableParser()
    table.feed(payload["table"])
    table.close()
    if table.table_count != 1 or len(table.headers) != 2 or not table.body:
        raise ValueError("Missing or unexpected e-Stat price table")

    areas = {}
    for tag, code, label in table.headers[1]:
        if tag != "th" or not code or not re.fullmatch(r"\d{5}", code) or not label or code in areas:
            raise ValueError(f"Invalid e-Stat area column: {code!r} {label!r}")
        areas[code] = label
    if not areas or set(areas) != set(request["colItemList1"].split(",")):
        raise ValueError("The e-Stat table differs from the requested area selection")
    if table.headers[0] != [
        ("th", None, ""),
        *(("th", f"{code}@0020", "価格 【円】") for code in areas),
    ]:
        raise ValueError("The e-Stat area columns do not match the yen price columns")

    rows = {}
    for row in table.body:
        if not row:
            raise ValueError("Empty e-Stat price row")
        (tag, time_code, label), *cells = row
        if tag != "th" or not time_code or len(cells) != len(areas):
            raise ValueError(f"Invalid e-Stat price row: {time_code!r} {label!r}")
        month = iso_month(time_code)
        label_match = re.fullmatch(MONTH_LABEL, normalize("NFKC", label))
        if month in rows or not label_match or label_month(label_match) != month:
            raise ValueError(f"Invalid or duplicate e-Stat monthly header: {time_code!r} {label!r}")
        if any(cell_tag != "td" or cell_code is not None for cell_tag, cell_code, _ in cells):
            raise ValueError(f"Unexpected e-Stat price cells for {month}")
        values = tuple(value for _, _, value in cells)
        for code, value in zip(areas, values, strict=True):
            if value not in NO_COVERAGE and value not in UNAVAILABLE and not PRICE.fullmatch(value):
                raise ValueError(f"Unexpected e-Stat price {value!r}: {month} / {code}")
        rows[month] = values
    if set(rows) != {iso_month(code) for code in request["rowItemList1"].split(",")}:
        raise ValueError("The e-Stat table differs from the requested month selection")
    return RetailTable(areas, rows)


def coverage_ranges(area):
    ranges = []
    for note in re.findall(r"【([^】]+)】", normalize("NFKC", area)):
        if not re.search(r"[~〜～]|調査終了|掲載終了", note):
            continue
        # NFKC maps the fullwidth tilde to ASCII; a wave dash is also used.
        periods = re.split(r"[~〜～]", note, maxsplit=1)
        if len(periods) == 1:
            periods.insert(0, "")
        start, end = (re.search(MONTH_LABEL, period) for period in periods)
        if start or end:
            ranges.append((label_month(start) if start else "", label_month(end) if end else "9999-12"))
    return ranges or [("", "9999-12")]


def read_observations(raw):
    current = json.loads((raw / "current.json").read_bytes())
    seen = set()
    for source in current["sources"]:
        path = (raw / source["path"]).resolve()
        if not path.is_relative_to(raw.resolve()):
            raise ValueError(f"Source path must stay within the raw directory: {source['path']}")
        archive = path.read_bytes()
        if sha256(archive).hexdigest() != source["sha256"]:
            raise ValueError(f"Source checksum mismatch: {path}")
        if str(source["item_code"]) != ITEM:
            raise ValueError(f"Unexpected item code in {path}")
        table = read_table(json.loads(archive), source["stat_data_id"])
        if min(table.rows) != source["first_month"] or max(table.rows) != source["last_month"]:
            raise ValueError(f"The e-Stat month range differs from the manifest: {path}")
        coverage = {code: coverage_ranges(label) for code, label in table.areas.items()}

        for month, cells in table.rows.items():
            for (code, label), marker in zip(table.areas.items(), cells, strict=True):
                key = month, code
                if key in seen:
                    raise ValueError(f"Duplicate e-Stat observation: {month} / {code}")
                seen.add(key)
                # e-Stat's trends-view legend distinguishes no coverage,
                # no figure obtained ("***"), and no surveyed specification ("-").
                if marker in NO_COVERAGE:
                    continue
                if marker == "***" and not any(start <= month <= end for start, end in coverage[code]):
                    continue
                if marker in UNAVAILABLE:
                    value = None
                    status, source_marker = "unavailable", marker
                else:
                    value = int(marker.replace(",", ""))
                    status, source_marker = "published", ""
                yield (
                    month, label, code, ITEM, UNIT, value, source["url"], status, source_marker, source["path"],
                )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=RAW)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()

    try:
        with validate_source():
            rows = sorted(read_observations(args.raw_dir), key=lambda row: (row[0], row[2]))
            if not rows:
                raise ManualReview("No published item 3001 rent observations were found")
    except ManualReview as error:
        fail(parser, error)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=args.output.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            writer = csv.writer(file, lineterminator="\n")
            writer.writerow(FIELDS)
            writer.writerows(rows)
            file.flush()
            temporary.replace(args.output)
        finally:
            temporary.unlink(missing_ok=True)
    print(f"Wrote {len(rows):,} monthly rent rows to {args.output}")


if __name__ == "__main__":
    main()
