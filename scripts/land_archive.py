"""Identity and validation for the two national land series kept in one release."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re

if __package__:
    from . import land_sources as sources
    from .land_sources import check
    from .release_assets import Blob, Target
else:
    import land_sources as sources
    from land_sources import check
    from release_assets import Blob, Target


ARCHIVE = Path("data/archive")
TITLES = {"L01": "地価公示", "L02": "都道府県地価調査"}
LAND = Target("BootGeekun/urban-ledger", 1487121305, 495034379,
              "816ea0de0b3b8f08933eec7a9d9db72d0e438e7f",
              "raw-land-price-surveys", "地価公示・都道府県地価調査", False, "public")
CC = "https://creativecommons.org/licenses/by/4.0/"
LEGACY = "https://nlftp.mlit.go.jp/ksj/other/agreement_02.html"
JST = timezone(timedelta(hours=9))


def read(root, relative):
    return json.loads(sources.safe_file(root, relative).read_bytes(), object_pairs_hook=sources.unique)


def grouping(root):
    groups = read(root, ARCHIVE / "groups.json")
    assigned = {}
    for tag, group in groups.items():
        check(re.fullmatch(r"raw-[a-z0-9-]+", tag) and group["title"] and group["sources"],
              "invalid archive group")
        for dataset in group["sources"]:
            check(re.fullmatch(r"[a-z0-9-]+", dataset) and dataset not in assigned,
                  "ambiguous source group")
            assigned[dataset] = tag
    check(groups[LAND.tag]["title"] == LAND.title and
          {k for k, tag in assigned.items() if tag == LAND.tag} == {sources.L01.name, sources.L02.name},
          "unexpected land group")
    return assigned


def blob(row):
    return Blob(row["sha256"], row["bytes"], ".zip")


def label(row):
    original = row["official"].rsplit("/", 1)[1]
    suffix = f"|r{row['revision']}" if row["revision"] > 1 else ""
    return f"{row['date'][:4]}/{TITLES[row['series']]}/{original}{suffix}"


def key(row):
    return row["series"], row["date"], row["sha256"]


def validate(row):
    # Verify even superseded paths, independent of the adopted manifests.
    series = row["series"]
    asof = date.fromisoformat(row["date"])
    path = Path(row["path"])
    if series == "L01":
        check(path.parent in (sources.L01, sources.L01 / "historical"), "unexpected L01 folder")
        entry = dict(year=asof.year, file=path.name, size_bytes=row["bytes"], sha256=row["sha256"],
                     valuation_date=row["date"], source_url=row["official"])
        base = path.parent
    else:
        check(series == "L02", "unexpected series")
        entry = dict(year=asof.year, file=path.name, archiveBytes=row["bytes"], archiveSha256=row["sha256"],
                     asOf=row["date"], archiveSource=row["official"])
        base = sources.L02
    check(sources.entry(series, entry, base)["path"] == row["path"], "unexpected archive path")
    check(row["license"] == (CC if asof.year >= {"L01": 2019, "L02": 2018}[series] else LEGACY),
          "annual license mismatch")
    reviewed = date.fromisoformat(row["reviewedOn"])
    check(asof <= reviewed <= datetime.now(JST).date(), "invalid review date")
    check(re.fullmatch(rf"https://nlftp\.mlit\.go\.jp/ksj/gml/datalist/KsjTmplt-{series}-20\d\d\.html",
                       row["catalog"]) and asof.year <= int(row["catalog"][-9:-5]) <= reviewed.year,
          "invalid source catalog")
    check(row["retrievedOn"] or row["verifiedAt"], "missing receipt")
    first = date.fromisoformat(row["retrievedOn"]) if row["retrievedOn"] else asof
    check(asof <= first <= reviewed, "invalid retrieval date")
    if row["verifiedAt"]:
        verified = datetime.fromisoformat(row["verifiedAt"])
        check(verified.tzinfo == timezone.utc and verified <= datetime.now(timezone.utc)
              and first <= verified.astimezone(JST).date() <= reviewed, "invalid verification date")


def index(root):
    grouping(root)
    records, names, ids, versions = {}, {}, set(), {}
    for series in TITLES:
        doc = read(root, ARCHIVE / f"{series}.json")
        check(doc["tag"] == LAND.tag and doc["releaseId"] == LAND.releaseId and doc["records"],
              "unexpected release pin")
        for row in doc["records"]:
            validate(row)
            item = key(row)
            period = item[:2]
            check(row["series"] == series and item not in records and type(row["revision"]) is int
                  and row["revision"] == versions.get(period, 0) + 1, "invalid storage revision")
            versions[period] = row["revision"]
            number = row["assetId"]
            check(type(number) is int and number > 0,
                  "missing or unexpected asset ID")
            data = blob(row)
            if data.name in names:
                check(names[data.name] == (data, number), "inconsistent duplicate")
            else:
                check(number not in ids, "duplicate asset ID")
                names[data.name] = (data, number)
                ids.add(number)
            records[item] = row
    return records


def adopted(records, item):
    pin = records.get(key(item))
    check(pin and all(pin[k] == item[k] for k in ("official", "path", "bytes")),
          f"unregistered archive: {item['path']}")
    return pin


def reject_reversion(root, series, year, sha):
    # Called during prepare, only when different from the current file. Retain
    # A and B, report the unexpected return, and do not label A as a third copy.
    from source_update_errors import StoredOriginalMatch
    key = (series, f"{year}-" + ("01-01" if series == "L01" else "07-01"), sha)
    old = index(root).get(key)
    if old:
        raise StoredOriginalMatch(
            f"{series} {year}: upstream returned to stored r{old['revision']} ({sha}). "
            "Check the publisher's notices and compare the intervening version."
        )
