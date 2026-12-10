#!/usr/bin/env python3
"""Publish the MLIT condominium index original series from the retained workbook."""

import argparse
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from urllib.parse import urljoin
from urllib.request import Request, build_opener
from zipfile import BadZipFile, ZipFile
from xml.etree.ElementTree import ParseError

from check_urban_redevelopment_sources import Listing, NoRedirect, TRANSPORT_FAILURES, fetch, section
from publish_housing_rent import REL_NS, XLSX_NS, read_xml
from publish_retail_rent import json_bytes
from publish_urban_redevelopment import DATA, LICENSE, TERMS


DATASET = "residential-condo-price-index"
RAW = DATA / "raw" / DATASET
PUBLISHED = DATA / "published" / DATASET / "current.json"
MLIT = "https://www.mlit.go.jp"
SOURCE = MLIT + "/totikensangyo/totikensangyo_tk5_000085.html"
METHODOLOGY = MLIT + "/common/001360416.pdf"
ARCHIVE_URL = re.compile(re.escape(MLIT) + r"/(?:totikensangyo/content|common)/[0-9]{9}\.xlsx")
RELEASE_URL = re.compile(re.escape(MLIT) + r"/(?:totikensangyo/content|common)/[0-9]{9}\.pdf")
SOURCE_LIMIT = 4 * 1024 * 1024
# The three metropolitan areas and nine blocks follow the table on methodology p. 3.
SERIES = {
    "1": ("全国", " ".join(f"{code:02}" for code in range(1, 48))),
    "2-1": ("北海道地方", "01"),
    "2-2": ("東北地方", "02 03 04 05 06 07 15"),
    "2-3": ("関東地方", "08 09 10 11 12 13 14 19"),
    "2-4": ("北陸地方", "16 17 18"),
    "2-5": ("中部地方", "20 21 22 23 24"),
    "2-6": ("近畿地方", "25 26 27 28 29 30"),
    "2-7": ("中国地方", "31 32 33 34 35"),
    "2-8": ("四国地方", "36 37 38 39"),
    "2-9": ("九州・沖縄地方", "40 41 42 43 44 45 46 47"),
    "3-1": ("南関東圏", "11 12 13 14"),
    "3-2": ("名古屋圏", "21 23 24"),
    "3-3": ("京阪神圏", "26 27 28"),
    "4-1": ("東京都", "13"),
    "4-2": ("愛知県", "23"),
    "4-3": ("大阪府", "27"),
}
SOURCE_NOTES = {
    "4-1": "2007年4月～2008年3月の東京都の値の追加出典は（公社）東京都不動産鑑定士協会です。",
    "4-2": "原表の愛知県不動産鑑定士協会への追加出典注記（2006年11月以前）に該当するマンションの値はありません。",
    "4-3": "原表の大阪府不動産鑑定士協会への追加出典注記（2006年11月以前）に該当するマンションの値はありません。",
}
EXCEL_EPOCH = date(1899, 12, 30)


def month_from_serial(serial):
    if not re.fullmatch(r"[0-9]+", serial or "") or not 30_000 <= int(serial) <= 100_000:
        raise ValueError(f"Unexpected Excel month: {serial!r}")
    return (EXCEL_EPOCH + timedelta(days=int(serial))).replace(day=1)


def numeric(cell):
    if cell is None:
        return None
    if cell.find(f"{XLSX_NS}f") is not None or cell.get("t", "n") != "n":
        raise ValueError(f"Expected a literal numeric cell at {cell.get('r')}")
    return cell.findtext(f"{XLSX_NS}v")


def number(value, *, count=False):
    if value is None:
        return None
    parsed = Decimal(value)
    if not parsed.is_finite() or parsed < 0 or (not count and parsed == 0):
        raise ValueError(f"Unexpected index or sample count: {value!r}")
    if parsed == parsed.to_integral_value():
        return int(parsed)
    if count:
        raise ValueError(f"Expected an integer sample count: {value!r}")
    return float(parsed)


