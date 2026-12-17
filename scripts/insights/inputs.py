"""Read checksummed, public releases. No network calls or mutable 'latest' URLs."""
from hashlib import sha256
import json
from pathlib import Path
import re

from publish_retail_rent import json_bytes


MARKETS = ("reins-kinki", "reins-west", "reins-east", "reins-chubu")
DATASETS = (
    "resident-registry", "resident-ages", "land-rollups", "housing-starts",
    "retail-rent", "housing-rent", "housing-stock", *MARKETS,
    "station-passengers", "land-points", "land-station-context", "station-directory",
    "urban-redevelopment", "census-rental-tenure",
)
CODE = re.compile(r"(?:0[1-9]|[1-3][0-9]|4[0-7])(?!000)[0-9]{3}")


def digest(value):
    return sha256(json_bytes(value)).hexdigest()


def read_checked(path, expected):
    if path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink():
        raise ValueError(f"Unexpected link in {path}")
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError(f"Checksum mismatch: {path}")
    return json.loads(raw)


def check_manifest(name, manifest):
    # The original rent release identifies the series by itemCode alone.
    expected = None if name == "retail-rent" else name
    if manifest.get("dataset") != expected:
        raise ValueError(f"Publication identity mismatch: {name}")
    if name == "retail-rent" and manifest.get("itemCode") != "3001":
        raise ValueError("Unexpected item in the retail price survey")
    version = manifest.get("version")
    indexed = name in MARKETS or name == "station-directory"
    excluded = {"version"} if indexed else {"version", "areas"}
    if digest({k: v for k, v in manifest.items() if k not in excluded}) != version:
        raise ValueError(f"Invalid source version: {name}")
    # Flat releases deliberately exclude paths (which contain their own version).
    if not indexed and manifest["areas"] != {
        code: f"versions/{version}/{code}.json" for code in manifest["sha256"]
    }:
        raise ValueError(f"Invalid publication inventory: {name}")


class Ledger:
    def __init__(self, published: Path):
        self.root = published
        self._manifests = {}

    def manifest(self, dataset):
        if dataset not in DATASETS:
            raise ValueError(f"Unrecognized source: {dataset}")
        if dataset not in self._manifests:
            path = self.root / dataset / "current.json"
            if path.is_symlink() or path.parent.is_symlink():
                raise ValueError(f"Unexpected manifest link: {dataset}")
            data = json.loads(path.read_bytes())
            check_manifest(dataset, data)
            self._manifests[dataset] = data
        return self._manifests[dataset]

    def catalog(self):
        dataset = "resident-registry"
        ref = self.manifest(dataset)["catalog"]
        if ref["path"] != "catalog.json":
            raise ValueError("Invalid registry catalog")
        return read_checked(self.root / dataset / "catalog.json", ref["sha256"])["areas"]

    def area(self, dataset, code):
        if not CODE.fullmatch(code):
            raise ValueError(f"Invalid area: {code!r}")
        manifest = self.manifest(dataset)
        if code not in manifest["areas"]:
            return None
        path = f"areas/{code}.json"
        if dataset in MARKETS:
            desc = manifest["areas"][code]
            if desc["path"] != path:
                raise ValueError(f"Invalid market path: {dataset} {code}")
            checksum = desc["sha256"]
        else:
            checksum = manifest["sha256"][code]
        doc = read_checked(self.root / dataset / path, checksum)
        if dataset in MARKETS:
            if (doc["code"] != code or doc["name"] != desc["name"]
                    or doc["through"] != desc["through"] or doc["from"] != desc["from"]
                    or any(doc[field] != manifest[field] for field in
                           ("dataset", "frequency", "credit", "columns", "sourceUrl"))):
                raise ValueError(f"Market release mismatch: {dataset} {code}")
        elif doc.get("areaCode") != code:
            raise ValueError(f"Area mismatch: {dataset} {code}")
        return doc

    def sources(self, dataset, *years):
        meta = self.manifest(dataset)
        if years:
            by_year = {item["year"]: item["source"] for item in meta["yearlyVerification"]}
            return list(dict.fromkeys(by_year[year] for year in years))
        return [meta.get("source") or meta["sourceUrl"]]


def regions(ledger, *, include_towns=False):
    """Count designated cities and their wards as separate pages, never as addends."""
    release = ledger.manifest("resident-registry")
    last = max(release["years"])
    active = {}
    for row in ledger.catalog():
        if row["lastYear"] != last:
            continue
        kind, code = row["geographyType"], row["areaCode"]
        if kind == "municipality":
            if not include_towns and not row["areaName"].endswith("市"):
                continue
        elif kind not in ("designated_city", "special_ward", "designated_city_ward"):
            continue
        if not CODE.fullmatch(code) or code in active or code not in release["areas"]:
            raise ValueError(f"Invalid registry entry: {code}")
        active[code] = {**row, "parent": None}
    if not active:
        raise ValueError("Empty target region catalog")
    parents = [r for r in active.values() if r["geographyType"] == "designated_city"]
    for code, row in active.items():
        if row["geographyType"] == "special_ward":
            row["parent"] = "13100"
        elif row["geographyType"] == "designated_city_ward":
            matches = [p["areaCode"] for p in parents if code[:2] == p["areaCode"][:2]
                       and row["areaName"].startswith(p["areaName"])]
            if len(matches) != 1:
                raise ValueError(f"Ambiguous parent for {code}")
            row["parent"] = matches[0]
    return active
