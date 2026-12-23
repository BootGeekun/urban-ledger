"""Observe S12 releases and corrections without downloading nationwide archives."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from hashlib import sha256
import json
import re

from check_land_prices_update import (
    BASE, CORRECTIONS, NEWS, catalog_terms, cc_by_license, official_date, official_url, probe_archive, read_page,
)
from publish_station_passengers import DATA, DATASET
from publish_retail_rent import json_bytes
from release_calendar import publication_due
from source_update_errors import ManualReview, RetrySource, TRANSPORT_ERRORS, fail, source_transport, validate_source


RAW = DATA / "raw" / DATASET
OBSERVATION = "source-observation.json"
FIRST_YEAR = 2021
SPECIFICATION = BASE + "ksj/gml/product_spec/KS-PS-S12-v3_3.pdf"
TERMS = BASE + "ksj/other/agreement_01.html"
MAX_DOWNLOAD = 32 * 1024 * 1024


def stem(year):
    return f"S12-{(year + 1) % 100:02d}"


def archive_url(year):
    return f"{BASE}ksj/gml/data/S12/{stem(year)}/{stem(year)}_GML.zip"


def catalog_url(year):
    return f"{BASE}ksj/gml/datalist/KsjTmplt-S12-{year}.html"


def fiscal_year(label):
    if match := re.search(r"(20[0-9]{2})年度?", label):
        return int(match[1])
    if match := re.search(r"令和(元|[1-9][0-9]?)年度?", label):
        return 2018 + (1 if match[1] == "元" else int(match[1]))
    return None


def releases(page):
    years = {}
    for row in page.rows:
        if len(row) != 2 or "駅別乗降客数" not in row[1] or "の提供を開始しました" not in row[1]:
            continue
        released = official_date(row[0], "/")
        if released is None:
            raise ManualReview(f"Unrecognized S12 publication date: {row[0]}")
        if date.fromisoformat(released).year <= FIRST_YEAR:
            continue
        year = fiscal_year(row[1])
        if year is None or date.fromisoformat(released).year <= year:
            raise ManualReview(f"Unrecognized S12 reporting year: {row[1]}")
        if year >= FIRST_YEAR:
            years[year] = min(years.get(year, released), released)
    if not years:
        raise ManualReview("No recent station-passenger releases in the official KSJ news")
    return years


def corrections(page):
    if not any(len(row) == 4 and re.fullmatch(r"\d{4}\.\d{2}\.\d{2}", row[0]) for row in page.rows):
        raise ManualReview("Could not read the official KSJ corrections table")
    by_year = {}
    for row in page.rows:
        if len(row) != 4 or "駅別乗降客数" not in row[1]:
            continue
        published, label, filename, description = row
        year = fiscal_year(label)
        matches = {2000 + int(match) - 1 for match in re.findall(r"(?<![\w-])S12-([0-9]{2})(?![0-9])", filename)}
        recent = {value for value in matches if value >= FIRST_YEAR}
        if not recent and (year is None or year < FIRST_YEAR):
            continue
        published_on = official_date(published, ".")
        if not recent or (year is not None and recent != {year}) or not published_on or not description:
            raise ManualReview(f"Unrecognized official S12 correction: {row}")
        for value in recent:
            by_year.setdefault(value, []).append({"publishedOn": published_on, "files": filename, "description": description})
    return {year: sorted(notices, key=json_bytes) for year, notices in by_year.items()}


def confirm_catalog(year, page):
    catalog = catalog_url(year)
    links = {official_url(link, catalog) for link in page.links}
    download_rows = [row for row in page.rows if len(row) >= 5 and row[0] == "全国"
                     and fiscal_year(row[2]) == year]
    name = f"{stem(year)}_GML.zip"
    if (len(download_rows) != 1 or download_rows[0][4] != name or archive_url(year) not in links
            or TERMS not in links or cc_by_license(year, catalog_terms(page), catalog) is None
            or {url for url in links if url and re.fullmatch(r".*/KS-PS-S12-v[0-9]+_[0-9]+\.pdf", url)} != {SPECIFICATION}):
        raise ManualReview(f"S12 FY{year}: confirm the national ZIP URL, CC BY 4.0 terms and specification: {catalog}")
    offset = 6 + 4 * (year - 2011)
    headings = ("重複コード", "データ有無コード", "備考", "乗降客数")
    labels = {f"{title}{year} （S12_{offset + i:03d}）" for i, title in enumerate(headings)}
    if not labels.issubset({row[0] for row in page.rows if row}):
        raise ManualReview(f"S12 FY{year}: the official yearly attribute columns require review: {catalog}")


def revision_for(plan):
    return sha256(json_bytes({key: value for key, value in plan.items() if key != "revision"})).hexdigest()


def check(raw=RAW, *, fetch=None, head=None):
    fetch = fetch or read_page
    head = head or probe_archive
    active = json.loads((raw / "manifest.json").read_bytes())
    baseline = json.loads((raw / OBSERVATION).read_bytes())
    accepted_year = active["years"][-1]
    before = {row["year"]: row for row in baseline["archives"]}
    if (baseline["activeArchiveSha256"] != active["archiveSha256"]
            or len(before) != len(baseline["archives"])
            or set(before) != set(range(FIRST_YEAR, accepted_year + 1))
            or before[accepted_year]["size_bytes"] != active["archiveBytes"]):
        raise ValueError("The S12 observation baseline does not match the retained active edition")

    with validate_source(LookupError), ThreadPoolExecutor(max_workers=6) as pool:
        news = pool.submit(fetch, NEWS)
        errata = pool.submit(fetch, CORRECTIONS)
        announced = releases(news.result())
        revised = corrections(errata.result())
        monitored = announced | {year: row["releasedOn"] for year, row in before.items()}
        latest = max(monitored)
        if latest > accepted_year + 1 or revised.keys() - monitored.keys():
            raise ManualReview(f"S12 timeline requires review: accepted through {accepted_year}, latest {latest}")
        if (any(not publication_due(day) for day in announced.values())
                or any(not publication_due(n["publishedOn"]) for notices in revised.values() for n in notices)):
            raise RetrySource("S12 announcement or correction has a future publication date")
        catalogs = {year: pool.submit(fetch, catalog_url(year)) for year in {accepted_year, latest}}
        headers = {year: pool.submit(head, archive_url(year)) for year in monitored}
        for year in sorted(catalogs):
            confirm_catalog(year, catalogs[year].result())
        observed = []
        candidates = []
        for year in sorted(monitored):
            values = headers[year].result()
            if values["size_bytes"] > MAX_DOWNLOAD:
                raise ManualReview(f"S12 FY{year}: exceeds the inspected nationwide ZIP size limit")
            past = before.get(year, {}).get("notices", [])
            notices = {json_bytes(notice): notice for notice in [*past, *revised.get(year, [])]}
            record = {"year": year, "releasedOn": monitored[year],
                      "notices": [notices[key] for key in sorted(notices)], **values}
            observed.append(record)
            if record != before.get(year):
                candidates.append({**record, "source_url": archive_url(year),
                                   "action": "download" if year >= accepted_year else "observe"})
    plan = {"changed": bool(candidates), "acceptedYear": accepted_year, "latestYear": latest,
            "candidates": candidates, "observed": observed, "activeArchiveSha256": active["archiveSha256"]}
    return {**plan, "revision": revision_for(plan)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        with source_transport():
            print(json.dumps(check(), ensure_ascii=False, sort_keys=True))
    except (OSError, KeyError, TypeError, ValueError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


if __name__ == "__main__":
    main()
