"""Read the public Kinki REINS annual station tables for local analysis."""

from decimal import Decimal, InvalidOperation
from io import BytesIO
import math
from pathlib import PurePosixPath
import re
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as CompressionError

from kinki_reins import compact
from osaka_city_retail import MAIN_NS, OFFICE_NS, PACKAGE_NS, read_xml, rich_text


TABLES = (
    ("condo", 23, "中古マンション", ("専有面積(㎡)", "築年(年)", "取扱高(億円)")),
    ("land", 26, "土地", ("面積(㎡)", "取扱高(億円)")),
)
ZIP_MAGIC = b"PK\x03\x04"
XLS_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
MAX_WORKBOOK_BYTES = 1024 * 1024
MAX_ROWS = 3000


def checked_entries(archive, max_total):
    entries = archive.infolist()
    if len(entries) > 128 or sum(entry.file_size for entry in entries) > max_total:
        raise ValueError("Kinki REINS archive exceeds its size limits")

    paths = set()
    for entry in entries:
        name = entry.orig_filename
        parts = name.rstrip("/").split("/")
        mode = (entry.external_attr >> 16) & 0o170000
        if (
            any(part in {"", ".", ".."} for part in parts)
            or any(char in name for char in ("\\", ":", "\x00"))
            or mode not in (0, 0o040000, 0o100000)
            or entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
            or entry.flag_bits & 1
        ):
            raise ValueError("Unsafe Kinki REINS archive entry")
        path = PurePosixPath(*parts)
        if path in paths:
            raise ValueError("Duplicate Kinki REINS archive entry")
        paths.add(path)
    return entries


def xlsx_value(cell, strings):
    if cell.find(MAIN_NS + "f") is not None:
        raise ValueError("Unexpected formula in the Kinki REINS station table")
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        inline = cell.find(MAIN_NS + "is")
        if inline is not None:
            return rich_text(inline)
    value = cell.findtext(MAIN_NS + "v")
    if value in (None, ""):
        return None
    if kind == "s" and re.fullmatch(r"[0-9]{1,5}", value) and int(value) < len(strings):
        return strings[int(value)]
    if kind == "n" and re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]+)?", value):
        return Decimal(value)
    raise ValueError("Invalid cell in the Kinki REINS station table")


def xlsx_rows(body, table_number, width):
    with ZipFile(BytesIO(body)) as archive:
        checked_entries(archive, 4 * MAX_WORKBOOK_BYTES)
        book = read_xml(archive, "xl/workbook.xml")
        sheets = book.findall(f"{MAIN_NS}sheets/{MAIN_NS}sheet")
        if (
            book.tag != MAIN_NS + "workbook"
            or len(sheets) != 1
            or compact(sheets[0].get("name", "")) != f"表{table_number}"
        ):
            raise ValueError(f"Unexpected Kinki REINS worksheet for table {table_number}")
        relations = read_xml(archive, "xl/_rels/workbook.xml.rels")
        identifier = sheets[0].get(OFFICE_NS + "id")
        links = [
            link for link in relations.findall(PACKAGE_NS + "Relationship")
            if link.get("Id") == identifier
        ]
        if (
            not identifier or len(links) != 1
            or links[0].get("TargetMode") is not None
            or links[0].get("Type") != OFFICE_NS[1:-1] + "/worksheet"
            or links[0].get("Target") != "worksheets/sheet1.xml"
        ):
            raise ValueError("Unexpected Kinki REINS worksheet location")

        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            shared = read_xml(archive, "xl/sharedStrings.xml")
            if shared.tag != MAIN_NS + "sst":
                raise ValueError("Invalid Kinki REINS string table")
            strings = [rich_text(item) for item in shared.findall(MAIN_NS + "si")]

        sheet = read_xml(archive, "xl/worksheets/sheet1.xml")
        if sheet.tag != MAIN_NS + "worksheet":
            raise ValueError("Invalid Kinki REINS worksheet")
        last_number = 0
        for row in sheet.findall(f"{MAIN_NS}sheetData/{MAIN_NS}row"):
            number = int(row.get("r", "0"))
            if not last_number < number <= MAX_ROWS:
                raise ValueError("Invalid or duplicate row in the Kinki REINS station table")
            last_number = number
            values = [None] * width
            seen = set()
            for cell in row.findall(MAIN_NS + "c"):
                ref = cell.get("r", "")
                ref_match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]*)", ref)
                value = xlsx_value(cell, strings)
                if not ref_match or ref_match[2] != str(number) or ref_match[1] in seen:
                    raise ValueError("Invalid or duplicate Kinki REINS cell reference")
                column = ref_match[1]
                seen.add(column)
                if len(column) == 1 and 0 <= ord(column) - ord("A") < width:
                    values[ord(column) - ord("A")] = value
                elif value not in (None, ""):
                    raise ValueError("Unexpected populated column in the Kinki REINS station table")
            yield number, values


def xls_rows(body, table_number, width):
    try:
        import xlrd
    except ModuleNotFoundError as error:
        if error.name != "xlrd":
            raise
        raise ValueError("The legacy Kinki REINS XLS needs xlrd from requirements-housing-rent.txt") from error

    try:
        with xlrd.open_workbook(file_contents=body, on_demand=True) as book:
            if [compact(name) for name in book.sheet_names()] != [f"表{table_number}"]:
                raise ValueError(f"Unexpected Kinki REINS worksheet for table {table_number}")
            sheet = book.sheet_by_index(0)
            if not 4 < sheet.nrows <= MAX_ROWS or sheet.ncols != width:
                raise ValueError("Unexpected Kinki REINS XLS dimensions")
            for index in range(sheet.nrows):
                cells = sheet.row(index)
                if any(cell.ctype not in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_TEXT, xlrd.XL_CELL_NUMBER)
                       for cell in cells):
                    raise ValueError("Invalid cell in the Kinki REINS XLS station table")
                yield index + 1, [cell.value for cell in cells]
    except (xlrd.XLRDError, xlrd.compdoc.CompDocError) as error:
        raise ValueError("Invalid Kinki REINS XLS station workbook") from error


