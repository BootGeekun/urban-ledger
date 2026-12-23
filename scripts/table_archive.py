"""Append-only receipts for reviewed statistical originals in GitHub Releases."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import lzma
from pathlib import Path
import re
import zlib

from land_archive import ARCHIVE, LAND, grouping, read
from land_sources import check, digest, safe_file
from release_assets import Blob, Target
from table_sources import MEDICAL, ROADS, STATIONS, TABLES, adapter, adopted, ledger, table_path, valid_origin


CREDITS = Path("docs/table-sources")
MAX_TABLE = 64 * 1024 * 1024


def targets(root):
    grouped = grouping(root)
    config = read(root, ARCHIVE / "groups.json")
    result = {}
    for source in TABLES:
        tag = grouped[source]
        group = config[tag]
        result[source] = Target(LAND.repository, LAND.repositoryId, group["releaseId"],
                                LAND.commit, tag, group["title"], False, LAND.visibility)
    check(len({t.releaseId for t in result.values()}) == len(set(result.values()))
          and all(t.releaseId != LAND.releaseId for t in result.values()), "ambiguous table release")
    return result


def credit(root, target):
    return safe_file(root, CREDITS / (target.tag + ".md")).read_text(encoding="utf-8").strip()


def blob(row):
    return Blob(row["sha256"], row["bytes"], Path(row["path"]).suffix)


def slot(row):
    return row["period"], row["part"]


def label(source, row):
    title = TABLES[source][0]
    if source == ROADS:
        from osaka_city_retail import WARD_CODES
        wards = {code: name for name, code in WARD_CODES.items()}
        title = "大阪市・標準宅地・" + wards.get(row["part"], row["part"])
    elif source == "family-childcare":
        title = "保育・" + row["part"]
    elif source == "land-transaction-counts" and row["part"].startswith("references/"):
        title += "・照合用"
    seq = row["revision"]
    return f"{row['period']}/{title}/{row['name']}" + ("" if seq == 1 else f"|r{seq}")


def check_verified_at(value):
    check(isinstance(value, str), "missing table verification time")
    seen = datetime.fromisoformat(value)
    check(seen.tzinfo == timezone.utc and seen.isoformat() == value and seen <= datetime.now(timezone.utc),
          "invalid table verification time")


def validate(source, row):
    # Existing receipts predate this field. Never backfill an acquisition date
    # from a migration, a release upload or a later verification.
    if "verifiedAt" in row:
        check_verified_at(row["verifiedAt"])
    path, name = row["path"], row["name"]
    check(table_path(path) and path.startswith(f"data/raw/{source}/")
          and re.fullmatch(r"[A-Za-z0-9_./-]+", path)
          and Path(path).as_posix() == path and ".." not in Path(path).parts,
          "unsafe archive path")
    accept = {STATIONS: (".zip",), ROADS: (".pdf",), MEDICAL: (".pdf",)}.get(source, (".xls", ".xlsx", ".csv"))
    if module := adapter(source):
        check(TABLES[source][1] == module.TERMS, "unexpected terms")
        if hasattr(module, "validate"):
            module.validate(row)
    check(re.fullmatch(r"(?:19|20)[0-9]{2}(?:-(?:0[1-9]|1[0-2]))?", row["period"])
          and isinstance(row["part"], str) and name.isprintable()
          and not re.search(r"[/\\|]", name) and name.lower().endswith(accept)
          and len(label(source, row)) <= 250 and valid_origin(source, row["url"]),
          f"unexpected table metadata for {source}")
    data = blob(row)
    check(type(row["sourceBytes"]) is int and 0 < row["sourceBytes"] <= MAX_TABLE
          and data.size <= MAX_TABLE and re.fullmatch("[a-f0-9]{64}", row["sourceSha256"]),
          "invalid original size or digest")
    if data.extension not in (".gz", ".xz"):
        check((data.size, data.sha256) == (row["sourceBytes"], row["sourceSha256"]),
              "uncompressed copy is not the original")


def verify_file(path, row):
    """Check the exact Git-era file AND the original publisher bytes, without running Excel."""
    data = blob(row)
    check(path.stat().st_size == data.size and digest(path) == data.sha256,
          f"stored file mismatch: {row['path']}")
    if data.extension in (".gz", ".xz"):
        # Reject oversized, trailing and concatenated streams.
        limit = row["sourceBytes"] + 1
        try:
            decoder = (zlib.decompressobj(31) if data.extension == ".gz" else
                       lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=32 * 1024 * 1024))
            payload = decoder.decompress(path.read_bytes(), limit)
        except (lzma.LZMAError, zlib.error) as exc:
            raise ValueError("invalid table compression") from exc
        check(decoder.eof and not decoder.unused_data and len(payload) == limit - 1
              and sha256(payload).hexdigest() == row["sourceSha256"], "decompressed source mismatch")


def validate_ledger(source, tag, doc):
    check(doc["source"] == source and doc["tag"] == tag and doc["terms"] == TABLES[source][1]
          and doc["records"] and isinstance(doc["records"], list), "wrong table ledger")
    versions, receipts = defaultdict(int), set()
    for row in doc["records"]:
        validate(source, row)
        key = slot(row)
        versions[key] += 1
        check(type(row["revision"]) is int and row["revision"] == versions[key]
              and (key, row["sourceSha256"]) not in receipts, "duplicate or reordered table edition")
        receipts.add((key, row["sourceSha256"]))
        number = row["assetId"]
        check(type(number) is int and number > 0, "invalid asset ID")


def reconcile(source, doc, items):
    """A retained old edition may survive the adoption of a newer one."""
    if module := adapter(source):
        return module.reconcile(doc, items)
    by_file = {(r["path"], r["sourceSha256"]): r for r in doc["records"]}
    for path, item in items.items():
        row = by_file.get((path, item["sourceSha256"]))
        check(row and slot(row) == slot(item) and row["sourceBytes"] == item["sourceBytes"],
              f"missing or unrelated receipt for {path}")


def local_reader(root):
    def load(path):
        return read(root, path)
    load.exists = lambda path: (root / path).exists()
    return load


def inventory(root):
    mapping = targets(root)
    docs, assets, ids, labels = {}, {}, {}, {}
    for source, target in mapping.items():
        doc = read(root, ledger(source))
        validate_ledger(source, target.tag, doc)
        items = adopted(source, local_reader(root))
        reconcile(source, doc, items)
        for row in doc["records"]:
            data, number = blob(row), row["assetId"]
            key = target, data.name
            check(assets.setdefault(key, (data, number)) == (data, number)
                  and ids.setdefault(number, key) == key
                  and labels.setdefault((target, label(source, row)), key) == key,
                  "conflicting attachment, ID or display label")
        docs[source] = doc
    return mapping, docs
