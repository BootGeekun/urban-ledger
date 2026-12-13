#!/usr/bin/env python3
"""Publish monthly municipal land transaction counts from retained MLIT workbooks."""

import argparse
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from struct import error as StructError
from tempfile import NamedTemporaryFile
import unicodedata

from extract_housing_rent_2013 import XLRD_INSTALL, XLRD_VERSION
from publish_retail_rent import json_bytes
from publish_urban_redevelopment import DATA, LICENSE, TERMS


DATASET = "land-transaction-counts"
RAW = DATA / "raw" / DATASET
PUBLISHED = DATA / "published" / DATASET
SOURCE = "https://www.mlit.go.jp/totikensangyo/totikensangyo_tk2_000029.html"
ATTRIBUTION = "出典：国土交通省「土地取引規制基礎調査概況調査結果（集計表） 土地取引件数 市町村一括」"
EDITING = "国土交通省の集計表を基にurban-ledgerが市区町村コード別に加工"
UNIT = "件（登記申請単位）"
WORKBOOK_URL = re.compile(r"https://www\.mlit\.go\.jp/(?:common|totikensangyo/content)/[A-Za-z0-9_-]+\.xls")
WORKBOOK_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
WORKBOOK_LIMIT = 4 * 1024 * 1024
WORKBOOK_ERRORS = (ValueError,)
REFERENCE_MANIFEST = "references/manifest.json"
SCHEMA_VERSION = 1
FIRST_YEAR = 2005
FIRST_MONTH = 4
PREFECTURES = {f"{number:02d}" for number in range(1, 48)}
SPECIAL_WARDS = {f"131{number:02d}" for number in range(1, 24)}
MISSING_MARKERS = {"-", "－", "―", "…", "...", "x", "X", "×"}
# These name/code pairs appear beside a different jurisdiction using the same
# code. Keep the cells under the source code and label without assigning them
# to that different jurisdiction.
OTHER_GEOGRAPHIES = {
    (2005, "08226"): "稲敷市",
    (2006, "12381"): "山武郡横芝",
    (2008, "04215"): "玉造郡",
    (2009, "40222"): "糸島市",
    (2012, "12402"): "大網白里市駒込字",
}

METADATA = {
    "schemaVersion": SCHEMA_VERSION,
    "dataset": DATASET,
    "source": SOURCE,
    "sourceAttribution": ATTRIBUTION,
    "terms": TERMS,
    "license": LICENSE,
}


@dataclass(frozen=True)
class AreaTable:
    area_code: str
    prefecture_code: str
    area_name: str
    source_names: tuple[str, ...]
    rows: tuple[dict, ...]


@dataclass(frozen=True)
class YearTable:
    months: tuple[str, ...]
    areas: dict[str, AreaTable]
    sheet_name: str
    source_row_count: int


@dataclass(frozen=True)
class SourceRow:
    name: str
    counts: tuple[int | None, ...]
    markers: tuple[str | None, ...]


def label(value):
    return "".join(unicodedata.normalize("NFKC", str(value)).split())


def source_edition(year, url, payload, *, folder="workbooks"):
    if type(year) is not int or not FIRST_YEAR <= year <= 9999:
        raise ValueError(f"Unexpected municipal workbook year: {year!r}")
    if not isinstance(url, str) or not WORKBOOK_URL.fullmatch(url):
        raise ValueError(f"Unexpected MLIT municipal workbook URL: {url!r}")
    check_payload(payload, year)
    digest = sha256(payload).hexdigest()
    return {
        "year": year,
        "url": url,
        "file": edition_path(year, digest, folder),
        "sha256": digest,
        "bytes": len(payload),
    }


def check_payload(payload, year):
    if not payload.startswith(WORKBOOK_MAGIC) or len(payload) > WORKBOOK_LIMIT:
        raise ValueError(f"{year}: expected a bounded Excel .xls workbook")