def number(value, *, allow_zero=False):
    if value in (None, ""):
        return None
    if (
        not isinstance(value, (float, Decimal)) or not math.isfinite(value)
        or value < 0 or (value == 0 and not allow_zero)
    ):
        raise ValueError("Invalid numeric value in the Kinki REINS station table")
    return value


def table_records(body, suffix, fiscal_year, property_type, table_number, property_label, tail):
    width = 6 + len(tail)
    if suffix == ".xls" and body.startswith(XLS_MAGIC):
        rows = dict(xls_rows(body, table_number, width))
    elif suffix == ".xlsx" and body.startswith(ZIP_MAGIC):
        rows = dict(xlsx_rows(body, table_number, width))
    else:
        raise ValueError(f"Unexpected Kinki REINS workbook format for table {table_number}")

    title = f"表{table_number}{property_label}の沿線・駅別成約状況[{fiscal_year}年度]"
    heading = ("", "沿線名", "駅名", "件数(件)", "㎡単価(万円)", "価格(万円)", *tail)

    def labels(row_number):
        return tuple(compact(value) if isinstance(value, str) else "" if value is None else value
                     for value in rows.get(row_number, []))

    if labels(2) != ("", compact(title), *([""] * (width - 2))):
        raise ValueError(f"Unexpected title or fiscal year in Kinki REINS table {table_number}")
    if labels(4) != tuple(compact(value) for value in heading):
        raise ValueError(f"Unexpected columns in Kinki REINS table {table_number}")

    records = []
    line = None
    for row_number, row in rows.items():
        if row_number <= 4 or all(value in (None, "") for value in row):
            continue
        padding, line_cell, station, raw_count, raw_unit, raw_price, raw_area, *_ = row
        # Some editions print a numeric zero within a named line group. Keep the
        # printed value on that record without making it the next row's line.
        numeric_zero = isinstance(line_cell, (float, Decimal)) and line_cell == 0
        if not numeric_zero and line_cell not in (None, ""):
            line = line_cell
        if (
            padding not in (None, "") or not isinstance(line, str) or not line.strip()
            or not isinstance(station, str) or not station.strip()
        ):
            raise ValueError(f"Missing or invalid station identity in Kinki REINS row {row_number}")

        count = number(raw_count)
        if count is None or count != int(count):
            raise ValueError(f"Invalid transaction count in Kinki REINS row {row_number}")
        unit, price, area = (number(value) for value in (raw_unit, raw_price, raw_area))
        age = number(row[7], allow_zero=True) if property_type == "condo" else None
        if count == 1:
            if any(value is not None for value in (unit, price, area, age)):
                raise ValueError(f"Unexpected published attributes for one transaction in row {row_number}")
            status = "suppressed"
        else:
            status = "missing" if None in (unit, price, area) else "available"

        # The publisher can repeat the same line and station on separate rows.
        record = {
            "fiscalYear": fiscal_year, "propertyType": property_type,
            "line": "0" if numeric_zero else line, "station": station, "count": int(count),
            "priceManYen": float(price) if price is not None else None,
            "unitManYenM2": float(unit) if unit is not None else None,
            "areaM2": float(area) if area is not None else None, "status": status,
        }
        if property_type == "condo":
            record["ageYears"] = float(age) if age is not None else None
        records.append(record)
    if not records:
        raise ValueError(f"No station data in Kinki REINS table {table_number}")
    return records


def parse_archive(body: bytes, fiscal_year: int) -> list[dict]:
    """Return both station tables in source row order, preserving duplicate station labels."""
    if type(fiscal_year) is not int or not 1900 <= fiscal_year <= 9999:
        raise ValueError("Invalid Kinki REINS fiscal year")
    if not 0 < len(body) <= MAX_ARCHIVE_BYTES or not body.startswith(ZIP_MAGIC):
        raise ValueError("Invalid Kinki REINS annual archive size or format")

    records = []
    try:
        # Python honors the ZIP UTF-8 flag. Older issues use Japanese Windows filenames.
        with ZipFile(BytesIO(body), metadata_encoding="cp932") as archive:
            entries = checked_entries(archive, 2 * MAX_ARCHIVE_BYTES)
            for property_type, table_number, property_label, tail in TABLES:
                stem = f"I.表{table_number}{property_label}沿線駅"
                matches = [
                    entry for entry in entries if not entry.is_dir()
                    and compact(PurePosixPath(entry.filename).name) in {stem + ".xls", stem + ".xlsx"}
                ]
                if len(matches) != 1 or not 0 < matches[0].file_size <= MAX_WORKBOOK_BYTES:
                    raise ValueError(f"Missing, duplicate or oversized Kinki REINS table {table_number}")
                entry = matches[0]
                records.extend(table_records(
                    archive.read(entry), PurePosixPath(entry.filename).suffix, fiscal_year,
                    property_type, table_number, property_label, tail,
                ))
    except (BadZipFile, CompressionError, InvalidOperation, KeyError, ParseError,
            RuntimeError, UnicodeError) as error:
        raise ValueError("Invalid Kinki REINS annual station archive") from error
    return records
