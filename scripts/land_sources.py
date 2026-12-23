"""Validate the existing national land manifests without requiring local ZIPs."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re


L01 = Path("data/raw/land-prices")
L02 = Path("data/raw/prefecture-land-price-survey")
SERIES = {L01.name: "L01", L02.name: "L02"}
ROOT = Path(__file__).resolve().parents[1]


def check(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def safe_file(root, relative):
    path = root / relative
    check(not relative.is_absolute() and ".." not in relative.parts and path.is_file()
          and path.resolve() == root.resolve() / relative, "missing or unsafe file")
    return path


def entry(series, row, directory):
    l1 = series == "L01"
    year = row["year"]
    size = row["size_bytes" if l1 else "archiveBytes"]
    sha = row["sha256" if l1 else "archiveSha256"]
    date = row["valuation_date" if l1 else "asOf"]
    source = row["source_url" if l1 else "archiveSource"]
    check(type(year) is int and 2000 <= year < 2100, "invalid year")
    check(type(size) is int and 0 < size < 2**31, "invalid release size")
    check(re.fullmatch("[0-9a-f]{64}", sha), "invalid SHA-256")
    key = f"{series}-{year % 100:02d}"
    check(source == f"https://nlftp.mlit.go.jp/ksj/gml/data/{series}/{key}/{key}_GML.zip", "unexpected upstream")
    check(date == f"{year}-" + ("01-01" if l1 else "07-01"), "unexpected date")
    name = key + "_GML" + ("" if l1 else "-" + sha[:12]) + ".zip"
    check(row["file"] == name, "unexpected archive name")
    path = directory / name if l1 else directory / date / name
    return {"series": series, "date": date, "path": path.as_posix(), "official": source,
            "bytes": size, "sha256": sha, "candidateName": f"{sha}.zip"}


def unique(pairs):
    obj = dict(pairs)
    check(len(pairs) == len(obj), "duplicate JSON key")
    return obj


def manifests(root, *, reader=None):
    """Paths, hashes and sizes come only from the adopted source manifests."""
    def read(rel):
        data = reader(rel) if reader else safe_file(root, rel).read_bytes()
        return json.loads(data, object_pairs_hook=unique)
    records = []
    for base in [L01, L01 / "historical"]:
        for row in read(base / "manifest.json")["archives"]:
            records.append(entry("L01", row, base))
    history = [entry("L02", row, L02) for row in read(L02 / "history-manifest.json")["sources"]]
    current = entry("L02", read(L02 / "manifest.json"), L02)
    check(history and current == max(history, key=lambda item: item["date"]), "history and current differ")
    records.extend(history)
    check(len({x["path"] for x in records}) == len(records), "duplicate path")
    check(len({(r["series"], r["date"]) for r in records}) == len(records), "conflicting editions")
    return sorted(records, key=lambda item: item["path"])


def inventory(root):
    records = manifests(root)
    sizes = {}
    for item in records:
        check(sizes.setdefault(item["sha256"], item["bytes"]) == item["bytes"], "conflicting content size")
    actual = {p.relative_to(root).as_posix() for d in [L01, L02] for p in (root / d).rglob("*.zip")}
    check(actual == {r["path"] for r in records}, "archive coverage mismatch")
    return records
