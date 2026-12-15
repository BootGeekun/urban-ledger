"""Publish source-attributed REINS series inventories from verified numerical observations."""
import argparse
from collections import Counter
from pathlib import Path
import json

from publish_regional_reins import ETAG, HASH, ROOT, archive_path, digest, write_files
from publish_retail_rent import json_bytes
from regional_reins_pdf import EAST, pdf_text
from reins_report_archive import archive_series
from reins_report_activity import usage, west_usage
from reins_report_annual import annual_locations
from reins_report_book_stats import workbook_stats
from reins_report_chubu import price_trend, profile
from reins_report_kinki import monthly_kinki
from reins_report_market import chubu_market, east_market, west_market
from reins_report_pdf_year import annual_table, chubu_yearbook
from reins_report_sources import (ANNUAL, GROUPS, NATIONAL, PUBLISHERS, QUARTERLY, TITLES,
                                  Document, slots)
from reins_report_summaries import summary
from reins_report_topics import age_market, age_sales, costs, registration_days, rentals
from reins_report_values import require, validate_series


READ_PDF = {
    "E01": east_market, "E02": east_market, "E03": summary, "E04": summary,
    "E06": registration_days, "E07": rentals, "E08": age_sales, "E10": costs, "E11": age_market, "E12": usage,
    "K04": summary, "K05": usage, "C01": price_trend, "C02": profile, "C03": chubu_market,
    "C04": usage, "C05": summary, "W01": west_market, "W02": summary, "W03": summary, "W06": west_usage,
}


def indicators(doc, body):
    if doc.ref in ("E05", "K03"):
        east = doc.ref == "E05"
        groups = annual_locations(body, doc.period, east)
        if doc.period >= "2025":
            groups.extend(workbook_stats(body, doc.period, east))
        return groups
    if doc.ref == "C06":
        return chubu_yearbook(body, doc.period)
    if doc.ref == "K01":
        return monthly_kinki(doc.period, body)
    if doc.ref == "W04":
        return [annual_table(pdf_text(body), doc.period, int(doc.slot[4:]), True)]
    return READ_PDF[doc.ref](doc, pdf_text(body))


def metadata(source):
    org, link = PUBLISHERS[GROUPS[source][0][0]]
    return {"schema": 1, "dataset": source, "credit": org, "sourceUrl": link,
            "editing": "各機構の公表統計をもとに街模様が指標を抽出・集計・加工。原資料の複製を含みません。"}


def credit(doc):
    org, link = PUBLISHERS[doc.ref[0]]
    if doc.ref == "E01":
        org = NATIONAL
    cadence = ("year" if doc.slot in ("E11", "E06-cal") else "fiscalYear" if doc.ref in ANNUAL else
               "quarterEnding" if doc.ref in QUARTERLY else "threeMonthsEnding" if doc.ref == "C02" else "month")
    return {"credit": org + "「" + TITLES[doc.ref] + "」", "sourceUrl": link,
            "basis": cadence, "slot": doc.slot, "period": doc.period}


def header(source, doc):
    return {**metadata(source), **credit(doc)}


def checked_document(source, item):
    expected = {"slot", "period", "url", "sha256", "tableSha256", "etag"}
    require(isinstance(item, dict) and all(isinstance(item.get(k), str) for k in expected),
            "Unexpected REINS inventory fields")
    doc = Document(item["slot"], item["period"], item["url"])
    if doc.pdf_archive:
        expected.add("parts")
        parts = item.get("parts")
        require(isinstance(parts, list) and len(parts) == 10 and not item["etag"] and
                item["sha256"] == digest(json_bytes(parts)), "Missing historical annual PDF inventory")
        for table, part in enumerate(parts, 24):
            require(isinstance(part, dict) and set(part) == {"url", "sha256"} and
                    part["url"] == archive_url(doc.period, table) and isinstance(part["sha256"], str)
                    and HASH.fullmatch(part["sha256"]), "Invalid archived PDF")
    require(set(item) == expected, "Unexpected REINS inventory attributes")
    require(doc.slot in slots(source) and doc.valid() and HASH.fullmatch(item["sha256"])
            and HASH.fullmatch(item["tableSha256"]) and (not item["etag"] or ETAG.fullmatch(item["etag"])),
            f"{source}: invalid source record")
    return doc


def manifest(source, entries):
    return {**metadata(source), "reports": entries}


