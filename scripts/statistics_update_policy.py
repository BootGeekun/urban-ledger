"""Identify routine statistics updates after trusted public-data verification."""

from datetime import date, datetime
import json
from math import isfinite
import re

from extract_retail_rent import NO_COVERAGE, PRICE, coverage_ranges, read_table
from publish_residential_condo_price_index import SERIES
from source_update_pr import SHA, UpdateError, git, validate_paths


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


def check_statistics(source: str, base: str, head: str) -> None:
    """Raise ValueError with a review reason when the verified update is outside policy."""
    checks = {RENT: check_rent, CONDO: check_condo}
    require(isinstance(source, str) and source in checks, "Statistics source requires manual review")
    require(all(isinstance(commit, str) and SHA.fullmatch(commit) for commit in (base, head)),
            "Invalid statistics comparison revision")
    try:
        paths = validate_paths(source, base, head)
        fields = git("diff-tree", "--name-status", "--no-commit-id", "--no-renames", "-r", "-z",
                     base, head).removesuffix(b"\0").decode().split("\0")
        changes = dict(zip(fields[1::2], fields[::2], strict=True))
        require(changes.keys() == set(paths), "Unexpected statistics update files")
        checks[source](base, head, changes)
    except ManualReview:
        raise
    except UpdateError:
        raise ValueError("Unexpected statistics update paths, file modes or unreadable data") from None
    except (AssertionError, AttributeError, IndexError, KeyError, OSError, OverflowError,
            RecursionError, TypeError, ValueError):
        raise ValueError("Unexpected or unreadable statistics data") from None