def read_series(sheet, strings, formats):
    cells = {cell.get("r"): cell for cell in sheet.findall(f"{XLSX_NS}sheetData/{XLSX_NS}row/{XLSX_NS}c")}

    def label(ref):
        cell = cells.get(ref)
        if cell is None or cell.get("t") != "s":
            return None
        return strings[int(cell.findtext(f"{XLSX_NS}v"))]

    code, name = label("K1"), label("L1")
    if (code not in SERIES or name != SERIES[code][0] or label("K5") != "マンション（区分所有）"
            or label("K8") != "不動産価格指数\n（住宅）" or label("M8") != "サンプル数"
            or label("K9") != "Property Price Index (average of 2010=100)"
            or (label("L8") or "").strip() != "対前年同月比（%）"):
        raise ValueError(f"Unexpected original-series workbook headers for {name!r}")

    rows = []
    previous_month = None
    for row in sheet.findall(f"{XLSX_NS}sheetData/{XLSX_NS}row"):
        row_num = int(row.get("r"))
        if row_num < 10:
            continue
        index_cell = cells.get(f"K{row_num}")
        index = number(numeric(index_cell))
        samples = number(numeric(cells.get(f"M{row_num}")), count=True)
        if previous_month is None and index is None and samples is None:
            # The prefecture sheets contain older rows for residential land and detached houses.
            continue
        date_cell = cells.get(f"A{row_num}")
        if index is None and samples is None and (date_cell is None or date_cell.get("t", "n") != "n"):
            # An empty tail or footnote has no monthly observation.
            continue
        serial = numeric(date_cell)
        if serial is None and index is None and samples is None:
            continue
        month = month_from_serial(serial)
        if previous_month is not None and ((month.year - previous_month.year) * 12
                                           + month.month - previous_month.month != 1):
            raise ValueError(f"{name}: duplicate or missing published month {month:%Y-%m}")
        record = {"month": f"{month:%Y-%m}", "index": index, "sampleCount": samples}
        if index is not None and "(" in formats[int(index_cell.get("s", "0"))].split(";")[0]:
            record["referenceOnly"] = True
        rows.append(record)
        previous_month = month
    start = "2007-04" if code.startswith("4-") else "2008-04"
    if not rows or rows[0]["month"] != start:
        raise ValueError(f"{name}: unexpected condominium coverage start. Review the source notes")
    result = {"code": code, "name": name, "prefectureCodes": SERIES[code][1].split(), "rows": rows}
    if code in SOURCE_NOTES:
        result["sourceNote"] = SOURCE_NOTES[code]
    return result


def read_workbook(archive):
    with ZipFile(BytesIO(archive)) as workbook:
        root = read_xml(workbook, "xl/workbook.xml")
        props = root.find(f"{XLSX_NS}workbookPr")
        if props is not None and props.get("date1904", "0") not in ("0", "false"):
            raise ValueError("Unexpected Excel date system")
        paths = {node.get("Id"): node.get("Target") for node in read_xml(workbook, "xl/_rels/workbook.xml.rels")}
        strings = ["".join(node.text or "" for node in item.iter(f"{XLSX_NS}t"))
                   for item in read_xml(workbook, "xl/sharedStrings.xml")]
        styles = read_xml(workbook, "xl/styles.xml")
        custom = {node.get("numFmtId"): node.get("formatCode") for node in styles.findall(f"{XLSX_NS}numFmts/{XLSX_NS}numFmt")}
        formats = [custom.get(node.get("numFmtId"), "") for node in styles.find(f"{XLSX_NS}cellXfs")]
        result = {}
        for sheet in root.findall(f"{XLSX_NS}sheets/{XLSX_NS}sheet"):
            title = sheet.get("name")
            if not title.endswith("原系列") or title == "----->>原系列":
                continue
            target = paths[sheet.get(f"{REL_NS}id")]
            if not re.fullmatch(r"worksheets/sheet[0-9]+\.xml", target):
                raise ValueError(f"Unexpected Excel sheet path for {title!r}")
            series = read_series(read_xml(workbook, f"xl/{target}"), strings, formats)
            code = series["code"]
            if code in result or not title.startswith(series["name"]):
                raise ValueError(f"Duplicate or mismatched original-series sheet {title!r}")
            result[code] = series
    if result.keys() != SERIES.keys():
        raise ValueError("The workbook does not contain all 16 original geographic series")
    if len({r["rows"][-1]["month"] for r in result.values()}) != 1:
        raise ValueError("The official sheet periods disagree")
    return [result[code] for code in SERIES]


