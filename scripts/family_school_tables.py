"""Audit school-location totals in the e-Stat school and preschool XLSX tables."""

from io import BytesIO
import re
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from family_school_sources import TABLES, normalized
from publish_population_projections import check_workbook, shared_strings, sheet_rows, workbook_tables


LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
COLUMNS = tuple(LETTERS) + tuple("A" + c for c in LETTERS) + tuple("B" + c for c in "ABCDEFG")
OUTSIDE = {"13999": "東京都外", "27129": "大阪市外"}
AGES = {"kindergarten": range(3, 6), "integratedCenter": range(6)}


def _columns(rows, key, sheet, offset):
    name, title, grades = TABLES[key]
    if normalized(rows[0][0] or "") != name + title + "計" or rows[1][0] != sheet:
        raise ValueError(f"{sheet}: wrong school type, area, or operator scope")
    # Preschool tables include breakdowns by year of admission and a
    # repeated total for new entrants. Only take the age subtotals.
    groups = ([f"{grade}学年" for grade in range(1, grades + 1)] if grades
              else [f"{age}歳" for age in AGES[key]])
    cols = [i for i in range(offset, len(rows[2]), 3)
            if rows[2][i] is not None and (grades or rows[3][i] == "計")]
    if [rows[2][i] for i in cols] != ["計", *groups]:
        raise ValueError(f"{sheet}: unexpected {name} grades or ages")
    for i in cols:
        if (rows[2][i:i+3] != (rows[2][i],) * 3 or rows[3 if grades else 4][i:i+3] != ("計", "男", "女")
                or (not grades and rows[3][i:i+3] != ("計",) * 3)):
            raise ValueError(f"{sheet}: invalid {name} column headings")
    return cols


def _values(row, columns, label):
    counts = []
    for i in columns:
        group = row[i:i+3]
        if (len(group) != 3 or any(type(n) is not int or n < 0 for n in group)
                or group[0] != group[1] + group[2]):
            raise ValueError(f"{label}: missing or inconsistent school counts")
        counts.append(group[0])
    if counts[0] != sum(counts[1:]):
        raise ValueError(f"{label}: grade or age totals do not add up")
    return counts


def _check_sum(total, parts, label):
    if not parts or total != [sum(values) for values in zip(*parts, strict=True)]:
        raise ValueError(f"{label}: school location totals do not add up")


def _parse_sheet(data, key, sheet, prefix):
    offset = 1 if not prefix else 2
    index = 4 if TABLES[key][2] else 5
    rows = []
    for number, row in data:
        if number != len(rows) + 1:
            raise ValueError(f"{sheet}: missing school row")
        rows.append(row)
    if len(rows) <= index or rows[index][:offset] != ("計",) * offset:
        raise ValueError(f"{sheet}: missing official school total")
    cols = _columns(rows, key, sheet, offset)
    total = _values(rows[index], cols, sheet)
    areas = {}
    for row in rows[index+1:]:
        if (not prefix or not re.fullmatch(r"[0-9]{3}", str(row[0]))
                or not isinstance(row[1], str) or len(row[1]) < 2):
            raise ValueError(f"{sheet}: invalid school location")
        code = prefix + str(row[0])
        if code in areas:
            raise ValueError(f"{code}: repeated school location")
        areas[code] = row[1], _values(row, cols, code)
    if prefix:
        _check_sum(total, [values for _, values in areas.values()], sheet)
    return total, areas


def _valid_name(expected, observed):
    # School sheets omit county or designated-city prefixes.
    actual = normalized(observed).replace("ヶ", "ケ")
    full = normalized(expected).replace("ヶ", "ケ")
    return full == actual or (full.endswith(actual) and full[:-len(actual)].endswith(("郡", "市")))


def parse_school_book(body, key, prefectures, school_names):
    """Validate all grade/age, prefecture and national totals before removing non-area rows."""
    records, totals = {}, {}
    try:
        with ZipFile(BytesIO(body)) as book:
            check_workbook(book)
            sheets = workbook_tables(book)
            if (set(sheets) != {"全国", *prefectures} or len(set(sheets.values())) != len(sheets)):
                raise ValueError("Missing or repeated school prefecture worksheet")
            strings = shared_strings(book)
            for sheet, member in sheets.items():
                data = sheet_rows(book, member, strings, COLUMNS)
                totals[sheet], rows = _parse_sheet(data, key, sheet, prefectures.get(sheet))
                records.update(rows)
    except (BadZipFile, KeyError, ElementTree.ParseError) as error:
        raise ValueError(f"Invalid school workbook for {key}") from error
    national = totals.pop("全国")
    _check_sum(national, list(totals.values()), "全国")
    outside = {}
    for code, name in OUTSIDE.items():
        if code not in records or records[code][0] != name:
            raise ValueError(f"Unrecognized non-municipal school row for {code}")
        outside[name] = records.pop(code)[1][0]
    if school_names is not None:
        if set(records) != set(school_names):
            raise ValueError(f"{key}: school locations differ from the area register")
        for code, (name, _) in records.items():
            if not _valid_name(school_names[code], name):
                raise ValueError(f"{code}: school location name {name} does not match the area register")
    return records, {"nationalTotal": national[0], "outsideAreas": outside}


def school_values(key, counts):
    result = {key: counts[0]}
    if key in AGES:
        result[key + "ByAge"] = {str(age): n for age, n in zip(AGES[key], counts[1:], strict=True)}
    else:
        result[key + "ByGrade"] = counts[1:]
        if key == "compulsory":
            result["compulsoryLower"] = sum(counts[1:7])
            result["compulsoryUpper"] = sum(counts[7:])
    return result
