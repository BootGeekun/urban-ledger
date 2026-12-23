"""S12 editions in the shared Release store. The file code denotes the *next* fiscal year."""
from __future__ import annotations

from datetime import date
from hashlib import sha256
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from land_sources import check, digest
from release_calendar import publication_due
from source_update_errors import ManualReview, RetrySource, StoredOriginalMatch, source_transport


SOURCE = "station-passengers"
RAW = Path("data/raw") / SOURCE
MANIFEST = RAW / "manifest.json"
OBSERVATION = RAW / "source-observation.json"
TERMS = "https://nlftp.mlit.go.jp/ksj/other/agreement_01.html"


def valid_origin(url):
    return isinstance(url, str) and bool(re.fullmatch(
        r"https://nlftp\.mlit\.go\.jp/ksj/gml/data/S12/(S12-[0-9]{2})/\1_GML\.zip", url))


def validate(row):
    from check_station_passengers_update import FIRST_YEAR, MAX_DOWNLOAD, archive_url, stem

    period = row["period"]
    check(re.fullmatch(r"20[0-9]{2}", period) and int(period) >= FIRST_YEAR, "invalid S12 fiscal year")
    year = int(period)
    name = stem(year) + "_GML.zip"
    check(row["part"] == "" and row["name"] == name and row["originalName"] is True
          and row["url"] == archive_url(year) and row["path"] == str(RAW / name),
          "unexpected S12 nationwide archive")
    check(type(row["sourceBytes"]) is int and 0 < row["sourceBytes"] <= MAX_DOWNLOAD
          and re.fullmatch(r"[0-9a-f]{64}", row["sourceSha256"]), "invalid S12 size or SHA-256")
    released = date.fromisoformat(row["notice"]["date"])
    check(released.year > year and publication_due(row["notice"]["date"])
          and row["notice"] == {"field": "releasedOn", "date": released.isoformat()},
          "invalid S12 release date")


def _item(manifest):
    from check_station_passengers_update import NEWS, SPECIFICATION, catalog_url
    from publish_station_passengers import LICENSE, YEARS

    years = manifest["years"]
    year = years[-1]
    check(type(year) is int and YEARS[-1] <= year < 2100 and all(type(y) is int for y in years)
          and years == list(range(YEARS[0], year + 1)), "unexpected S12 reporting years")
    check(manifest["dataset"] == SOURCE and manifest["source"] == catalog_url(year)
          and manifest["license"] == LICENSE and manifest["terms"] == TERMS
          and manifest["specification"] == SPECIFICATION and manifest["releaseNotice"] == NEWS,
          "unexpected S12 source, specification or terms")
    item = dict(period=str(year), part="", name=manifest["archive"], originalName=True,
                path=str(RAW / manifest["archive"]), url=manifest["archiveSource"], retrieved=None,
                notice={"field": "releasedOn", "date": manifest["releasedOn"]},
                sourceSha256=manifest["archiveSha256"], sourceBytes=manifest["archiveBytes"])
    validate(item)
    return item


def adopted(read):
    item = _item(read(MANIFEST))
    return {item["path"]: item}


def reconcile(doc, items):
    current, = items.values()
    matches = [row for row in doc["records"] if row["sourceSha256"] == current["sourceSha256"]]
    check(list(items) == [current["path"]] and len(matches) == 1
          and all(matches[0][k] == value for k, value in current.items()), "missing or unrelated S12 receipt")


def _revision(item):
    return RAW / "revisions" / item["period"] / item["sourceSha256"]


def placements(root, doc, items):
    """Only a retained manifest permits restoring an older edition as a build input."""
    from table_archive import local_reader

    read = local_reader(root)
    reconcile(doc, items)
    current, = items.values()
    retained = {}
    for path in sorted((root / RAW / "revisions").glob("*/*/manifest.json")):
        prior = _item(read(path.relative_to(root)))
        folder = _revision(prior)
        check(path.parent == root / folder and prior["sourceSha256"] != current["sourceSha256"],
              "incorrect retained S12 manifest")
        reconcile(doc, {prior["path"]: prior})
        retained[prior["sourceSha256"]] = str(folder / prior["name"])
    paths = set()
    for index, row in enumerate(doc["records"], 1):
        validate(row)
        path = row["path"]
        if row["sourceSha256"] != current["sourceSha256"]:
            path = retained.get(row["sourceSha256"], f"archive-only/{SOURCE}/{index}/{row['name']}")
        check(path not in paths, "conflicting S12 restore paths")
        paths.add(path)
        yield row | {"path": path}


