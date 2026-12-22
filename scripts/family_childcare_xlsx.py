"""Read the fixed-value CFA workbooks. Do not execute formulas or follow external links."""

from decimal import Decimal, InvalidOperation
from io import BytesIO
import re
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as CompressionError

from kinki_station_prices import xlsx_value
from osaka_city_retail import MAIN_NS, OFFICE_NS, PACKAGE_NS, read_xml, rich_text


def _worksheet_paths(archive):
    entries = archive.infolist()
    if (len(entries) > 1024 or len({item.filename for item in entries}) != len(entries)
            or sum(item.file_size for item in entries) > 24 * 1024**2
            or any(item.compress_type not in (ZIP_STORED, ZIP_DEFLATED) or item.flag_bits & 1
                   for item in entries)):
        raise ValueError("Invalid or oversized childcare workbook")
    book = read_xml(archive, "xl/workbook.xml")
    props = book.find(MAIN_NS + "workbookPr")
    if props is not None and props.get("date1904", "0") not in {"0", "false"}:
        raise ValueError("Unexpected Excel date system in childcare workbook")
    rels = read_xml(archive, "xl/_rels/workbook.xml.rels").findall(PACKAGE_NS + "Relationship")
    by_id = {rel.get("Id"): rel for rel in rels}
    sheets = book.findall(f"{MAIN_NS}sheets/{MAIN_NS}sheet")
    if len(rels) != len(by_id) or not 1 <= len(sheets) <= 256:
        raise ValueError("Invalid childcare worksheet count or relationships")
    paths = {}
    for sheet in sheets:
        name = sheet.get("name")
        rel = by_id.get(sheet.get(OFFICE_NS + "id"))
        if (not name or name in paths or sheet.get("state", "visible") != "visible"
                or rel is None or rel.get("TargetMode") is not None
                or rel.get("Type") != OFFICE_NS[1:-1] + "/worksheet"
                or not re.fullmatch(r"worksheets/sheet[1-9][0-9]*\.xml", rel.get("Target", ""))):
            raise ValueError(f"Invalid childcare worksheet {name!r}")
        paths[name] = "xl/" + rel.get("Target")
    if len(paths) != len(set(paths.values())):
        raise ValueError("Duplicate childcare worksheet target")
    return paths


def _rows(sheet, strings, width, height):
    # The key is the original 1-based row number. Pad sparse rows to fixed width.
    if sheet.tag != MAIN_NS + "worksheet":
        raise ValueError("Invalid childcare worksheet")
    rows = {}
    for row in sheet.findall(f"{MAIN_NS}sheetData/{MAIN_NS}row"):
        index = int(row.get("r", "0"))
        if not 1 <= index <= height or index in rows:
            raise ValueError(f"Unexpected childcare worksheet row {index}")
        values = [None] * width
        seen = set()
        for cell in row.findall(MAIN_NS + "c"):
            ref = cell.get("r", "")
            match = re.fullmatch(r"([A-Z]{1,2})([1-9][0-9]*)", ref)
            if not match or int(match[2]) != index or ref in seen:
                raise ValueError(f"Invalid or repeated childcare cell {ref}")
            seen.add(ref)
            col = 0
            for char in match[1]:
                col = col * 26 + ord(char) - 64
            value = xlsx_value(cell, strings)
            if isinstance(value, Decimal):
                if not value.is_finite() or abs(value) > 10**9:
                    raise ValueError(f"Out-of-range childcare count in {ref}")
                if value == value.to_integral_value():
                    value = int(value)
            if col <= width:
                values[col - 1] = value
            elif value is not None:
                raise ValueError(f"Unexpected childcare column at {ref}")
        rows[index] = values
    return rows


def read_sheets(body, *, width, height):
    if not 0 < len(body) <= 8 * 1024**2 or not body.startswith(b"PK\x03\x04"):
        raise ValueError("Unexpected childcare XLSX size or format")
    try:
        with ZipFile(BytesIO(body)) as archive:
            paths = _worksheet_paths(archive)
            shared = read_xml(archive, "xl/sharedStrings.xml")
            strings = [rich_text(s) for s in shared.findall(MAIN_NS + "si")]
            return {name: _rows(read_xml(archive, path), strings, width, height)
                    for name, path in paths.items()}
    except (BadZipFile, CompressionError, InvalidOperation, KeyError, ParseError) as exc:
        raise ValueError("Unreadable childcare workbook") from exc
