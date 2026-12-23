"""Identify routine statistics updates after trusted public-data verification."""

from datetime import date, datetime
from functools import partial
import json
from math import isfinite
import re

from extract_retail_rent import NO_COVERAGE, PRICE, coverage_ranges, read_table
from publish_condo_transactions import archive_filename as transactions_filename
from publish_existing_home_sales_volume import ARCHIVE_KEYS, archive_filename as volume_filename
from publish_land_transaction_counts import check_edition as check_land_edition
from publish_property_assessments import MEASURES as LAND_MEASURES
import publish_property_tax_receipts as receipts
from publish_residential_condo_price_index import SERIES
from release_calendar import JST, publication_due
from observatory.catalog import FEEDS
from observatory.views import parts as observation_parts
from observatory.editions import revision_id, validate as validate_observations
from observatory.inputs import digest as observation_digest
from source_registry import REGIONAL_REINS, REINS_REPORTS
from source_update_pr import (
    LAND_COUNTS, REINS, REGIONAL_MARKETS, SHA, SOURCE_PATHS, TABLE_UPDATES, VOLUME, UpdateError, git, validate_paths,
)
from table_archive import blob, ledger, reconcile, validate_ledger
from table_sources import adopted


RENT = "retail-rent"
CONDO = "residential-condo-price-index"
RENT_RAW = "data/raw/rent/retail-prices/"
RENT_CSV = "data/derived/rent/retail-prices/monthly.csv"
DIGEST = re.compile(r"[0-9a-f]{64}")
RENT_CHANGE_LIMIT = 0.10
CONDO_CHANGE_LIMIT = 0.20
CONDO_SAMPLE_FACTOR = 2


