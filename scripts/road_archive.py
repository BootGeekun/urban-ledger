"""Bind Osaka City's ward PDFs to the reviewed valuation snapshots, including older editions."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
import re

from land_sources import check
from osaka_city_retail import JAPAN
from source_update_errors import ManualReview, StoredOriginalMatch

SOURCE = "osaka-standard-roads"
RAW = Path("data/raw") / SOURCE
CURRENT = RAW / "current.json"
TERMS = "https://creativecommons.org/licenses/by/4.0/deed.ja"
GUIDE = "案内"


def valid_origin(url):
    import publish_osaka_standard_roads as roads

    return isinstance(url, str) and bool(re.fullmatch(
        re.escape(roads.ATTACHMENTS) + f"(?:{roads.GUIDE_FILE}|{roads.WARD_FILE})", url))


def _directory(relative):
    """Check the literal directory before it can be passed to a file or Git reader."""
    import publish_osaka_standard_roads as roads

    if relative == roads.SEED:
        return int(roads.SEED)
    match = roads.REVISION_PATH.fullmatch(relative)
    check(match, "invalid Osaka valuation directory")
    year = int(match[1])
    check(int(roads.SEED) <= year < 2100 and (year - int(roads.SEED)) % 3 == 0,
          "invalid Osaka valuation cycle")
    return year


def japan_today():
    return datetime.now(JAPAN).date()


def validate(row):
    import publish_osaka_standard_roads as roads

    part = row["part"]
    check(part == GUIDE or part in roads.WARD_CODES.values(), "unknown Osaka ward")
    filename = roads.attachment_filename(row["url"], guide=part == GUIDE)
    path = Path(row["path"])
    relative = path.parent.relative_to(RAW).as_posix()
    check(row["period"] == str(_directory(relative)) and row["name"] == path.name == filename
          and row["path"] == path.as_posix() and row["originalName"] is True
          and type(row["sourceBytes"]) is int and 0 < row["sourceBytes"] <= roads.MAX_PDF_BYTES,
          "unexpected Osaka attachment")
    notice = row["notice"]
    updated, retrieved = date.fromisoformat(notice["date"]), date.fromisoformat(row["retrieved"])
    check(notice == {"field": "siteUpdatedOn", "date": updated.isoformat()}
          and row["retrieved"] == retrieved.isoformat() and updated <= retrieved <= japan_today(),
          "invalid Osaka publication dates")


def _snapshot(read, relative):
    import publish_osaka_standard_roads as roads

    year = _directory(relative)
    directory = RAW / relative
    meta = read(directory / "manifest.json")
    check(meta["dataset"] == SOURCE and meta["source"] == roads.SOURCE and meta["license"] == TERMS
          and type(meta["baseFiscalYear"]) is int and meta["baseFiscalYear"] == year
          and 1 <= len(meta["years"]) <= 3 and all(type(y) is int for y in meta["years"])
          and meta["years"] == list(range(year, year + len(meta["years"]))),
          "incorrect Osaka valuation source, license or years")
    if relative != roads.SEED:
        check(directory.name == roads.snapshot_revision(meta)
              and re.fullmatch("[0-9a-f]{64}", meta["listingSha256"]), "incorrect Osaka snapshot revision")
    wards = meta["wards"]
    check(len(wards) == len(roads.WARD_CODES)
          and {w["areaName"]: w["areaCode"] for w in wards} == roads.WARD_CODES,
          "Osaka valuation requires all 24 wards")
    items = {}
    entries = {GUIDE: meta["guide"], **{w["areaCode"]: w for w in wards}}
    for part, entry in entries.items():
        name = roads.validate_entry(entry, guide=part == GUIDE)
        path = (directory / name).as_posix()
        check(path not in items, "duplicate Osaka PDF filename")
        item = dict(period=str(year), part=part, path=path, name=name, originalName=True,
                    url=entry["url"], retrieved=meta["retrievedOn"],
                    notice=dict(field="siteUpdatedOn", date=meta["siteUpdatedOn"]),
                    sourceBytes=entry["bytes"], sourceSha256=entry["sha256"])
        validate(item)
        items[path] = item
    return meta, items


def _state(read):
    from publish_osaka_standard_roads import SEED

    state = read(CURRENT) if read.exists(CURRENT) else {"current": SEED, "history": {}}
    year = _directory(state["current"])
    history = state["history"]
    check(set(state) == {"current", "history"} and isinstance(history, dict)
          and set(history) == {str(y) for y in range(int(SEED), year, 3)}
          and all(str(_directory(rel)) == y for y, rel in history.items()),
          "incomplete Osaka valuation history")
    return state


def adopted(read):
    """Keep the initial test fixture, each completed valuation cycle and the active edition."""
    from publish_osaka_standard_roads import SEED

    state = _state(read)
    items = {}
    for relative in dict.fromkeys((SEED, *state["history"].values(), state["current"])):
        items.update(_snapshot(read, relative)[1])
    return items


def _slot(item):
    return item["period"], item["part"]


def _identity(item):
    return _slot(item), item["sourceSha256"]


def reconcile(doc, items):
    """The same official document may be cited by several snapshots of a valuation year."""
    records = {_identity(row): row for row in doc["records"]}
    check(len(records) == len(doc["records"]), "duplicate Osaka PDF receipt")
    for path, item in items.items():
        receipt = records.get(_identity(item))
        check(receipt and receipt["sourceBytes"] == item["sourceBytes"],
              f"missing or unrelated Osaka receipt for {path}")
    for row in records.values():
        item = items.get(row["path"])
        if item is not None:
            check(all(row[k] == v for k, v in item.items()), "changed Osaka receipt metadata")


def placements(root, doc, items):
    """Recreate historical snapshots too, including editions that reused every attachment."""
    from table_archive import local_reader

    read = local_reader(root)
    retained = dict(items)
    active = {Path(p).parent for p in items}
    for path in sorted((root / RAW / "revisions").glob("*/*/manifest.json")):
        if path.parent.relative_to(root) not in active:
            relative = path.parent.relative_to(root / RAW).as_posix()
            retained.update(_snapshot(read, relative)[1])
    reconcile(doc, retained)
    records = {_identity(row): row for row in doc["records"]}
    used = set()
    for item in retained.values():
        key = _identity(item)
        used.add(key)
        yield records[key] | item
    for index, row in enumerate(doc["records"], 1):
        if _identity(row) not in used:
            yield row | {"path": f"archive-only/{SOURCE}/{index}/{row['name']}"}


def _proposal(root, tree, paths, git):
    from table_archive import local_reader
    from table_proposal import reader

    prior, proposed = local_reader(root), reader(tree, git)
    previous, state = _state(prior), _state(proposed)
    before, old = _snapshot(prior, previous["current"])
    relative = state["current"]
    directory = RAW / relative
    if (root / directory).exists():
        raise ManualReview("Osaka valuation proposal returns to an existing snapshot")
    after, items = _snapshot(proposed, relative)
    base = before["baseFiscalYear"]
    history = dict(previous["history"])
    if after["baseFiscalYear"] != base:
        check(after["baseFiscalYear"] == base + 3, "unexpected Osaka valuation cycle transition")
        history[str(base)] = previous["current"]
    check(state["history"] == history and after["siteUpdatedOn"] >= before["siteUpdatedOn"]
          and after["retrievedOn"] >= before["retrievedOn"],
          "Osaka valuation history or listing date regressed")
    raw = {str(p) for p in paths if str(p).startswith("data/raw/")}
    check(raw == {str(CURRENT), str(directory / "manifest.json"), *items},
          "expected one complete Osaka snapshot and its pointer")
    previous_files = {_identity(item) for item in old.values()}
    changed = {p for p, item in items.items() if _identity(item) not in previous_files}
    return before, after, items, changed


def changes(root, tree, paths, git, doc):
    """Verify the entire staged edition. Only newly adopted bytes acquire new receipts."""
    from table_archive import local_reader

    reconcile(doc, adopted(local_reader(root)))
    _, _, proposed, changed = _proposal(root, tree, paths, git)
    versions = Counter(_slot(row) for row in doc["records"])
    known = {_identity(row) for row in doc["records"]}
    rows = []
    for path, item in sorted(proposed.items()):
        body = git("cat-file", "blob", f"{tree}:{path}")
        check(body.startswith(b"%PDF-") and len(body) == item["sourceBytes"]
              and sha256(body).hexdigest() == item["sourceSha256"], f"invalid Osaka PDF: {path}")
        if path not in changed:
            continue
        if _identity(item) in known:
            raise StoredOriginalMatch(f"An earlier Osaka PDF reappeared for {_slot(item)}")
        rows.append(item | dict(revision=versions[_slot(item)] + 1, sha256=item["sourceSha256"],
                                bytes=item["sourceBytes"], assetId=None))
    reconcile({"records": doc["records"] + rows}, proposed)
    return rows, sorted(proposed)


def verify_official(root, tree, paths, git, plan, rows):
    """Discovery hashed all 25 files. Bind the reconstructed candidate to that exact plan."""
    import annual_osaka_standard_roads as annual
    from publish_retail_rent import json_bytes
    from update_annual_property import plan_for

    before, after, items, changed = _proposal(root, tree, paths, git)
    check(len(rows) == len(changed) and {r["path"] for r in rows} == changed,
          "missing or unrelated Osaka receipt")
    candidate = annual.describe(before, after)
    check(candidate and json_bytes(plan) == json_bytes(plan_for(SOURCE, candidate)),
          "Osaka valuation snapshot differs from the checked official edition")
    for row in rows:
        item = items.get(row["path"])
        check(item and all(row[k] == v for k, v in item.items())
              and row["bytes"] == item["sourceBytes"] and row["sha256"] == item["sourceSha256"],
              "Osaka receipt differs from its official PDF")
    return 0