def edition_path(year, digest, folder):
    return f"{folder}/{year}-{digest[:12]}.xls"


def check_edition(edition, *, folder="workbooks"):
    if not isinstance(edition, dict) or set(edition) != {"year", "url", "file", "sha256", "bytes"}:
        raise ValueError(f"Unexpected municipal workbook entry: {edition!r}")
    year, url, path, digest, size = (edition[key] for key in ("year", "url", "file", "sha256", "bytes"))
    if (type(year) is not int or not FIRST_YEAR <= year <= 9999
            or not isinstance(url, str) or not WORKBOOK_URL.fullmatch(url)
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or path != edition_path(year, digest, folder)
            or type(size) is not int or not len(WORKBOOK_MAGIC) <= size <= WORKBOOK_LIMIT):
        raise ValueError(f"Invalid municipal workbook entry: {edition!r}")


def read_manifest(raw=RAW):
    manifest = json.loads((raw / "manifest.json").read_bytes())
    if (not isinstance(manifest, dict) or set(manifest) - {"reconciliation"} != {*METADATA, "editions", "history"}
            or any(manifest.get(key) != value for key, value in METADATA.items())):
        raise ValueError("Unexpected land transaction raw manifest metadata")
    if "reconciliation" in manifest:
        reference = manifest["reconciliation"]
        if (not isinstance(reference, dict) or set(reference) != {"path", "sha256"}
                or reference["path"] != REFERENCE_MANIFEST or not isinstance(reference["sha256"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", reference["sha256"])):
            raise ValueError("Unexpected land transaction reconciliation reference")
    editions, history = manifest["editions"], manifest["history"]
    if not isinstance(editions, list) or not editions or not isinstance(history, list):
        raise ValueError("Expected at least one current workbook and an archived workbook list")
    for edition in [*editions, *history]:
        check_edition(edition)
    years = [edition["year"] for edition in editions]
    if years != list(range(FIRST_YEAR, FIRST_YEAR + len(years))):
        raise ValueError("Current municipal workbooks must cover consecutive calendar years from 2005")
    if any(edition["year"] not in years for edition in history):
        raise ValueError("Archived workbook year absent from current editions")
    paths = [edition["file"] for edition in [*editions, *history]]
    if len(paths) != len(set(paths)):
        raise ValueError("Duplicate municipal workbook paths in the raw manifest")
    return manifest


def read_columns(sheet, year):
    if not sheet.nrows or tuple(label(cell) for cell in sheet.row_values(0)[:2]) != ("JISコード", "市区町村名"):
        raise ValueError(f"{year} {sheet.name}: expected JIS code and municipality headers")
    headers = sheet.row_values(0)[2:]
    has_total = bool(headers and label(headers[0]) == "合計番号")
    month_headers = [label(int(value) if isinstance(value, float) and value.is_integer() else value)
                     for value in headers[has_total:]]
    first = FIRST_MONTH if year == FIRST_YEAR else 1
    expected = [f"{year}{month:02d}" for month in range(first, first + len(month_headers))]
    if not month_headers or first + len(month_headers) > 13 or month_headers != expected:
        raise ValueError(f"{year} {sheet.name}: unexpected or nonconsecutive month columns: {month_headers!r}")
    return tuple(f"{month[:4]}-{month[4:]}" for month in month_headers), 2 + has_total


def municipality_code(value):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    normalized = unicodedata.normalize("NFKC", str(value)).strip()
    if not re.fullmatch(r"[0-9]{4,5}", normalized):
        raise ValueError(f"Expected a four- or five-digit JIS municipality code, found {value!r}")
    code = normalized.zfill(5)
    if code[:2] not in PREFECTURES or code.endswith("000"):
        raise ValueError(f"Expected a municipality, found code {value!r}")
    return code


def read_count(cell, xlrd):
    if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return None, None
    if cell.ctype == xlrd.XL_CELL_TEXT:
        value = cell.value.strip()
        if not value:
            return None, None
        if value in MISSING_MARKERS:
            return None, value
    if (cell.ctype != xlrd.XL_CELL_NUMBER or not math.isfinite(cell.value)
            or not 0 <= cell.value < 2**53 or not cell.value.is_integer()):
        raise ValueError(f"Expected a nonnegative whole count or a missing cell, found {cell.value!r}")
    return int(cell.value), None


def read_source_rows(sheet, year, first_column, xlrd):
    groups = defaultdict(list)
    names = set()
    for row_index in range(1, sheet.nrows):
        try:
            code = municipality_code(sheet.cell_value(row_index, 0))
            name = sheet.cell_value(row_index, 1)
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"Missing municipality name for {code}")
            name = name.strip()
            if (code, name) in names:
                raise ValueError(f"Duplicate source name for {code}: {name!r}")
            names.add((code, name))
            cells = [read_count(cell, xlrd) for cell in sheet.row(row_index)[first_column:]]
            counts, markers = map(tuple, zip(*cells, strict=True))
            if first_column == 3:
                total, _ = read_count(sheet.cell(row_index, 2), xlrd)
                if total != sum(count for count in counts if count is not None):
                    raise ValueError(f"Monthly cells do not reconcile with the source annual total for {code} {name}")
        except ValueError as error:
            raise ValueError(f"{year} {sheet.name}, row {row_index + 1}: {error}") from error
        groups[code].append(SourceRow(name, counts, markers))
    if not groups:
        raise ValueError(f"{year} {sheet.name}: no municipal rows")
    return groups


def source_cell(row, index):
    entry = {
        "sourceAreaName": row.name, "transactionCount": row.counts[index],
    }
    if row.markers[index] is not None:
        entry["sourceMarker"] = row.markers[index]
    return entry


def area_table(year, code, source_rows, months):
    source_rows = sorted(source_rows, key=lambda row: row.name)
    unrelated = OTHER_GEOGRAPHIES.get((year, code))
    primary = max((row for row in source_rows if row.name != unrelated), key=lambda row: max(
        (index for index, count in enumerate(row.counts) if count is not None), default=-1
    ), default=source_rows[0])
    rows = []
    for index, month in enumerate(months):
        supplied = [row for row in source_rows if row.counts[index] is not None]
        has_marker = any(row.markers[index] is not None for row in source_rows)
        ambiguous = supplied and (len(supplied) > 1 or supplied[0].name == unrelated or has_marker)
        record = {"month": month, "transactionCount": None}
        if ambiguous:
            record["missingReason"] = "ambiguousSourceRows"
        elif supplied:
            record["transactionCount"] = supplied[0].counts[index]
        else:
            record["missingReason"] = "sourceMarker" if has_marker else "sourceBlank"
        if len(source_rows) > 1 or ambiguous:
            record["sourceRows"] = [source_cell(row, index) for row in source_rows]
        else:
            record["sourceAreaName"] = primary.name
            if primary.markers[index] is not None:
                record["sourceMarker"] = primary.markers[index]
        rows.append(record)
    return AreaTable(code, code[:2], primary.name, tuple(row.name for row in source_rows), tuple(rows))


def load_xlrd():
    try:
        import xlrd
    except ModuleNotFoundError as error:
        if error.name != "xlrd":
            raise
        raise ValueError(f"Install xlrd {XLRD_VERSION} with {XLRD_INSTALL}") from error
    if xlrd.__version__ != XLRD_VERSION:
        raise ValueError(f"Expected xlrd {XLRD_VERSION}. Install it with {XLRD_INSTALL}")
    return xlrd


def read_workbook(payload, year):
    check_payload(payload, year)
    xlrd = load_xlrd()
    try:
        with xlrd.open_workbook(file_contents=payload, on_demand=True) as workbook:
            if workbook.nsheets != 1:
                raise ValueError(f"{year}: expected one municipal worksheet, found {workbook.sheet_names()!r}")
            sheet = workbook.sheet_by_index(0)
            months, first_column = read_columns(sheet, year)
            groups = read_source_rows(sheet, year, first_column, xlrd)
            areas = {code: area_table(year, code, rows, months) for code, rows in groups.items()}
            return YearTable(months, areas, sheet.name, sheet.nrows - 1)
    except (xlrd.XLRDError, xlrd.compdoc.CompDocError, StructError, IndexError, KeyError, AssertionError, EOFError) as error:
        raise ValueError(f"{year}: invalid MLIT municipal workbook: {error}") from error


def edition_payload(raw, edition, *, folder="workbooks"):
    path = raw / edition["file"]
    if path.is_symlink() or not path.is_file() or path.stat().st_size != edition["bytes"]:
        raise ValueError(f"Missing or incorrectly sized raw workbook: {path}")
    payload = path.read_bytes()
    if source_edition(edition["year"], edition["url"], payload, folder=folder) != edition:
        raise ValueError(f"Raw workbook SHA-256 differs from the manifest: {path}")
    return payload


def geography_type(code, name):
    if code in SPECIAL_WARDS:
        return "special_ward"
    if name.endswith("区"):
        return "designated_city_ward"
    return "municipality"


def update_month_summary(month, code, row):
    month["digest"].update(json_bytes({"areaCode": code, **row}))
    count = row["transactionCount"]
    if count is not None:
        month["reportedAreas"] += 1
        month["totalCount"] += count


def regional_months(payload, year, sheet_name, row_number, area_name, xlrd):
    with xlrd.open_workbook(file_contents=payload, on_demand=True) as workbook:
        sheet = workbook.sheet_by_name(sheet_name)
        months = [f"{month}月" for month in range(1, 13)]
        month_columns = [(label(value), index) for index, value in enumerate(sheet.row_values(5))
                         if re.fullmatch(r"[0-9]+月", label(value))]
        if (label(sheet.cell_value(1, 0)) != "土地取引件数"
                or label(sheet.cell_value(2, 19)) != sheet_name
                or label(sheet.cell_value(4, 1)) != f"{year}年"
                or label(sheet.cell_value(5, 0)) != "市区町村名"
                or [heading for heading, _ in month_columns] != months
                or sheet.cell_value(row_number - 1, 0) != area_name
                or sum(sheet.cell_value(index, 0) == area_name for index in range(6, sheet.nrows)) != 1):
            raise ValueError(f"Unexpected regional workbook row for {year} {sheet_name} {area_name}")
        return {
            f"{year}-{month:02d}": read_count(sheet.cell(row_number - 1, column), xlrd)[0]
            for month, (_, column) in enumerate(month_columns, 1)
        }


def read_reconciliations(raw, reference):
    directory = raw / "references"
    if reference is None:
        if directory.exists():
            raise ValueError("Unlisted regional workbooks in the raw municipality archive")
        return {}
    reference_file = raw / reference["path"]
    if directory.is_symlink() or reference_file.is_symlink():
        raise ValueError("Expected regular regional reconciliation files")
    reference_data = reference_file.read_bytes()
    if sha256(reference_data).hexdigest() != reference["sha256"]:
        raise ValueError("Regional reconciliation manifest SHA-256 differs from the raw manifest")
    data = json.loads(reference_data)
    if (not isinstance(data, dict) or data.keys() != {"sources", "matches", "comparisons"}
            or any(not isinstance(value, list) or not value for value in data.values())):
        raise ValueError("Unexpected land transaction regional reconciliation entries")
    sources = {}
    for entry in data["sources"]:
        check_edition(entry, folder="references")
        if entry["sha256"] in sources:
            raise ValueError("Duplicate regional land transaction workbook")
        sources[entry["sha256"]] = entry
    expected = {REFERENCE_MANIFEST, *(entry["file"] for entry in sources.values())}
    if {path.relative_to(raw).as_posix() for path in directory.iterdir()} != expected:
        raise ValueError("Retained regional workbooks differ from their manifest")
    payloads = {digest: edition_payload(raw, entry, folder="references") for digest, entry in sources.items()}
    xlrd = load_xlrd()
    matches = {}
    references = [(entry, False) for entry in data["matches"]] + [(entry, True) for entry in data["comparisons"]]
    for entry, comparison_only in references:
        fields = ("areaCode", "sha256", "sheet", "sourceRow", "sourceAreaName", "months")
        if not isinstance(entry, dict) or entry.keys() != set(fields):
            raise ValueError(f"Unexpected regional reconciliation entry: {entry!r}")
        code, source, sheet, position, name, months = (entry[key] for key in fields)
        if (code != municipality_code(code) or type(position) is not int or position < 7
                or not months or not isinstance(source, str)
                or source not in sources or not isinstance(sheet, str) or not isinstance(name, str)):
            raise ValueError(f"Invalid regional reconciliation for {code}")
        edition = sources[source]
        try:
            reported = regional_months(payloads[source], edition["year"], sheet, position, name, xlrd)
        except (xlrd.XLRDError, xlrd.compdoc.CompDocError, StructError, IndexError, KeyError, AssertionError,
                EOFError) as error:
            raise ValueError(f"Invalid regional workbook for {code}: {error}") from error
        provenance = {
            "url": edition["url"], "sha256": source, "sheet": sheet,
            "sourceRow": position, "sourceAreaName": name,
        }
        if comparison_only:
            if not isinstance(months, list):
                raise ValueError(f"Invalid comparison months for {code}")
            # A second official table may use a different provisional value.
            # Keep both observations, never blend them or overwrite the primary.
            for month in months:
                key = (code, month)
                if key in matches or type(reported.get(month)) is not int:
                    raise ValueError(f"Invalid regional comparison for {code} {month}")
                matches[key] = (None, reported[month], provenance)
            continue
        if not isinstance(months, dict):
            raise ValueError(f"Invalid municipal reference type for {code}")
        for month, parts in months.items():
            key = (code, month)
            if (key in matches or month not in reported or not isinstance(parts, dict) or len(parts) < 2
                    or any(type(value) is not int or value < 0 for value in parts.values())
                    or sum(parts.values()) != reported[month]):
                raise ValueError(f"Reconciliation disagrees with the regional workbook for {code} {month}")
            matches[key] = (parts, reported[month], provenance)
    return matches


def reconcile_row(row, code, matches):
    match = matches.pop((code, row["month"]), None)
    if match is None:
        return row
    parts, count, provenance = match
    if parts is None:
        if row.get("sourceAreaName") != provenance["sheet"] + provenance["sourceAreaName"]:
            raise ValueError(f"Different municipal names for comparison in {code}")
        return {**row, "regionalComparison": {**provenance, "transactionCount": count}}
    values = {source["sourceAreaName"]: source["transactionCount"] for source in row.get("sourceRows", ())}
    if row.get("missingReason") != "ambiguousSourceRows" or parts != values:
        raise ValueError(f"Reconciliation disagrees with the municipal workbook for {code} {row['month']}")
    return {**{key: value for key, value in row.items() if key != "missingReason"},
            "transactionCount": count, "reconciliation": provenance}


def build_prefecture_catalogs(files, areas, start, end):
    grouped = defaultdict(dict)
    for code, area in areas.items():
        grouped[area["prefectureCode"]][code] = area
    catalogs = {}
    for code, entries in sorted(grouped.items()):
        catalog = {
            **METADATA, "editing": EDITING, "unit": UNIT, "prefectureCode": code,
            "from": start, "through": end, "areas": entries,
        }
        catalog["version"] = sha256(json_bytes(catalog)).hexdigest()
        path = f"catalogs/{code}.json"
        files[path] = json_bytes(catalog)
        catalogs[code] = {"path": path, "sha256": sha256(files[path]).hexdigest(), "version": catalog["version"]}
    return catalogs


def area_bytes(metadata, rows):
    # One observation per line keeps a monthly patch proportional to the new
    # month instead of replacing 20+ years for every municipality.
    header = json_bytes(metadata).removesuffix(b"}\n")
    observations = b",\n".join(json_bytes(row).removesuffix(b"\n") for row in rows)
    return header + b',"rows":[\n' + observations + b"\n]}\n"


def build_release(raw=RAW):
    manifest = read_manifest(raw)
    reconciliations = read_reconciliations(raw, manifest.get("reconciliation"))
    editions = manifest["editions"]
    expected_raw = {entry["file"] for entry in [*editions, *manifest["history"]]}
    workbook_dir = raw / "workbooks"
    if workbook_dir.is_symlink() or {path.relative_to(raw).as_posix() for path in workbook_dir.iterdir()} != expected_raw:
        raise ValueError("Retained municipal workbooks differ from the raw manifest")
    for archived in manifest["history"]:
        read_workbook(edition_payload(raw, archived), archived["year"])

    sources = []
    tables = defaultdict(list)
    monthly = {}
    for index, edition in enumerate(editions):
        table = read_workbook(edition_payload(raw, edition), edition["year"])
        if {area.prefecture_code for area in table.areas.values()} != PREFECTURES:
            raise ValueError(f"{edition['year']}: expected municipal rows from all 47 prefectures")
        if index < len(editions) - 1 and not table.months[-1].endswith("-12"):
            raise ValueError(f"{edition['year']}: historical workbook ends before December")
        descriptor = {
            key: value for key, value in edition.items()
            if key != "file"
        }
        sources.append({
            **descriptor, "sheet": table.sheet_name, "from": table.months[0],
            "through": table.months[-1], "sourceRowCount": table.source_row_count,
            "areaCount": len(table.areas),
        })
        for month in table.months:
            monthly[month] = {"digest": sha256(), "reportedAreas": 0, "totalCount": 0}
        for code, area in table.areas.items():
            tables[code].append(area)

    files = {}
    areas = {}
    for code, series in sorted(tables.items()):
        latest = series[-1]
        name = latest.area_name
        rows = []
        for table in series:
            for municipal_row in table.rows:
                row = reconcile_row(municipal_row, code, reconciliations)
                update_month_summary(monthly[row["month"]], code, row)
                # The area name already supplies the label for ordinary rows.
                rows.append({key: value for key, value in row.items()
                             if key != "sourceAreaName" or value != name})
        source_names = list(dict.fromkeys(name for table in series for name in table.source_names))
        reported_months = [row["month"] for row in rows if row["transactionCount"] is not None]
        summary = {
            "areaCode": code, "areaName": name, "prefectureCode": latest.prefecture_code,
            "geographyType": geography_type(code, name), "from": rows[0]["month"],
            "through": rows[-1]["month"],
            "firstReportedMonth": reported_months[0] if reported_months else None,
            "lastReportedMonth": reported_months[-1] if reported_months else None,
        }
        area = {
            **METADATA, "editing": EDITING, "unit": UNIT, **summary,
            "sourceAreaNames": source_names,
        }
        path = f"areas/{code}.json"
        payload = area_bytes(area, rows)
        files[path] = payload
        areas[code] = {**summary, "path": path, "sha256": sha256(payload).hexdigest()}
    if reconciliations:
        raise ValueError(f"Regional reconciliations lack municipal workbook rows: {sorted(reconciliations)}")
    start, end = sources[0]["from"], sources[-1]["through"]
    current = {
        **METADATA, "editing": EDITING, "unit": UNIT,
        "definition": "土地の売買、払下げ（売払い）、買収の件数。区分所有権の移転に係る土地取引には新築・中古を含む。",
        "notes": [
            "各年の「市町村一括」に掲載された市区町村コードと名称を使用。年次によって掲載される地域は異なる。",
            "数値の0は原表に明記された0件。空欄・欠測記号・地理を確定できない重複行の件数はnull。",
            "年の原表にコードが掲載されていない場合、その年の月次行はない。",
            "地域ごとのfromとthroughは行の掲載範囲。firstReportedMonthとlastReportedMonthは数値のある範囲。",
            "同じコードに複数行がある月はsourceRowsに原表の名称と件数を保存。同一自治体として地域別表で合計を照合できた月にはreconciliationで出典を示す。",
            "市町村合併・政令指定都市移行・行政区再編による境界や名称の変化を遡及調整しない。",
            "暫定値が地域別表と異なる場合がある。時系列は市町村一括表を使い、照合した別表の値はregionalComparisonに記録。",
            "月別のtotalCountは検査用の数値行の合計。全国集計表の公表値とは異なる場合がある。",
        ],
        "from": start, "through": end,
        "months": [
            {"month": month, "sha256": stats["digest"].hexdigest(),
             "reportedAreas": stats["reportedAreas"], "totalCount": stats["totalCount"]}
            for month, stats in monthly.items()
        ],
        "sources": sources,
        "archivedSources": [{key: value for key, value in edition.items() if key != "file"}
                            for edition in manifest["history"]],
        "areas": areas,
        "catalogs": build_prefecture_catalogs(files, areas, start, end),
    }
    current["version"] = sha256(json_bytes(current)).hexdigest()
    files["current.json"] = json_bytes(current)
    return files


def verify_files(output, files):
    for name in ("areas", "catalogs"):
        directory = output / name
        expected = {path for path in files if path.startswith(f"{name}/")}
        if (directory.is_symlink() or not directory.is_dir()
                or {path.relative_to(output).as_posix() for path in directory.iterdir()} != expected):
            raise ValueError(f"Published files differ from the generated release: {directory}")
    for name, payload in files.items():
        path = output / name
        if path.is_symlink() or not path.is_file() or path.read_bytes() != payload:
            raise ValueError(f"Published file differs from the generated release: {path}")


def write_file(path, payload):
    if path.is_file() and not path.is_symlink() and path.read_bytes() == payload:
        return
    staging = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            staging = Path(stream.name)
            stream.write(payload)
        staging.chmod(0o644)
        staging.replace(path)
    finally:
        if staging is not None:
            staging.unlink(missing_ok=True)


def publish(raw=RAW, output=PUBLISHED, verify=False):
    files = build_release(raw)
    if not verify:
        directories = {"areas": r"[0-9]{5}\.json", "catalogs": r"[0-9]{2}\.json"}
        for name in directories:
            directory = output / name
            if directory.is_symlink():
                raise ValueError(f"Expected a regular output directory: {directory}")
            directory.mkdir(parents=True, exist_ok=True)
        current = output / "current.json"
        for name, payload in files.items():
            if name != "current.json":
                write_file(output / name, payload)
        for name, pattern in directories.items():
            for stale in (output / name).iterdir():
                if re.fullmatch(pattern, stale.name) and stale.relative_to(output).as_posix() not in files:
                    stale.unlink()
        write_file(current, files["current.json"])
    verify_files(output, files)
    return json.loads(files["current.json"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW, help="Retained municipal workbook directory")
    parser.add_argument("--output", type=Path, default=PUBLISHED, help="Published JSON directory")
    parser.add_argument("--verify", action="store_true", help="Check that the output matches offline regeneration")
    args = parser.parse_args()
    try:
        result = publish(raw=args.raw, output=args.output, verify=args.verify)
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")
    print(f"{result['from']}–{result['through']}: {len(result['areas'])} areas (version {result['version']})")


if __name__ == "__main__":
    main()