def build_release(raw_dir):
    entry = json.loads((raw_dir / "manifest.json").read_bytes())
    through = entry["through"]
    digest = entry["archiveSha256"]
    if (entry["dataset"] != DATASET or entry["schemaVersion"] != 1 or entry["source"] != SOURCE
            or not ARCHIVE_URL.fullmatch(entry["archiveSource"]) or not RELEASE_URL.fullmatch(entry["releaseSource"])
            or entry["methodology"] != METHODOLOGY or entry["license"] != LICENSE or entry["terms"] != TERMS
            or not entry["credit"].strip() or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", through)
            or date.fromisoformat(entry["releasedOn"]).isoformat() != entry["releasedOn"]
            or entry["releasedOn"] < through + "-01" or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or entry["file"] != f"residential-{through}-{digest[:12]}.xlsx"
            or type(entry["archiveBytes"]) is not int or not 0 < entry["archiveBytes"] <= SOURCE_LIMIT):
        raise ValueError("Unexpected residential index source manifest")
    path = raw_dir / entry["file"]
    if path.stat().st_size != entry["archiveBytes"]:
        raise ValueError("Retained workbook size differs from the manifest")
    archive = path.read_bytes()
    if sha256(archive).hexdigest() != digest:
        raise ValueError("Retained workbook SHA-256 differs from the manifest")
    series = read_workbook(archive)
    if series[0]["rows"][-1]["month"] != through:
        raise ValueError("The latest workbook month differs from the reviewed release month")
    result = {key: entry[key] for key in ("dataset", "schemaVersion", "through", "releasedOn", "releaseSource",
                                           "source", "archiveSource", "archiveBytes", "archiveSha256",
                                           "methodology", "license", "terms", "credit")}
    result.update(baseYear=2010, baseIndex=100, frequency="monthly", seasonalAdjustment="original", series=series)
    return {**result, "version": sha256(json_bytes(result)).hexdigest()}


def locate_archive(body):
    latest = section(Listing(body).lines, "最新データ", re.compile(r"更新情報$"))
    matches = [i for i, (label, _) in enumerate(latest) if label == "不動産価格指数(住宅)"]
    if len(matches) != 1 or matches[0] + 1 >= len(latest):
        raise ValueError("Expected one residential price index in the official latest data table")
    label, links = latest[matches[0] + 1]
    url = urljoin(SOURCE, links[0][1]) if label == "Excel" and len(links) == 1 and links[0][0] == "Excel" else ""
    if not ARCHIVE_URL.fullmatch(url):
        raise ValueError("Unrecognized official residential Excel URL")
    return url


def fetch_workbook(url):
    with build_opener(NoRedirect()).open(Request(url, headers={"Accept-Encoding": "identity"}), timeout=30) as response:
        body = response.read(SOURCE_LIMIT + 1)
        if (response.status != 200 or len(body) > SOURCE_LIMIT or not body.startswith(b"PK\x03\x04")
                or response.headers.get("Content-Length", str(len(body))) != str(len(body))
                or response.headers.get("Content-Encoding", "identity") != "identity"):
            raise ValueError("Unexpected status, length or format for the residential Excel response")
        return body


def compare_series(accepted, observed):
    before = {(region["code"], row["month"]): row for region in accepted for row in region["rows"]}
    after = {(region["code"], row["month"]): row for region in observed for row in region["rows"]}
    common = before.keys() & after.keys()
    return {
        "revisedRows": sum(before[key] != after[key] for key in common),
        "addedRows": len(after.keys() - before.keys()),
        "removedRows": len(before.keys() - after.keys()),
        "clearedRows": sum(any(before[key][field] is not None and after[key][field] is None
                               for field in ("index", "sampleCount")) for key in common),
    }


def audit_release(accepted, remote_url, archive):
    digest = sha256(archive).hexdigest()
    locator_changed = remote_url != accepted["archiveSource"]
    changed = digest != accepted["archiveSha256"]
    report = {"status": "review" if locator_changed or changed else "unchanged",
              "archiveSource": remote_url, "observedArchiveSha256": digest, "archiveChanged": changed,
              "locatorChanged": locator_changed, "acceptedThrough": accepted["through"]}
    if changed:
        observed = read_workbook(archive)
        report.update(observedThrough=observed[0]["rows"][-1]["month"],
                      **compare_series(accepted["series"], observed))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--output", type=Path, default=PUBLISHED)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify", action="store_true")
    mode.add_argument("--check-source", action="store_true", help="Review the official current file without adopting it")
    args = parser.parse_args()
    try:
        release = build_release(args.raw)
        if args.check_source:
            url = locate_archive(fetch(SOURCE))
            report = audit_release(release, url, fetch_workbook(url))
            print(json.dumps(report, ensure_ascii=False, indent=2))
            raise SystemExit(int(report["status"] == "review"))
        output = json_bytes(release)
        if args.verify:
            if args.output.read_bytes() != output:
                raise ValueError("Published index differs from the retained workbook")
        else:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_bytes(output)
    except (*TRANSPORT_FAILURES, KeyError, IndexError, TypeError, ValueError, InvalidOperation, BadZipFile, ParseError) as exc:
        parser.exit(2 if args.check_source else 1, f"{parser.prog}: {exc}\n")


if __name__ == "__main__":
    main()
