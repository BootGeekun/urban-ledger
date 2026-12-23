"""Derive file identities from a validated collection, never from a proposed archive receipt."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import lzma
from pathlib import Path
import time

from land_sources import check, unique
from market_download import fetch_document
from publish_retail_rent import json_bytes
from release_calendar import publication_due
from source_update_errors import ManualReview, RetrySource, StoredOriginalMatch, source_transport
import table_archive as archive
from table_sources import CATALOGUE_ONLY, MEDICAL, PRICE, STATIONS, adapter, adopted, manifest_paths, table_path


RESIDENTS = {"resident-ages", "resident-registry"}
CATALOGUES = CATALOGUE_ONLY - {"family-schools", STATIONS}
MARKETS = {"existing-home-sales-volume", "condo-transactions", PRICE}
PROPERTY = {"property-assessments", "property-tax-receipts"}
FAMILY = {"family-childcare", "family-schools", MEDICAL}


def reader(tree, git):
    def read(path):
        return json.loads(git("cat-file", "blob", f"{tree}:{path}"), object_pairs_hook=unique)
    read.exists = lambda path: bool(git("ls-tree", "-z", tree, "--", str(path)))
    return read


def current(items):
    # Market tables put superseded files first and the adopted edition last.
    return {archive.slot(row): row for row in items.values()}


def proposed(source, doc, before, after):
    """Compare the most recent edition for every logical table, even on metadata-only patches."""
    archive.reconcile(source, doc, before)
    old, new = current(before), current(after)
    if source == PRICE:
        # This rolling manifest names just the current workbook. Keep its older
        # receipts in the ledger and never silently roll the reference month back.
        check(len(before) == len(after) == 1 and min(old) <= min(new), "housing price month regressed")
    else:
        check(old.keys() <= new.keys(), "a statistical table was withdrawn")
    versions = Counter(archive.slot(row) for row in doc["records"])
    known = {(archive.slot(row), row["sourceSha256"]) for row in doc["records"]}
    additions = []
    for key, item in new.items():
        prior = old.get(key)
        if prior and item["sourceSha256"] == prior["sourceSha256"]:
            check(item["path"] == prior["path"] and item["sourceBytes"] == prior["sourceBytes"],
                  "unchanged table moved to a different file")
            continue
        if (key, item["sourceSha256"]) in known:
            raise StoredOriginalMatch(
                f"{source} {key}: previous original reappeared. Check the intervening edition "
                "and the official correction history before changing the adoption."
            )
        check(not prior or source not in PROPERTY, "replacement of an annual tax workbook")
        check(not prior or prior["path"] != item["path"] or source in RESIDENTS | {"housing-starts"},
              "replacing an immutable input path")
        additions.append(item | {"revision": versions[key] + 1})
    archive.reconcile(source, {"records": doc["records"] + additions}, after)
    return sorted(additions, key=lambda row: row["path"])


def retained_copies(source, changes, before_doc, read):
    """Only the exact old workbook and its old manifest may enter a resident revision directory."""
    if source not in RESIDENTS:
        return {}
    previous = {entry["reference_date"][:4]: entry for entry in before_doc["files"]}
    copies = {}
    for row in changes:
        prior = previous.get(row["period"])
        if not prior:
            continue
        rel = Path("data/raw") / source / "revisions" / row["period"] / prior["sha256"]
        check(json_bytes(prior) == json_bytes(read(rel / "manifest.json")), "changed resident revision metadata")
        copies[str(rel / prior["file"])] = prior
    return copies


def changes(root, source, tree, paths, git):
    doc = archive.read(root, archive.ledger(source))
    archive.validate_ledger(source, archive.targets(root)[source].tag, doc)
    if module := adapter(source):
        rows, originals = module.changes(root, tree, paths, git, doc)
        check({p for p in paths if table_path(p)} == set(originals), "unexpected archived input")
        for row in rows:
            archive.validate(source, row)
        return rows, sorted(originals)
    read = reader(tree, git)
    before = adopted(source, lambda p: archive.read(root, p))
    after = adopted(source, read)
    rows = proposed(source, doc, before, after)
    copies = retained_copies(source, rows, archive.read(root, manifest_paths(source)[0]), read)
    changed = {p for p in paths if table_path(p)}
    check(changed == copies.keys() | {row["path"] for row in rows}, "missing or unrelated workbook in proposal")
    for path, prior in copies.items():
        old = git("cat-file", "blob", f"{tree}:{path}")
        check(len(old) == prior["size_bytes"] and sha256(old).hexdigest() == prior["sha256"],
              "changed resident revision bytes")
    if source in RESIDENTS:
        kept = {str(Path(path).with_name("manifest.json")) for path in copies}
        changed_meta = {p for p in paths if "/revisions/" in p and not table_path(p)}
        check(changed_meta == {p for p in kept if not (root / p).exists()},
              "unexpected resident revision metadata")
    for row in rows:
        data = git("cat-file", "blob", f"{tree}:{row['path']}")
        row.update(sha256=sha256(data).hexdigest(), bytes=len(data), assetId=None)
        archive.validate(source, row)
    return rows, sorted(changed)


def catalogue_checks(source, plan, before, after, wanted):
    """Match every listed change to its own table, even if just a URL or notice changed."""
    census = source == "census-small-areas"
    housing = source == "housing-starts"

    def key(row):
        if census:
            return row["prefecture_code"]
        return str(row["year"]) if housing else row["reference_date"][:4]

    def entries(record):
        data = record["archives" if census else "files"]
        result = {key(r): r for r in data}
        check(len(result) == len(data), "duplicate catalogue entry")
        return result

    if census:
        candidates = {}
        for change in plan["changes"]:
            item, = change["listed"]
            area = change["prefectureCode"]
            check(area not in candidates, "duplicate catalogue change")
            candidates[area] = item
    else:
        candidates = {str(c["year"]): c for c in plan["candidates"]}
        check(len(candidates) == len(plan["candidates"]), "duplicate catalogue change")
    prior, actual = entries(before), entries(after)
    check(candidates and prior.keys() <= actual.keys() and candidates.keys() <= actual.keys()
          and all(k in prior and json_bytes(prior[k]) == json_bytes(actual[k])
                  for k in actual.keys() - candidates.keys()), "unlisted catalogue change")
    expected = adopted(source, lambda _: after)
    by_key = {row["part" if census else "period"]: row for row in expected.values()}
    reads = []
    for period, candidate in candidates.items():
        expected_id = candidate["statisticalTableId"]
        item = actual[period]
        row = by_key[period]
        url = f"https://www.e-stat.go.jp/stat-search/file-download?statInfId={expected_id}&fileKind={int(census)}"
        field = "publishedOrUpdated" if housing else "catalog_release_or_updated_date"
        check(item["statisticalTableId" if housing else "statistical_table_id"] == expected_id
              and item[field] == candidate["publishedOrUpdated"] and row["url"] == url
              and row["notice"] == {"field": field, "date": candidate["publishedOrUpdated"]},
              "table not selected by the official catalogue")
        if census:
            check((item["catalog_file_id"], item["catalog_release_count"]) ==
                  (candidate["fileId"], candidate["releaseCount"]), "census catalogue identity changed")
        reads.append(wanted.get(archive.slot(row), row))
    check(wanted.keys() <= {archive.slot(row) for row in reads}, "unlisted original")
    return reads


def market_checks(source, candidate, before, manifest, rows, revision):
    """Rebuild the exact monthly manifest before allowing a public attachment."""
    from publish_existing_home_sales_volume import ARCHIVE_KEYS, EDITION_KEYS

    check(candidate.keys() == set(EDITION_KEYS) and sha256(json_bytes(candidate)).hexdigest() == revision,
          "unexpected market price candidate")
    month, digest = candidate["through"], candidate["archiveSha256"]
    changed = digest != before["archiveSha256"]
    check(len(rows) == int(changed) and (changed or month == before["through"]),
          "unexpected workbook count or reference month")
    size = rows[0]["bytes"] if rows else before["archiveBytes"]
    expected = before | candidate | {"archiveBytes": size}
    if source == PRICE:
        check(publication_due(candidate["releasedOn"]), "future residential price publication")
        expected["file"] = f"residential-{month}-{digest[:12]}.xlsx"
    else:
        if source == "condo-transactions":
            from publish_condo_transactions import archive_filename
        else:
            from publish_existing_home_sales_volume import archive_filename
        expected["file"] = archive_filename(candidate)
        if changed:
            prior = {key: before[key] for key in ARCHIVE_KEYS}
            expected["history"] = [*before["history"], prior]
    check(json_bytes(manifest) == json_bytes(expected), "unexpected market price manifest")
    if rows:
        item = adopted(source, lambda _: expected)[rows[0]["path"]]
        check(rows[0]["sha256"] == digest and json_bytes({k: rows[0][k] for k in item}) == json_bytes(item),
              "market receipt differs from the checked workbook")
    return []


def authorizations(source, plan, manifest, rows, *, before=None):
    """Return only the URLs for which discovery supplied a catalogue entry but no file digest."""
    wanted = current({row["path"]: row for row in rows})
    check(len(rows) == len(wanted), "ambiguous table proposal")
    if source in CATALOGUES:
        return catalogue_checks(source, plan, before, manifest, wanted)
    if source in FAMILY:
        fields = {"source", "schemaVersion", "discovery", "originals", "revision", "normalizedSha256"}
        check(manifest.keys() == fields and manifest["source"] == source
              and type(manifest["schemaVersion"]) is int and manifest["schemaVersion"] == 1,
              "unexpected family source metadata")
        originals = manifest["originals"]
        selected = adopted(source, lambda _: manifest)
        check(all(record["path"] in selected and
                  all(record[k] == v for k, v in selected[record["path"]].items()) for record in rows),
              "family original does not match its source")
        listing = manifest["discovery"]
        check(listing["links"] == [o["url"] for o in originals], "unexpected family survey originals")
        evidence = {"source": source, "discovery": listing}
        if source in ("family-childcare", MEDICAL):
            evidence["sha256"] = [r["sha256"] for r in originals]
        check(sha256(json_bytes(evidence)).hexdigest() == plan["revision"] == manifest["revision"],
              "family survey is not the checked edition")
        if source in ("family-childcare", MEDICAL):
            return []
        # e-Stat can revise the notice without changing the table ID or the workbook.
        # Re-read the affected URLs even when the patch only updates the catalogue.
        from family_school_sources import validate_discovery
        validate_discovery("school", listing)
        prior = {r["url"]: r for r in before["discovery"]["releases"]}
        changed = {r["url"] for r in listing["releases"] if prior.get(r["url"]) != r}
        changed.update(row["url"] for row in rows)
        return [wanted.get(archive.slot(row), row) for row in selected.values() if row["url"] in changed]
    candidate = plan["candidate"]
    if source in MARKETS:
        return market_checks(source, candidate, before, manifest, rows, plan["revision"])
    if source in PROPERTY:
        additions = candidate["sources"] if source == "property-assessments" else [candidate["source"]]
        expected = adopted(source, lambda _: {"sources": additions})
        check(set(expected) == {row["path"] for row in rows} and all(
            all(row[k] == value for k, value in expected[row["path"]].items()) for row in rows),
            "tax workbook not in checked edition")
    elif source == "land-transaction-counts":
        # A new official URL for an identical file is a valid manifest-only change.
        editions = {i["year"]: i for i in manifest["editions"]}
        checked = {(str(i["year"]), i["url"], i["sha256"]) for i in candidate["editions"]}
        check(all(json_bytes(i) == json_bytes(editions[i["year"]]) for i in candidate["editions"])
              and {(r["period"], r["url"], r["sourceSha256"]) for r in rows} <= checked,
              "land transaction workbook not in checked edition")
    else:
        raise ManualReview("no table publication rule")
    return []


def verify_files(source, rows, read_again, tree, git, folder, *, fetch=fetch_document):
    """Check file and original hashes. A catalogue without a digest needs a new official read."""
    folder.mkdir(mode=0o700)
    last_read = None
    for row in rows:
        data = archive.blob(row)
        path = folder / data.name
        if not path.exists():
            with path.open("xb") as target:
                target.write(git("cat-file", "blob", f"{tree}:{row['path']}"))
        archive.verify_file(path, row)
    for row in read_again:
        if last_read:
            time.sleep(max(0, 0.6 - (time.monotonic() - last_read)))
        with source_transport():
            original = fetch(row["url"], archive.MAX_TABLE)
        last_read = time.monotonic()
        if len(original) != row["sourceBytes"] or sha256(original).hexdigest() != row["sourceSha256"]:
            raise RetrySource("official table changed after preparation")
        if source == "housing-starts" and row in rows:
            packed = lzma.compress(original, format=lzma.FORMAT_XZ, preset=6, check=lzma.CHECK_CRC64)
            check(packed == (folder / archive.blob(row).name).read_bytes(), "unexpected housing workbook compression")
    # This is the trusted verification time, which can be later than the
    # original download if a validated patch was reused.
    result = dict(source=source, tree=tree, records=rows, verifiedAt=datetime.now(timezone.utc).isoformat())
    (folder / "verified.json").write_bytes(json_bytes(result))