class ManualReview(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise ManualReview(reason)


def read_json(revision, path):
    def distinct_members(pairs):
        value = dict(pairs)
        require(len(value) == len(pairs), "Duplicate statistics data fields")
        return value

    return json.loads(git("show", f"{revision}:{path}"), object_pairs_hook=distinct_members)


def stable_fields(before, after, variable):
    require(before.keys() == after.keys()
            and all(before[key] == after[key] for key in before.keys() - variable),
            "Statistics schema or source metadata changed")


def next_month(before, after):
    old = date.fromisoformat(before + "-01")
    new = date.fromisoformat(after + "-01")
    require((new.year - old.year) * 12 + new.month - old.month == 1,
            "Statistics period did not advance by exactly one month")


def check_value(before, after, limit):
    require(all(type(value) in (int, float) and isfinite(value) and value > 0 for value in (before, after)),
            "Missing or invalid monthly value")
    require(abs(after - before) <= before * limit, "Large monthly value change")


def modified_paths(*paths):
    return dict.fromkeys(paths, "M")


def table_changes(source, base, head, changes):
    """Translate verified receipt additions into the workbook paths the source policies expect."""
    path = ledger(source).as_posix()
    require(changes.get(path) == "M", "Missing table archive update")
    before, after = (read_json(commit, path) for commit in (base, head))
    validate_ledger(source, before["tag"], after)
    rows = after["records"]
    count = len(before["records"])

    # Python equality alone would accept e.g. 1 in place of a JSON true.
    def canonical(data):
        return json.dumps(data, sort_keys=True, allow_nan=False)

    require(0 < count < len(rows) and canonical(before) == canonical({**after, "records": rows[:count]}),
            "Table archive history or release metadata changed")
    # Multiple previously reviewed references can share a single attachment.
    # Every new path must introduce a distinct original and attachment.
    added = rows[count:]
    retained = {(row["assetId"], blob(row), row["sourceBytes"], row["sourceSha256"]) for row in rows[:count]}
    old_paths = {row["path"] for row in rows[:count]}
    require(len({row["path"] for row in added} - old_paths) == len(added)
            and all(len({row[key] for row in rows}) == len(retained) + len(added)
                    for key in ("assetId", "sha256", "sourceSha256")),
            "Reused table path, attachment or workbook")

    # A reviewed URL or date correction can leave the original receipt different
    # from the adopted metadata. Bind the old path, slot, size and digest.
    prior, current = (adopted(source, partial(read_json, revision)) for revision in (base, head))
    reconcile(source, before, prior)
    still_adopted = prior
    if source == CONDO:
        # Each price workbook carries the full series. Only the current one is
        # in the manifest. Earlier receipts remain in the immutable prefix above.
        require(len(prior) == len(added) == 1, "Expected exactly one new condominium workbook")
        still_adopted = {}
    require(len(current) == len(still_adopted) + len(added)
            and all(type(item["sourceBytes"]) is int for item in prior.values()),
            "Unexpected historical table coverage or size")

    storage = {"bytes", "sha256", "revision", "assetId", "verifiedAt"}
    incoming = {row["path"]: {k: v for k, v in row.items() if k not in storage} for row in added}
    require(canonical(still_adopted | incoming) == canonical(current), "Table archive differs from the adopted manifests")

    # Only the municipal land workbook gains monthly editions within a year.
    # check_land_counts verifies that the preceding edition and all months survive.
    require(source == LAND_COUNTS or all(row["revision"] == 1 for row in added),
            "Revised table edition requires review")
    require(list(incoming) == sorted(incoming), "Unexpected table archive order")
    result = {name: status for name, status in changes.items() if name != path}
    result.update(dict.fromkeys(incoming, "A"))
    return result


def rent_object(spec, kind):
    digest = spec["sha256"]
    require(DIGEST.fullmatch(digest) and spec["path"] == f"objects/{digest}.{kind}.json",
            "Unexpected rent archive object")
    return RENT_RAW + spec["path"]


def rent_timestamp(metadata):
    return max(datetime.fromisoformat(metadata[key]) for key in metadata.keys() & {"published_at", "updated_at"})


def check_rent(base, head, changes):
    pointer = RENT_RAW + "current.json"
    published = f"data/published/{RENT}/"
    current = published + "current.json"
    before, after = (read_json(commit, pointer) for commit in (base, head))
    old_meta, new_meta = (entry["source_metadata"] for entry in (before, after))
    old_month, month = old_meta["latest_month"], new_meta["latest_month"]
    next_month(old_month, month)
    stable_fields(before, after, {"retrieved_at", "previous_snapshot_id", "source_metadata",
                                  "model", "sources", "snapshot_id"})
    stable_fields(old_meta, new_meta, {"latest_month", "month_count", "revision", "published_at", "updated_at"})
    snapshot = after["snapshot_id"]
    stamp = rent_timestamp(new_meta)
    require(DIGEST.fullmatch(snapshot) and after["previous_snapshot_id"] == before["snapshot_id"]
            and stamp > rent_timestamp(old_meta) and new_meta["revision"] == f"{month}-{stamp:%Y%m%dT%H%M%S}JST",
            "Rent snapshot or official revision does not extend the retained release")

    old_table, = before["sources"]
    new_table, = after["sources"]
    stable_fields(old_table, new_table, {"path", "sha256", "bytes", "last_month", "month_count", "cell_count"})
    stable_fields(before["model"], after["model"], {"path", "sha256", "bytes"})
    old_path = rent_object(old_table, "table")
    new_path = rent_object(new_table, "table")
    old_payload, new_payload = (read_json(commit, path) for commit, path in ((base, old_path), (head, new_path)))
    require(old_payload.keys() == new_payload.keys(), "Rent table response schema changed")
    stable_fields(old_payload["requestData"], new_payload["requestData"], {"inputNumberOfRows", "rowItemList1"})
    old_data, new_data = (read_table(payload, before["stat_data_id"]) for payload in (old_payload, new_payload))
    require(list(old_data.areas.items()) == list(new_data.areas.items()), "Rent area roster or labels changed")
    require(new_data.rows.keys() == old_data.rows.keys() | {month}
            and all(new_data.rows[key] == cells for key, cells in old_data.rows.items()),
            "Rent history changed")

    old_release, new_release = (read_json(commit, current) for commit in (base, head))
    stable_fields(old_release, new_release, {"areas", "version", "sha256", "sourceFiles", "through"})
    require(old_release["through"] == old_month and new_release["through"] == month
            and old_release["areas"].keys() == new_release["areas"].keys() == old_data.areas.keys(),
            "Published rent area roster or period changed unexpectedly")

    expected = modified_paths(pointer, RENT_CSV, current)
    expected.update(dict.fromkeys((
        RENT_RAW + f"snapshots/{snapshot}.json", new_path, rent_object(after["model"], "model"),
    ), "A"))
    for (code, label), previous, value in zip(old_data.areas.items(), old_data.rows[old_month],
                                              new_data.rows[month], strict=True):
        ranges = coverage_ranges(label)
        if all(end < old_month for _, end in ranges):
            require(value in (*NO_COVERAGE, "***"), "Discontinued rent series has a new observation")
            continue
        require(any(start <= old_month <= month <= end for start, end in ranges)
                and PRICE.fullmatch(previous) and PRICE.fullmatch(value),
                "Missing or incomparable monthly rent observation")
        check_value(int(previous.replace(",", "")), int(value.replace(",", "")), RENT_CHANGE_LIMIT)
        expected[published + f"areas/{code}.json"] = "M"
    require(changes == expected, "Unexpected rent update files or archive edits")


def check_condo(base, head, changes):
    raw = f"data/raw/{CONDO}/"
    manifest = raw + "manifest.json"
    current = f"data/published/{CONDO}/current.json"
    before, after = (read_json(commit, current) for commit in (base, head))
    old_month, month = before["through"], after["through"]
    next_month(old_month, month)
    edition_fields = {"through", "releasedOn", "releaseSource", "archiveSource", "archiveBytes", "archiveSha256"}
    stable_fields(before, after, edition_fields | {"version", "series"})
    old_manifest, new_manifest = (read_json(commit, manifest) for commit in (base, head))
    stable_fields(old_manifest, new_manifest, edition_fields | {"file"})
    for entry, release in ((old_manifest, before), (new_manifest, after)):
        require(type(release["archiveBytes"]) is int and all(entry[k] == release[k] for k in edition_fields),
                "Condominium release differs from its adopted workbook")
    require(publication_due(after["releasedOn"]), "Future condominium publication date")
    require(date.fromisoformat(after["releasedOn"]) > date.fromisoformat(before["releasedOn"])
            and after["archiveSha256"] != before["archiveSha256"],
            "Condominium release or archive revision did not advance")
    archive = f"residential-{month}-{after['archiveSha256'][:12]}.xlsx"
    require(new_manifest["file"] == archive
            and changes == {**modified_paths(manifest, current), raw + archive: "A"},
            "Unexpected condominium update files or archive edits")

    old_series, new_series = before["series"], after["series"]
    require([series["code"] for series in old_series] == [series["code"] for series in new_series] == list(SERIES),
            "Condominium geographic series roster changed")
    for previous, updated in zip(old_series, new_series, strict=True):
        stable_fields(previous, updated, {"rows"})
        old_rows, new_rows = previous["rows"], updated["rows"]
        require(new_rows[:-1] == old_rows, "Condominium history changed")
        old_row, row = old_rows[-1], new_rows[-1]
        require(old_row["month"] == old_month and row["month"] == month,
                "Missing or incomparable monthly condominium observation")
        stable_fields(old_row, row, {"month", "index", "sampleCount"})
        check_value(old_row["index"], row["index"], CONDO_CHANGE_LIMIT)
        old_count, count = old_row["sampleCount"], row["sampleCount"]
        require(type(old_count) is int and type(count) is int and min(old_count, count) > 0,
                "Missing or invalid condominium sample count")
        require(max(old_count, count) <= CONDO_SAMPLE_FACTOR * min(old_count, count),
                "Large monthly condominium sample count change")


def check_count(before, after):
    require(type(before) is int and type(after) is int and min(before, after) > 0
            and max(before, after) <= 2 * min(before, after), "Unusual monthly count change")


def check_reins(source, base, head, changes):
    # The trusted verifier has already regenerated every area from the retained
    # tables. An overlap correction changes reportsByMonth, even outside Japan's total.
    raw, published = SOURCE_PATHS[source]
    manifest, current = raw + "manifest.json", published + "current.json"
    old, new = (read_json(commit, manifest) for commit in (base, head))
    month = new["through"]
    next_month(old["through"], month)
    stable_fields(old, new, {"through", "editions"})
    entry = new["editions"][-1]
    require(new["editions"][:-1] == old["editions"] and entry["month"] == month
            and date.fromisoformat(entry["releasedOn"]) > date.fromisoformat(old["editions"][-1]["releasedOn"]),
            "REINS report replaced or backfilled")
    before, after = (read_json(commit, current) for commit in (base, head))
    stable_fields(before, after, {"areas", "version", "through", "reports", "reportsByMonth"})
    digest = entry["pdfSha256"]
    report = {key: entry[key] for key in ("month", "url", "releasedOn")}
    require(before["through"] == old["through"] and after["through"] == month
            and after["reports"] == {**before["reports"], digest: report}
            and after["reportsByMonth"] == {**before["reportsByMonth"], month: digest},
            "REINS history changed")
    require(before["areas"].keys() == after["areas"].keys(), "REINS area roster changed")
    expected = modified_paths(manifest, current)
    expected[raw + entry["file"]] = "A"
    for code, area in after["areas"].items():
        stable_fields(before["areas"][code], area, {"sha256"})
        expected[published + area["path"]] = "M"
    if source == "reins-monthly":
        expected[published + month + ".json"] = "A"
    require(changes == expected, "Unexpected REINS update files or archive edits")
    old_rows, rows = (read_json(commit, published + "areas/00.json")["rows"] for commit in (base, head))
    require(rows[:-1] == old_rows and rows[-1]["month"] == month, "REINS national history changed")
    previous, added = rows[-2:]
    if source == "reins-monthly":
        for kind in ("existing_condominium", "existing_detached_house"):
            check_count(previous[kind]["contract_count"], added[kind]["contract_count"])
            check_value(previous[kind]["average_price_man_yen"], added[kind]["average_price_man_yen"], 0.20)
    else:
        for side in ("sale", "rent"):
            for kind in ("total", "condominium"):
                for key in ("new_registrations", "contract_reports", "month_end_registrations"):
                    check_count(previous[side][kind][key], added[side][kind][key])


def check_volume_series(before, after):
    stable_fields(before, after, {"rows"})
    old, rows = before["rows"], after["rows"]
    require([row["month"] for row in rows[:-1]] == [row["month"] for row in old],
            "Sales volume history has gaps or extra months")
    # Seasonal adjustment recalculates the full series on each publication.
    # Unadjusted sample counts may only move near the end of the series.
    for i, original in enumerate(old):
        for key, previous in original["values"].items():
            updated = rows[i]["values"][key]
            check_value(previous["seasonallyAdjustedIndex"], updated["seasonallyAdjustedIndex"], 0.10)
            if previous["sampleCount"] != updated["sampleCount"]:
                require(i >= len(old) - 3, "Earlier sales volume sample counts changed")
                check_value(previous["sampleCount"], updated["sampleCount"], 0.05)
    limit = 0.20 if before["name"] == "全国" else 0.50
    for key, current in rows[-1]["values"].items():
        previous = rows[-2]["values"][key]
        check_value(previous["seasonallyAdjustedIndex"], current["seasonallyAdjustedIndex"], limit)
        check_count(previous["sampleCount"], current["sampleCount"])


def check_transaction_series(before, after):
    stable_fields(before, after, {"rows"})
    old, rows = before["rows"], after["rows"]
    require(len(rows) == len(old) + 1, "Unexpected number of transaction months")
    for i, previous in enumerate(old):
        updated = rows[i]
        if previous == updated:
            continue
        require(i >= len(old) - 3, "Earlier transaction history changed")
        stable_fields(previous, updated, {"count", "areaSqm"})
        for key in ("count", "areaSqm"):
            check_value(previous[key], updated[key], 0.05)
    previous, current = rows[-2:]
    stable_fields(previous, current, {"month", "count", "areaSqm"})
    check_count(previous["count"], current["count"])
    check_value(previous["areaSqm"] / previous["count"], current["areaSqm"] / current["count"], 0.5)


def check_regional_market(source, base, head, changes):
    raw, published = SOURCE_PATHS[source]
    manifest, current = raw + "manifest.json", published + "current.json"
    old, new = (read_json(commit, manifest) for commit in (base, head))
    next_month(old["through"], new["through"])
    stable_fields(old, new, set(ARCHIVE_KEYS) | {"history"})
    filename = volume_filename if source == VOLUME else transactions_filename
    require(new["history"] == [*old["history"], {key: old[key] for key in ARCHIVE_KEYS}]
            and new["file"] == filename(new)
            and date.fromisoformat(new["releasedOn"]) > date.fromisoformat(old["releasedOn"]),
            "Unexpected monthly market archive changes")
    before, after = (read_json(commit, current) for commit in (base, head))
    stable_fields(before, after, set(ARCHIVE_KEYS) | {"version", "series"})
    require(before["through"] == old["through"] and after["through"] == new["through"]
            and len(before["series"]) == len(after["series"]) == 16, "Unexpected market period or regions")
    expected = modified_paths(manifest, current, published + "catalog.json")
    expected[raw + new["file"]] = "A"
    check_series = check_volume_series if source == VOLUME else check_transaction_series
    for previous, updated in zip(before["series"], after["series"], strict=True):
        require(updated["rows"][-1]["month"] == new["through"], "Missing monthly market observation")
        check_series(previous, updated)
        expected[published + f"areas/{updated['code']}.json"] = "M"
    require(changes == expected, "Unexpected monthly market files")


def check_land_counts(base, head, changes):
    # The verifier has regenerated all municipalities. Month hashes commit to
    # every original row, including nulls and duplicate names. The read-only job
    # fetches a fixed number of blobs, independent of the area count.
    raw, published = SOURCE_PATHS[LAND_COUNTS]
    manifest, current = raw + "manifest.json", published + "current.json"
    old, new = (read_json(commit, manifest) for commit in (base, head))
    before, after = (read_json(commit, current) for commit in (base, head))
    month = after["through"]
    next_month(before["through"], month)
    stable_fields(old, new, {"editions", "history"})
    stable_fields(before, after, {"through", "months", "sources", "archivedSources", "areas", "catalogs", "version"})
    prior, added = old["editions"][-1], new["editions"][-1]
    check_land_edition(added)
    january = month.endswith("-01")
    require(new["editions"][:-1] == (old["editions"] if january else old["editions"][:-1])
            and added["year"] == int(month[:4])
            and new["history"] == (old["history"] if january else [*old["history"], prior]),
            "Unexpected land workbook history")
    require(after["months"][:-1] == before["months"] and after["months"][-1]["month"] == month,
            "Municipal land transaction history changed")
    previous, latest = after["months"][-2:]
    check_value(previous["reportedAreas"], latest["reportedAreas"], 0.05)
    check_count(previous["totalCount"], latest["totalCount"])
    expected = modified_paths(manifest, current)
    expected[raw + added["file"]] = "A"
    require(before["areas"].keys() == after["areas"].keys()
            and before["catalogs"].keys() == after["catalogs"].keys(), "Municipal roster changed")
    for code, area in before["areas"].items():
        updated = after["areas"][code]
        if area["through"] != before["through"]:
            require(updated == area, "Historical municipality changed")
            continue
        stable_fields(area, updated, {"through", "sha256", "lastReportedMonth"})
        require(updated["through"] == month and updated["lastReportedMonth"] in (area["lastReportedMonth"], month),
                "Missing or invalid new municipal month")
        expected[published + area["path"]] = "M"
    for entry in after["catalogs"].values():
        expected[published + entry["path"]] = "M"
    require(changes == expected, "Unexpected municipal update files")


def check_annual_property(source, base, head, changes):
    """Allow a single new nationwide year after CI rebuilt every file from immutable inputs."""
    raw, published = SOURCE_PATHS[source]
    index = published + "current.json"
    before, after = (read_json(commit, index) for commit in (base, head))
    year = after["through"]
    appraisal = source == "appraisal-roads"
    variable = {"version", "areas", "sha256", "years", "through", "yearlyVerification"}
    stable_fields(before, after, variable | ({"reportYears"} if appraisal else set()))
    require(after["dataset"] == source and type(year) is int and year == before["through"] + 1
            and after["years"] == before["years"] + [year]
            and len(after["yearlyVerification"]) == len(after["years"])
            and after["yearlyVerification"][:-1] == before["yearlyVerification"],
            "Expected one new year with unchanged historical source records")
    codes = before["areas"].keys()
    require(codes == after["areas"].keys() == before["sha256"].keys() == after["sha256"].keys(),
            "Annual publication area roster changed")
    changed = [code for code in codes if before["sha256"][code] != after["sha256"][code]]
    require(changed, "No new annual measurements")
    expected = modified_paths(index, *(published + f"areas/{code}.json" for code in changed))
    previous, latest = after["yearlyVerification"][-2:]
    if appraisal:
        # A report normally quotes the previous year's road price. Publish the
        # report only with the L01 edition that accounts for every expected site.
        report = year + 1
        require(after["reportYears"] == before["reportYears"] + [report] and latest["reportYear"] == report,
                "Appraisal year differs from the price year")
        archive = read_json(base, "data/raw/land-prices/manifest.json")["archives"]
        require([item["point_count"] for item in archive if item["year"] == report] == [latest["siteCount"]]
                and latest["siteCount"] == sum(latest[k] for k in ("priced", "unlisted", "multiplier", "conflict")),
                "Appraisal site coverage differs from the accepted L01 edition")
        # Changes in coverage can be real. A large break deserves a source review.
        for key in ("siteCount", "priced"):
            require(0 < previous[key] and abs(latest[key] - previous[key]) <= 0.10 * previous[key],
                    "Appraisal coverage changed by more than 10%")
        expected[f"{raw}{report}/manifest.json"] = "A"
        expected.update({f"{raw}{report}/{pref:02d}.json.gz": "A" for pref in range(1, 48)})
    else:
        manifest = raw + "manifest.json"
        old, new = (read_json(commit, manifest) for commit in (base, head))
        stable_fields(old, new, {"sources"})
        entry = new["sources"][-1]
        require(new["sources"][:-1] == old["sources"] and entry["year"] == latest["year"] == year
                and previous["areaCount"] == latest["areaCount"] == len(changed),
                "Annual municipal history or coverage changed")
        expected[manifest] = "M"
        if source == "property-assessments":
            require(latest["buildings"]["areaCount"] == latest["areaCount"]
                    and latest["zeroAreaCount"] == previous["zeroAreaCount"]
                    and latest["missingCount"] == dict.fromkeys(LAND_MEASURES, 0),
                    "Missing or changed land and building coverage")
            for field, document, table in ((latest, entry, "2"), (latest["buildings"], entry["buildings"], "22")):
                name = f"{year}-table-{table}.xlsx"
                require(document["year"] == year and document["tableNumber"] == table
                        and document["archive"] == name and field["archiveSha256"] == document["archiveSha256"],
                        "Unexpected assessment workbook")
                expected[raw + name] = "A"
            evidence = entry["buildings"].get("nationalVerification")
            if evidence is not None:
                name = f"{year}-table-22-national.xlsx"
                require(evidence["year"] == year and evidence["tableNumber"] == "22-national"
                        and evidence["archive"] == name and latest["buildings"]["nationalVerification"] == evidence,
                        "Unexpected national assessment workbook")
                expected[raw + name] = "A"
        else:
            require(all(previous[k] == latest[k] for k in ("municipalityCount", "nonApplicableWardCount"))
                    and latest["parts"] == entry["parts"] and latest.get("forms") == entry.get("forms")
                    and len(entry.get("forms", [])) == 2, "Receipt tables or coverage changed")
            parts = [(part["tableNumber"], part["part"], part["format"], part["archive"]) for part in entry["parts"]]
            forms = [(form["tableNumber"], form["archive"]) for form in entry["forms"]]
            require(parts == [(t, p, "xlsx", receipts.source_name(year, t, p, True)) for t, p in receipts.SOURCE_PARTS]
                    and forms == [(t, receipts.form_name(year, t)) for t in receipts.SOURCE_FORMS],
                    "Review the municipal or Tokyo table format")
            for item in entry["parts"] + entry["forms"]:
                expected[raw + item["archive"]] = "A"
    require(changes == expected, "Unexpected annual files or replaced archives")


def check_regional_reins(source, base, head, changes):
    # The trusted verification has already reproduced every published file. Compare
    # just the overlapping source tables, not hundreds of separate GitHub fetches.
    raw, published = SOURCE_PATHS[source]
    manifest, current = raw + "manifest.json", published + "current.json"
    old, new = (read_json(commit, manifest) for commit in (base, head))
    before, after = (read_json(commit, current) for commit in (base, head))
    stable_fields(old, new, {"reports"})
    stable_fields(before, after, {"version", "through", "areas"})
    require(new["reports"][:len(old["reports"])] == old["reports"], "Regional report history changed")
    additions = new["reports"][len(old["reports"]):]
    month = after["through"]
    annual = source == "reins-kinki-stations"
    if annual:
        require(int(month) == int(before["through"]) + 1, "Expected the next station year")
    else:
        next_month(before["through"], month)
    expected = modified_paths(manifest, current)
    prior = {entry["id"]: entry for entry in old["reports"] if entry["through"] == before["through"]}
    require(len(additions) == len(prior) > 0 and all(e["through"] == month for e in additions),
            "Regional reports did not advance together")
    require(before["areas"].keys() == after["areas"].keys(), "Regional market roster changed")
    for code, area in after["areas"].items():
        prev = before["areas"][code]
        stable_fields(prev, area, {"sha256", "through", "stations"} if annual else {"sha256", "through"})
        if prev != area:
            require(area["through"] == month, "Unexpected revised region")
            expected[published + area["path"]] = "M"

    def table(rev, item):
        return read_json(rev, raw + "tables/" + item["sha256"] + ".json")["rows"]

    for entry in additions:
        expected[raw + "tables/" + entry["sha256"] + ".json"] = "A"
        if source == "reins-chubu":
            previous = prior[entry["id"]]
        elif source == "reins-east":
            previous = prior[entry["id"].split(":")[0] + ":" + before["through"]]
        else:
            previous, = prior.values()
        last, incoming = table(base, previous), table(head, entry)
        if annual:
            require(all(r[5] == month for r in incoming) and 0.75 * len(last) <= len(incoming) <= 1.25 * len(last),
                    "Large change in station coverage")
        else:
            oldest = min(r[5] for r in last)
            require([r for r in last if r[5] != oldest] == [r for r in incoming if r[5] != month],
                    "Regional market overlap changed")
            previous_keys = {tuple(r[:5]) for r in last if r[5] == before["through"]}
            require(previous_keys == {tuple(r[:5]) for r in incoming if r[5] == month} and previous_keys,
                    "Unexpected regional series")
        for kind in {row[3] for row in last}:
            for index in (6, 7):
                def total(rows, period):
                    return sum(row[index] or 0 for row in rows if row[5] == period and row[3] == kind)
                check_value(total(last, before["through"]), total(incoming, month), 0.65)
    require(changes == expected, "Unexpected regional REINS files")


def check_reins_reports(source, base, head, changes):
    """Approve only a single step per independently published report."""
    raw, published = SOURCE_PATHS[source]
    path, current = raw + "manifest.json", published + "current.json"
    old, new = (read_json(rev, path) for rev in (base, head))
    before, after = (read_json(rev, current) for rev in (base, head))
    stable_fields(old, new, {"reports"})
    stable_fields(before, after, {"version", "reports", "collectedEditions", "readyRows", "heldRows"})
    require(new["reports"][:len(old["reports"])] == old["reports"], "Report history changed")
    added = new["reports"][len(old["reports"]):]
    require(added and len({item["slot"] for item in added}) == len(added)
            and before["reports"].keys() == after["reports"].keys(), "Report roster changed")
    expected = modified_paths(path, current)
    changed = {slot for slot, info in after["reports"].items() if before["reports"][slot] != info}
    require(changed == {item["slot"] for item in added}, "Report changes differ from new editions")
    for entry in added:
        slot = entry["slot"]
        prior, latest = before["reports"][slot], after["reports"][slot]
        stable_fields(prior, latest, {"sha256", "tableSha256", "period", "series"})
        require(all(latest[k] == entry[k] for k in ("period", "slot", "sha256", "tableSha256"))
                and DIGEST.fullmatch(entry["sha256"]), "Report identity changed")
        a, b = prior["period"], latest["period"]
        if prior["basis"] in ("year", "fiscalYear"):
            require(int(b) == int(a)+1, "Revised or skipped REINS year")
        elif prior["basis"] == "quarterEnding":
            require((int(b[:4])-int(a[:4]))*12 + int(b[5:])-int(a[5:]) == 3, "Revised or skipped REINS quarter")
        else:
            next_month(a, b)
        for previous, incoming in zip(prior["series"], latest["series"], strict=True):
            # Structural or hold-status changes always require review. The
            # set of locations reporting a sale may vary between yearbooks.
            variable = {"populatedRows"}
            if previous["name"] in ("stationSales", "municipalitySales") or previous["name"].startswith(
                    "municipalitySales") or previous["name"] == "costsByConstructionYear":
                variable.add("rows")
            stable_fields(previous, incoming, variable)
            check_value(previous["rows"], incoming["rows"], 0.25)
            if previous.get("populatedRows"):
                check_value(previous["populatedRows"], incoming["populatedRows"], 0.50)
        expected[raw + "tables/" + entry["sha256"] + ".json"] = "A"
    require(changes == expected, "Unexpected REINS report files")


def check_recurring_rows(source, old, current):
    """Permit ordinary consecutive observations only. Calendar rollover can change the cohort."""
    def month(s):
        return int(s[:4])*12+int(s[5:7])

    def stable(a,b):
        return abs(b-a)<=max(1,a*0.1) and (a==0)==(b==0)

    def ordinary(a,b):
        return (not a or b>0) and (max(a,b)<30 or 0.5*a<=b<=2*a)

    require(month(current["through"])-month(old["through"])==1, "Check skipped or corrected month")
    if source=="kobe-arrivals":
        past = [r for r in current["rows"] if r["period"]!=current["through"]]
        require(old["rows"]==past, "Check year rollover and past arrival revisions")
        left = [r for r in old["rows"] if r["period"]==old["through"]]
        right = [r for r in current["rows"] if r["period"]==current["through"]]
        require(len(left)==len(right)==10, "Check Kobe district coverage")
        for a,b in zip(left,right,strict=True):
            require(a["area"]==b["area"] and all(ordinary(a[k],b[k]) for k in
                    ("arrivals","under15","age20To39","over64")), "Check changes in monthly arrivals")
        return
    require(len(old["rows"])==len(current["rows"]),"Changed nursery coverage")
    for a,b in zip(old["rows"],current["rows"],strict=True):
        require((a["area"],a["key"])==(b["area"],b["key"]),"Changed nursery geography or ages")
        if source=="yokohama-nursery-cohort":
            require(a["age"]==b["age"] and stable(a["matched"],b["matched"]) and
                    all(ordinary(i,j) for i,j in zip(a["fullWithQueue"],b["fullWithQueue"],strict=True)),
                    "Review the month and its matched facilities")
        else:
            require(a["url"]==b["url"] and a["name"]==b["name"] and stable(a["facilities"],b["facilities"]),
                    "Different ward list, URL or facility coverage")
            for prior, new in zip(a["classes"], b["classes"], strict=True):
                require(stable(prior[0], new[0]), "Review the number of reporting facilities")
                require(all(ordinary_local_change(x, y) for x, y in zip(prior[1:], new[1:], strict=True)),
                        "Review vacancy changes in one ward and age group")
            totals = [sum(cell[2] or 0 for cell in row["classes"]) for row in (a, b)]
            require(ordinary_local_change(*totals), "Review vacancy changes across one ward")
    if source.startswith("osaka-nursery-"):
        for age in range(6):
            for metric in (1,2):
                def total(payload):
                    # None has already been distinguished from zero via the per-ward denominators.
                    return sum(r["classes"][age][metric] for r in payload["rows"] if r["classes"][age][0])
                require(ordinary(total(old),total(current)), "Review unusual movement in vacancy figures")


def ordinary_local_change(before, after):
    """A small group can empty; a change of coverage must not masquerade as zero."""
    if before is None or after is None:
        return before is after
    return max(before, after) < 30 or 0.5 * before <= after <= 2 * before


def check_single_period(source, old, current):
    """A new headline date cannot renew stale wards or disguise a change of basis."""
    months = {"fukuoka-district-population": 3, "nagoya-childcare-capacity": 3,
              "sapporo-ward-population": 12}.get(source, 1)
    left, right = old["through"], current["through"]
    elapsed = (int(right[:4]) - int(left[:4])) * 12 + int(right[5:7]) - int(left[5:7])
    require(len(left) == len(right) and elapsed == months, "Review skipped or corrected period")
    for facts in (old, current):
        require(all(r["period"] == facts["through"] for r in facts["rows"]),
                "Review a partial period rollover")
        if source == "sakai-childcare":
            stamps = {r["observedOn"] for r in facts["rows"]}
            require(len(stamps) == 1, "Review mixed vacancy observation dates")
            next_month(stamps.pop()[:7], facts["through"][:7])


def check_observations(source, base, head, changes):
    """Permit only append-only updates with stable meanings and observation units."""
    raw, public = SOURCE_PATHS[source]
    manifest = raw+"manifest.json"
    index = public+"current.json"
    before, after = (read_json(ref, manifest) for ref in (base,head))
    old, current = (read_json(ref, index) for ref in (base,head))
    feed = FEEDS[source]
    validate_observations(source, old)
    validate_observations(source, current)
    entry = after["history"][after["current"]]
    require(after["current"] not in before["history"] and after["current"]==entry["revision"]
            and after["current"]==revision_id(source, before["current"],observation_digest(current),entry["listing"])
            and after["count"]==entry["count"]==len(current["rows"])
            and current["through"]==after["through"]==entry["through"]
            and after["factsSha256"]==entry["factsSha256"] and after["listing"]==entry["listing"]
            and before["factsSha256"]==observation_digest(old), "Inconsistent observation state")
    expected = modified_paths(manifest,index)
    previous_parts=observation_parts(old)
    next_parts=observation_parts(current)
    require(previous_parts.keys()==next_parts.keys(),"Review changes in area coverage")
    for key,contents in next_parts.items():
        if previous_parts[key]!=contents:
            expected[public+key]="M"
    if not feed.archive:
        require(set(after["history"])=={after["current"]},"Untracked prior observation edition")
    if feed.archive:
        path = raw+"objects/"+after["current"]+".json"
        expected[path] = "A"
        require(after["history"]=={**before["history"],after["current"]:entry}
                and read_json(head,path)==current,"Historical observation edits require review")
    require(changes==expected and entry["previous"]==before["current"]
            and observation_digest(current)==after["factsSha256"], "Unexpected observation lineage")
    stable_fields(old,current,{"rows","through"})
    if feed.kind == "discovery":
        # Press notices never become accepted projects under this policy.
        previous = {r["key"]:r for r in old["rows"]}
        latest = {r["key"]:r for r in current["rows"]}
        require(previous.items() <= latest.items() and 0<len(latest)-len(previous)<=20,
                "Corrections, year rollovers and large news imports need review")
        recorded = datetime.fromisoformat(entry["capturedAt"])
        require(recorded.utcoffset() is not None, "Missing observation time zone")
        today = recorded.astimezone(JST).date().isoformat()
        require(all(len(latest[key]["period"]) == 10 and latest[key]["period"] <= today
                    and "review" in latest[key] for key in latest.keys() - previous.keys()),
                "Review a future publication date or incomplete announcement checks")
        return
    if source=="osaka-retail-filings":
        require(all(r in current["rows"] for r in old["rows"]) and 0<len(current["rows"])-len(old["rows"])<=20,
                "Check amended filings or a new year")
        return
    if source in ("osaka-nursery-tables","osaka-nursery-attachments","yokohama-nursery-cohort","kobe-arrivals"):
        return check_recurring_rows(source,old,current)
    require(source in ("sakai-childcare","yokohama-childcare","meguro-childcare","fukuoka-district-population",
                     "nagoya-childcare-capacity","saitama-town-population","sapporo-ward-population",
                     "osaka-childcare-guides","kyoto-moves","kawasaki-demography"),
            "New editions of structural datasets require review")
    check_single_period(source, old, current)
    require(len(old["rows"])==len(current["rows"]), "Changed coverage")
    for a,b in zip(old["rows"],current["rows"],strict=True):
        require(a.keys()==b.keys() and (a["area"],a["key"])==(b["area"],b["key"]),
                "Changed measurement fields or identities")
        for field in a.keys() & {"name","url"}:
            require(a[field]==b[field],"Changed area label or destination")
        if source == "kawasaki-demography":
            # A percentage against a small signed balance is meaningless. Check each
            # ward as well as the city so opposite errors cannot cancel each other.
            scale = a["births"] + a["deaths"] + abs(a["social"])
            require(abs(b["social"] - a["social"]) <= max(30, 2 * scale),
                    "Review an unusual migration balance")
        for field in a.keys() & {"fromAbroad", "toAbroad", "births", "deaths", "under15", "over64",
                                 "fromOtherMunicipalities", "toOtherMunicipalities", "places",
                                 "withVacancy", "fullWithQueue"}:
            require(ordinary_local_change(a[field], b[field]),
                    "Inspect a large movement or coverage change in one local group")
        for field in a.keys() & {"listed","vacancyReported","matched","facilities","capacity","total","households"}:
            require(type(a[field]) is int and type(b[field]) is int
                    and abs(b[field]-a[field])<=max(1,a[field]*0.1),"Check changed denominator or scope")
    for field in {"places","withVacancy","fullWithQueue","births","deaths","fromOtherMunicipalities",
                  "toOtherMunicipalities","fromAbroad","toAbroad","over64","under15"} & current["rows"][0].keys():
        a=sum(r[field] or 0 for r in old["rows"])
        b=sum(r[field] or 0 for r in current["rows"])
        require((not a or b) and (max(a,b)<30 or 0.5*a<=b<=2*a),"Inspect a large movement or new zero")


def check_statistics(source: str, base: str, head: str) -> None:
    """Raise ValueError with a review reason when the verified update is outside policy."""
    checks = {**{name:partial(check_observations,name) for name in FEEDS},
              RENT: check_rent, CONDO: check_condo, LAND_COUNTS: check_land_counts,
              **{name: partial(check_annual_property, name)
                 for name in ("property-assessments", "property-tax-receipts", "appraisal-roads")},
              **{name: partial(check_regional_market, name) for name in REGIONAL_MARKETS},
              **{name: partial(check_reins_reports, name) for name in REINS_REPORTS},
              **{name: partial(check_regional_reins, name) for name in REGIONAL_REINS},
              **{name: partial(check_reins, name) for name in REINS}}
    require(isinstance(source, str) and source in checks, "Statistics source requires manual review")
    require(all(isinstance(commit, str) and SHA.fullmatch(commit) for commit in (base, head)),
            "Invalid statistics comparison revision")
    try:
        paths = validate_paths(source, base, head, allow_receipt=True)
        fields = git("diff-tree", "--name-status", "--no-commit-id", "--no-renames", "-r", "-z",
                     base, head).removesuffix(b"\0").decode().split("\0")
        changes = dict(zip(fields[1::2], fields[::2], strict=True))
        require(changes.keys() == set(paths), "Unexpected statistics update files")
        if source in TABLE_UPDATES:
            changes = table_changes(source, base, head, changes)
        checks[source](base, head, changes)
    except ManualReview:
        raise
    except UpdateError:
        raise ValueError("Unexpected statistics update paths, file modes or unreadable data") from None
    except (AssertionError, AttributeError, IndexError, KeyError, OSError, OverflowError,
            RecursionError, TypeError, ValueError):
        raise ValueError("Unexpected or unreadable statistics data") from None