def changes(root, tree, paths, git, doc):
    """A correction and the next annual file may arrive together. Preserve the intermediate edition."""
    from publish_retail_rent import json_bytes
    from table_archive import local_reader
    from table_proposal import reader

    read, proposed = local_reader(root), reader(tree, git)
    before = read(MANIFEST)
    after = proposed(MANIFEST)

    def edition(manifest):
        # The collector updates the edition and coverage, never the approved stations or methodology.
        check(manifest.keys() == before.keys() and all(json_bytes(manifest[key]) == json_bytes(before[key])
              for key in ("unit", "publisher", "methods", "stations")), "S12 source or station selection changed")
        return _item(manifest)

    prior, current = _item(before), edition(after)
    reconcile(doc, {prior["path"]: prior})
    year, latest = int(prior["period"]), int(current["period"])
    check(latest in (year, year + 1), "unexpected S12 year transition")
    raw = {p for p in paths if p.startswith("data/raw/") or p.lower().endswith(".zip")}
    expected = {str(OBSERVATION)}
    originals, additions = {}, []
    if current["sourceSha256"] != prior["sourceSha256"]:
        retained = _revision(prior)
        saved = str(retained / "manifest.json")
        expected.update((str(MANIFEST), saved))
        check(saved in raw and json_bytes(proposed(saved)) == json_bytes(before),
              "missing or changed previous S12 manifest")
        originals[str(retained / prior["name"])] = prior
        other = [p for p in raw - expected if p.endswith("/manifest.json")]
        if other:
            check(len(other) == 1 and latest == year + 1, "unexpected intermediate S12 revision")
            middle = edition(proposed(other[0]))
            check(middle["period"] == prior["period"] and other[0] == str(_revision(middle) / "manifest.json"),
                  "incorrect intermediate S12 manifest")
            expected.add(other[0])
            originals[str(_revision(middle) / middle["name"])] = middle
            additions.append(middle)
        additions.append(current)
    else:
        check(json_bytes(before) == json_bytes(after) and set(paths) == expected,
              "S12 observation must not change the adopted publication")

    rows = []
    stored = {(r["period"], r["sourceSha256"]) for r in doc["records"]}
    known = {digest for _, digest in stored}
    for item in additions:
        if (item["period"], item["sourceSha256"]) in stored:
            raise StoredOriginalMatch("A previous S12 original reappeared. Check the intervening editions before adoption.")
        if item["sourceSha256"] in known:
            raise ManualReview("Duplicate S12 original across years or within one proposal.")
        known.add(item["sourceSha256"])
        originals[item["path"]] = item
        revision = 1 + sum(r["period"] == item["period"] for r in doc["records"])
        rows.append(item | dict(revision=revision, bytes=item["sourceBytes"],
                                sha256=item["sourceSha256"], assetId=None))
    check(raw == expected | originals.keys(), "missing or unrelated S12 patch files")
    for path, item in originals.items():
        data = git("cat-file", "blob", f"{tree}:{path}")
        check(len(data) == item["sourceBytes"] and sha256(data).hexdigest() == item["sourceSha256"],
              "S12 ZIP differs from its manifest")
    return rows, sorted(originals)


def verify_official(root, tree, paths, git, plan, rows):
    """Bind the observation to the checked plan. Re-read only current or newly announced ZIPs."""
    import check_station_passengers_update as observer
    from prepare_land_prices_update import download
    from publish_retail_rent import json_bytes
    from table_archive import local_reader
    from table_proposal import reader

    read, proposed = local_reader(root), reader(tree, git)
    prior = _item(read(MANIFEST))
    current = _item(proposed(MANIFEST))
    year, latest = int(prior["period"]), int(current["period"])
    before = read(OBSERVATION)
    previous = {r["year"]: r for r in before["archives"]}
    observed = plan["observed"]
    check(plan["revision"] == observer.revision_for(plan) and plan["changed"] is True
          and before["activeArchiveSha256"] == plan["activeArchiveSha256"] == prior["sourceSha256"]
          and plan["acceptedYear"] == year and plan["latestYear"] == latest and latest in (year, year + 1)
          and type(plan["acceptedYear"]) is int and type(plan["latestYear"]) is int
          and all(type(r["year"]) is int and type(r["size_bytes"]) is int for r in observed)
          and [r["year"] for r in observed] == list(range(observer.FIRST_YEAR, latest + 1)),
          "incorrect S12 source plan")
    expected = {"activeArchiveSha256": current["sourceSha256"], "archives": observed}
    check(str(OBSERVATION) in paths and json_bytes(proposed(OBSERVATION)) == json_bytes(expected),
          "S12 observation differs from the checked release")
    candidates = [r | dict(source_url=observer.archive_url(r["year"]),
                           action="download" if r["year"] >= year else "observe")
                  for r in observed if r != previous.get(r["year"])]
    check(candidates and json_bytes(candidates) == json_bytes(plan["candidates"]), "unexpected S12 candidates")
    downloads = {c["year"]: c for c in candidates if c["action"] == "download"}
    added = {int(row["period"]): row for row in rows}
    check(len(added) == len(rows) and added.keys() <= downloads.keys(), "unlisted S12 edition")
    actual = added.get(latest, prior)
    check(all(actual[k] == value for k, value in current.items()), "wrong active S12 original")
    for period, candidate in downloads.items():
        row = added.get(period, prior)
        check(candidate["source_url"] == row["url"] and candidate["releasedOn"] == row["notice"]["date"]
              and candidate["size_bytes"] == row["sourceBytes"], "S12 archive does not match the checked listing")

    for period, candidate in downloads.items():
        with source_transport(), TemporaryDirectory() as temp:
            observer.confirm_catalog(period, observer.read_page(observer.catalog_url(period)))
            path = Path(temp) / "official.zip"
            download(candidate, path)
            row = added.get(period, prior)
            if path.stat().st_size != row["sourceBytes"] or digest(path) != row["sourceSha256"]:
                raise RetrySource("official S12 archive changed after preparation")
    return len(downloads)
