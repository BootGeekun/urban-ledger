"""Find new or corrected national resident registry totals in a single e-Stat listing."""

import argparse
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import re
from urllib.parse import urlencode

from check_housing_starts_update import Listing, PAGE_SIZE, read_page, row_reference
from publish_resident_registry import DATA, DATASET, ESTAT
from publish_retail_rent import json_bytes
from source_update_errors import ManualReview, TRANSPORT_ERRORS, fail, source_transport, validate_source


RAW = DATA / "raw" / DATASET
OBSERVATION = "listing-observation.json"
FIRST_YEAR = 2014
JST = timezone(timedelta(hours=9))
SURVEY = "住民基本台帳に基づく人口、人口動態及び世帯数調査"
TITLE = "【総計】市区町村別人口、人口動態及び世帯数"
QUERY = {"cycle": "7", "toukei": "00200241", "tstat": "000001039591",
         "tclass1": "000001039601", "tclass2val": "0"}
def listing_url(title):
    return ESTAT + "files?" + urlencode({"page": 1, "layout": "dataset", "metadata": "1", "data": "0",
                                        **QUERY, "query": f'"{title}"'})


LISTING_URL = listing_url(TITLE)


def parse_listing(html, *, title=TITLE, table="03", today=None):
    today = datetime.now(JST).date() if today is None else today
    listing = Listing(html)
    if (len(listing.totals) != 1 or not re.fullmatch(r"[1-9][0-9]*", listing.totals[0])
            or int(listing.totals[0]) != len(listing.articles) or len(listing.articles) > PAGE_SIZE
            or (listing.pages and set(listing.pages) != {"1/1ページ"})):
        raise ManualReview("Expected one complete e-Stat resident registry listing")
    observed = {}
    identifiers = set()
    for card in listing.articles:
        labels, fields = card["labels"], card["fields"]
        if (len(fields) != 5 or fields[:2] != [SURVEY, f"{SURVEY}/調査の結果"]
                or not fields[3].startswith("公開(更新)日") or fields[4] != "EXCEL"
                or not (period := re.fullmatch(r"調査年月([0-9]{4})年", fields[2]))):
            raise ManualReview("Unexpected resident registry e-Stat table metadata")
        year = int(period[1])
        if labels != [f"{year % 100:02d}-{table}", title]:
            raise ManualReview(f"{year}: expected the nationwide all-residents municipality table")
        updated = date.fromisoformat(fields[3].removeprefix("公開(更新)日"))
        if updated < date(year, 1, 1) or updated > today:
            raise ManualReview(f"{year}: implausible e-Stat release date")
        reference = row_reference(card, QUERY)
        identifier = reference["statisticalTableId"]
        if year in observed or identifier in identifiers:
            raise ManualReview(f"{year}: duplicate resident registry publication record")
        identifiers.add(identifier)
        observed[year] = {"year": year, "publishedOrUpdated": updated.isoformat(), **reference}
    return {year: record for year, record in observed.items() if year >= FIRST_YEAR}


def from_listing(*, title=TITLE, table="03"):
    with source_transport(), validate_source():
        return parse_listing(read_page(1, url=listing_url(title)), title=title, table=table)


def revision_for(plan):
    return sha256(json_bytes({key: value for key, value in plan.items() if key != "revision"})).hexdigest()


def compare(manifest, baseline, observed, *, dataset=DATASET, url=LISTING_URL):
    label = dataset.replace("-", " ")
    retained = manifest["files"]
    years = set(range(FIRST_YEAR, manifest["through"] + 1))
    before = {row["year"]: row for row in baseline["files"]}
    by_date = {entry["reference_date"]: entry for entry in retained}
    if (manifest["dataset"] != dataset or not years or manifest["from"] != FIRST_YEAR
            or len(before) != len(baseline["files"]) or set(before) != years
            or len(retained) != len(years) or set(by_date) != {f"{year}-01-01" for year in years}
            or baseline["source"] != url):
        raise ValueError(f"The retained {label} catalogue baseline is inconsistent")
    for year, row in before.items():
        entry = by_date[f"{year}-01-01"]
        if (row["statisticalTableId"] != entry["statistical_table_id"]
                or row["publishedOrUpdated"] != entry["catalog_release_or_updated_date"]):
            raise ValueError(f"{year}: the observed revision does not identify the retained workbook")
    missing = sorted(years - observed.keys())
    unknown = sorted(observed.keys() - years - {manifest["through"] + 1})
    if missing or unknown:
        raise ManualReview(f"{label.capitalize()} timeline requires review: missing {missing}, unsupported {unknown}")
    for year, old in before.items():
        current = observed[year]
        previous_date = old["publishedOrUpdated"]
        current_date = current["publishedOrUpdated"]
        replacement = current["statisticalTableId"] != old["statisticalTableId"] and current_date > previous_date
        if current_date < previous_date or (current["releaseCount"] < old["releaseCount"] and not replacement):
            raise ManualReview(f"{year}: {label} listing appears to revert a reviewed revision")
    candidates = [record for year, record in sorted(observed.items()) if record != before.get(year)]
    plan = {"changed": bool(candidates), "candidates": candidates, "retainedThrough": manifest["through"],
            "observation": {"source": url, "files": [record for _, record in sorted(observed.items())]}}
    return {**plan, "revision": revision_for(plan)}


def check(raw=RAW, *, observe=from_listing):
    manifest = json.loads((raw / "manifest.json").read_bytes())
    baseline = json.loads((raw / OBSERVATION).read_bytes())
    return compare(manifest, baseline, observe())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        print(json.dumps(check(), ensure_ascii=False, sort_keys=True))
    except (OSError, KeyError, TypeError, ValueError, *TRANSPORT_ERRORS) as error:
        fail(parser, error)


if __name__ == "__main__":
    main()
