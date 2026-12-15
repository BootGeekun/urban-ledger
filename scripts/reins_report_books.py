"""Bounded in-memory readers for REINS yearbooks and monthly worksheets."""
from io import BytesIO
import re
from zipfile import BadZipFile, ZipFile

from kinki_reins import compact
from kinki_station_prices import checked_entries
from osaka_city_retail import MAIN_NS, OFFICE_NS, PACKAGE_NS, read_xml, rich_text
from reins_report_values import require


def yearbook(body):
    # The unflagged Japanese ZIP filenames use CP932, where a trailing byte
    # may equal the ASCII backslash. Decode first, then validate paths.
    try:
        with ZipFile(BytesIO(body), metadata_encoding="cp932") as archive:
            for entry in checked_entries(archive, 48 * 1024**2):
                name = compact(entry.filename.rsplit("/", 1)[-1])
                if entry.is_dir() or name.startswith("._") or not name.endswith((".xls", ".xlsx", ".pdf")):
                    continue
                require(entry.file_size < 8 * 1024**2, "Oversized yearbook entry")
                yield name, archive.read(entry)
    except BadZipFile as exc:
        raise ValueError("Invalid REINS yearbook") from exc


def worksheets(body):
    if body.startswith(b"PK"):
        yield from xlsx_sheets(body)
        return
    require(body.startswith(bytes.fromhex("d0cf11e0a1b11ae1")), "Unexpected annual XLS format")
    import xlrd
    book = xlrd.open_workbook(file_contents=body, on_demand=True)
    try:
        require(book.nsheets <= 32, "Excessive annual worksheet count")
        for name in book.sheet_names():
            if compact(name).startswith("旧"):
                continue
            sheet = book.sheet_by_name(name)
            require(sheet.nrows <= 5000 and sheet.ncols <= 128, "Excessive worksheet size")
            yield compact(name), [sheet.row_values(i) for i in range(sheet.nrows)]
    finally:
        book.release_resources()


def cached_rows(archive, path, strings):
    """Only static XML and cached values. Never evaluate worksheet formulas."""
    result = {}
    for row in read_xml(archive, path).findall(f"{MAIN_NS}sheetData/{MAIN_NS}row"):
        index = int(row.get("r"))
        require(0 < index <= 5000 and index not in result, "Invalid worksheet row")
        result[index] = values = {}
        for cell in row.findall(MAIN_NS + "c"):
            ref = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]*)", cell.get("r", ""))
            require(ref and int(ref[2]) == index and ref[1] not in values, "Invalid cell address")
            if len(ref[1]) > 1 and ref[1] not in ("AA", "AB", "AC", "AD", "AE", "AF", "AG", "AH", "AI"):
                continue
            value = cell.findtext(MAIN_NS + "v")
            kind = cell.get("t", "n")
            if value not in (None, ""):
                if kind == "s":
                    require(value.isdecimal() and int(value) < len(strings), "Bad string index")
                    value = strings[int(value)]
                elif kind == "n":
                    require(re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", value),
                            "Unexpected cell number")
                    value = float(value)
                elif kind == "e":
                    value = "#ERROR"
                else:
                    require(kind in ("str", "b"), "Unexpected cell type")
            elif kind == "inlineStr":
                value = rich_text(cell.find(MAIN_NS + "is"))
            values[ref[1]] = value if value is not None else ""
    return [[result.get(i, {}).get(col, "") for col in (*"ABCDEFGHIJKLMNOPQRSTUVWXYZ", "AA", "AB", "AC", "AD", "AE", "AF", "AG", "AH", "AI")]
            for i in range(1, max(result, default=0) + 1)]


def xlsx_sheets(body, monthly=False):
    with ZipFile(BytesIO(body)) as archive:
        if monthly:
            require(len(archive.filelist) <= 512 and len(archive.NameToInfo) == len(archive.filelist)
                    and sum(x.file_size for x in archive.filelist) <= 64 * 1024**2, "Invalid monthly ZIP")
        else:
            checked_entries(archive, 16 * 1024**2)
        book = read_xml(archive, "xl/workbook.xml")
        relations = read_xml(archive, "xl/_rels/workbook.xml.rels")
        links = {link.get("Id"): link.get("Target") for link in relations.findall(PACKAGE_NS + "Relationship")
                 if link.get("TargetMode") is None and link.get("Type") == OFFICE_NS[1:-1] + "/worksheet"}
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            shared = read_xml(archive, "xl/sharedStrings.xml")
            strings = [rich_text(item) for item in shared.findall(MAIN_NS + "si")]
        seen = set()
        for sheet in book.findall(f"{MAIN_NS}sheets/{MAIN_NS}sheet"):
            target = links.get(sheet.get(OFFICE_NS + "id"), "")
            require(re.fullmatch(r"worksheets/sheet[1-9][0-9]{0,2}\.xml", target) and target not in seen,
                    "Untrusted or repeated worksheet target")
            seen.add(target)
            yield compact(sheet.get("name", "")), cached_rows(archive, "xl/" + target, strings)
