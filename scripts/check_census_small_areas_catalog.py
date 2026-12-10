"""Compare the current 2025 Census table listing with the retained CSV index."""

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import re
from urllib.error import URLError
from urllib.parse import urlencode

from check_housing_starts_update import FILE_LIST, Listing, PAGE_SIZE, normalized, read_page, row_reference
from source_update_errors import ManualReview, source_transport, validate_source


TITLE = "男女別人口及び世帯数－町丁・字等"
QUERY = {"page": 1, "layout": "dataset", "toukei": "00200521", "tstat": "000001230925",
         "tclass1": "000001230926", "tclass2": "000001250569", "metadata": "1", "data": "0"}
AREA = re.compile(r"/([0-9]{2}):([^/]+)$")
CLASSIFICATION = normalized("令和7年国勢調査/集計結果（原数値）/小地域集計（主な内容：基本単位区別、町丁・字別人口など）")
JST = timezone(timedelta(hours=9))
REVISION_FIELDS = {"fileId": "catalog_file_id", "releaseCount": "catalog_release_count"}


def catalog_url(prefecture_name=None):
    phrase = f'"{TITLE}"'
    if prefecture_name:
        phrase += f' "{prefecture_name}"'
    return f"{FILE_LIST}?{urlencode({**QUERY, 'query': phrase})}"


def parse_catalog(html, expected, today):
    listing = Listing(html, file_type="CSV")
    if (listing.totals != [str(len(listing.articles))] or len(listing.articles) > PAGE_SIZE
            or (listing.pages and set(listing.pages) != {"1/1ページ"})):
        raise ManualReview("Expected one complete e-Stat small-area catalogue page")
    matches = defaultdict(list)
    issues = []
    for card in listing.articles:
        fields = card["fields"]
        area = AREA.search(fields[1]) if len(fields) >= 2 else None
        code, name = area.groups() if area else ("", "")
        try:
            if code not in expected:
                raise ValueError("unexpected or unreadable prefecture")
            if (len(fields) != 5 or fields[0] != "国勢調査" or fields[1][:area.start()] != CLASSIFICATION
                    or name != normalized(expected[code]["prefecture_name"]) or fields[2] != "調査年月2025年10月"
                    or fields[4] != "CSV" or card["labels"] != ["人口等基本集計に関する集計", "1-2", normalized(TITLE)]):
                raise ValueError("expected the original 2025 small-area Table 1-2 CSV")
            release = re.fullmatch(r"公開\(更新\)日(\d{4}-\d{2}-\d{2})", fields[3])
            if not release or not date(2026, 12, 1) <= date.fromisoformat(release[1]) <= today:
                raise ValueError("unexpected catalogue release or update date")
            reference = row_reference(card, QUERY, file_type="CSV")
        except (KeyError, TypeError, ValueError) as error:
            issues.append({"kind": "unverified_record", "prefectureCode": code or None, "prefectureName": name or None,
                           "detail": str(error)})
        else:
            matches[code].append({"publishedOrUpdated": release[1], **reference})
    return matches, issues


def compare_catalog(expected, matches, issues):
    changes = []
    references = {field: defaultdict(set) for field in ("statisticalTableId", "fileId")}
    for code, candidates in matches.items():
        for candidate in candidates:
            for field, locations in references.items():
                locations[candidate[field]].add(code)
    unverified = {issue["prefectureCode"] for issue in issues}
    for code, entry in sorted(expected.items()):
        region = {"prefectureCode": code, "prefectureName": entry["prefecture_name"]}
        candidates = sorted(matches.get(code, []), key=lambda row:
                            (row["statisticalTableId"], row["publishedOrUpdated"], row["fileId"], row["releaseCount"]))
        retained = {"statisticalTableId": entry["statistical_table_id"],
                    "publishedOrUpdated": entry["catalog_release_or_updated_date"],
                    **{field: entry[key] for field, key in REVISION_FIELDS.items() if key in entry}}
        source = {**region, "retained": retained, "listed": candidates}
        if not candidates:
            if code not in unverified:
                issues.append({**source, "kind": "missing"})
            continue
        if len(candidates) > 1:
            issues.append({**source, "kind": "multiple_records"})
            continue
        current, = candidates
        if len(references["statisticalTableId"][current["statisticalTableId"]]) > 1:
            issues.append({**source, "kind": "duplicate_id"})
            continue
        if len(references["fileId"][current["fileId"]]) > 1:
            issues.append({**source, "kind": "duplicate_file_id"})
            continue
        if current["publishedOrUpdated"] < retained["publishedOrUpdated"]:
            issues.append({**source, "kind": "date_reverted"})
            continue
        if code not in unverified:
            if any(field not in retained for field in REVISION_FIELDS):
                issues.append({**source, "kind": "unrecorded_revision"})
            if any(current[key] != value for key, value in retained.items()):
                changes.append(source)
    return changes, issues


def check_catalog(entries, scope="all", *, fetch=read_page, today=None):
    today = datetime.now(JST).date() if today is None else today
    expected = {entry["prefecture_code"]: entry for entry in entries if scope in ("all", entry["prefecture_code"])}
    url = catalog_url(None if scope == "all" else expected[scope]["prefecture_name"])
    with validate_source(URLError), source_transport():
        matches, issues = parse_catalog(fetch(1, url=url), expected, today)
    changes, issues = compare_catalog(expected, matches, issues)
    return {"scope": scope, "source": url, "checkedPrefectureCount": len(expected),
            "changed": bool(changes), "needsReview": bool(issues), "changes": changes, "issues": issues}