def latest(source, entries):
    current, seen = {}, set()
    for item in entries:
        doc = checked_document(source, item)
        require(item["sha256"] not in seen and (doc.slot not in current or
                current[doc.slot]["period"] <= doc.period), "Duplicate or regressing annual or monthly report")
        current[doc.slot] = item
        seen.add(item["sha256"])
    require(current.keys() == slots(source), "Incomplete source inventory")
    for section in (("C01", "C02", "C03"), ("W04",), ("E01", "E02")):
        require(len({item["period"] for slot, item in current.items() if slot[:3] in section}) <= 1,
                "Inconsistent editions within a single release")
    return current


def retained(repo, source):
    raw = (repo / "data/raw" / source / "manifest.json").read_bytes()
    entries = json.loads(raw)["reports"]
    require(isinstance(entries, list) and raw == json_bytes(manifest(source, entries)), "Invalid REINS manifest")
    latest(source, entries)
    return entries


def archive_url(year, table):
    return EAST + f"/pdf/trend/nmw/NMW_{year}/NMW_{year}_1_{table}.pdf"


def extract(source, doc, body, etag=""):
    require(doc.slot in slots(source) and doc.valid(), "Invalid document identity")
    if doc.pdf_archive:
        # One retained edition for the ten separately cited public tables.
        # No password-protected workbooks or invented aggregate source URL.
        require(isinstance(body, dict) and set(body) == set(range(24, 34)), "Incomplete archive bundle")
        parts = [{"url": archive_url(doc.period, n), "sha256": digest(body[n])} for n in sorted(body)]
        groups = archive_series(body, doc.period)
        body = json_bytes(parts)
    else:
        groups = indicators(doc, body)
    validate_series(groups)
    data = json_bytes({**header(source, doc), "series": groups})
    item = {"slot": doc.slot, "period": doc.period, "url": doc.url, "sha256": digest(body),
            "tableSha256": digest(data), "etag": etag if ETAG.fullmatch(etag) else ""}
    if doc.pdf_archive:
        item["parts"] = parts
    checked_document(source, item)
    return item, data


def inventory(groups):
    details = []
    for group in groups:
        fields, rows = group["columns"], group["rows"]
        descriptor = {"name": group["name"], "columns": fields, "rows": len(rows), "hold": group["hold"]}
        for key in ("area", "kind", "stage", "category"):
            if key in fields:
                index = fields.index(key)
                descriptor[key + "Count"] = len({row[index] for row in rows})
        if "count" in fields:
            i = fields.index("count")
            require(all(type(r[i]) is int and 0 <= r[i] < 10**9 for r in rows), "Bad observation count")
            descriptor["populatedRows"] = sum(r[i] > 0 for r in rows)
        details.append(descriptor)
    return details


def public_files(source, entries, read):
    current = latest(source, entries)
    reports = {}
    for item in entries:
        doc = checked_document(source, item)
        body = read(item)
        require(digest(body) == item["tableSha256"], "REINS data digest mismatch")
        data = json.loads(body)
        groups = data.pop("series")
        require(data == header(source, doc) and body == json_bytes({**data, "series": groups}),
                "REINS source attribution or encoding changed")
        validate_series(groups)
        info = inventory(groups)
        if current[doc.slot] == item:
            reports[doc.slot] = {**credit(doc), "sha256": item["sha256"], "tableSha256": item["tableSha256"],
                                 "series": info}
    # The inventory identifies the current table of each independent edition.
    # Keep any held series discoverable but out of the ready-to-use row count.
    counts = Counter()
    for report in reports.values():
        for group in report["series"]:
            counts["held" if group["hold"] else "ready"] += group["rows"]
    release = {**metadata(source), "version": digest(json_bytes(entries)), "reports": reports,
               "collectedEditions": len(entries), "readyRows": counts["ready"], "heldRows": counts["held"]}
    return {Path("current.json"): json_bytes(release)}


def release_files(repo, source, entries, additions):
    root = Path("data/raw", source)
    tables = {root / archive_path(item): data for item, data in additions}
    updated = [*entries, *(item for item, data in additions)]

    def read(item):
        path = root / archive_path(item)
        return tables[path] if path in tables else (repo / path).read_bytes()
    outputs = public_files(source, updated, read)
    return {**tables, root / "manifest.json": json_bytes(manifest(source, updated)),
            **{Path("data/published", source, path): output for path, output in outputs.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=GROUPS, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    entries = retained(ROOT, args.source)
    base = ROOT / "data/raw" / args.source
    require({p.relative_to(base) for p in (base / "tables").iterdir()} == {archive_path(x) for x in entries},
            "Unexpected or missing REINS data files")
    files = public_files(args.source, entries, lambda x: (base / archive_path(x)).read_bytes())
    write_files(args.output, files)


if __name__ == "__main__":
    main()
