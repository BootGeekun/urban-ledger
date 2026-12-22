"""Municipal and school boundaries for the common family statistics release."""

from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata

from publish_retail_rent import json_bytes
from source_registry import FAMILY_SOURCES


ROOT = Path(__file__).resolve().parents[1]
CATALOG = Path("data/published/resident-ages/catalog.json")
FAMILY_DATASET = "family-services"
# The age catalogue includes six extra entries outside the 1,741-municipality
# coverage. One of them is also named 泊村. Never resolve by name alone.
OUTSIDE = frozenset({"01695", "01696", "01697", "01698", "01699", "01700"})
WARD = "designated_city_ward"
CITY = "designated_city"


def fingerprint(value):
    return sha256(json_bytes(value)).hexdigest()


def local_name(name):
    return re.sub(r"^.+?郡", "", name) if name.endswith(("町", "村")) else name


def geography(root=ROOT):
    rows = json.loads((root / CATALOG).read_bytes())["areas"]
    year = max(row["lastYear"] for row in rows)
    by_code, names, schools = {}, {}, {}
    for row in rows:
        code, kind = row["areaCode"], row["geographyType"]
        if (row["lastYear"] != year or kind not in {"municipality", "special_ward", CITY, WARD}
                or code in OUTSIDE):
            continue
        if not re.fullmatch("[0-9]{5}", code) or code in by_code:
            raise ValueError("Duplicate or invalid family geography code")
        name = row["areaName"]
        by_code[code] = {k: row[k] for k in ("areaCode", "areaName", "geographyType", "prefectureName")}
        if kind != WARD:
            key = row["prefectureName"], unicodedata.normalize("NFKC", local_name(name))
            if key in names:
                raise ValueError(f"Ambiguous municipality: {key}")
            names[key] = code
        if kind != CITY:
            schools[code] = name

    cities = [r for r in by_code.values() if r["geographyType"] == CITY]
    for code, region in by_code.items():
        if region["geographyType"] == WARD:
            parents = [c for c in cities if c["prefectureName"] == region["prefectureName"]
                       and region["areaName"].startswith(c["areaName"])]
            if len(parents) != 1:
                raise ValueError(f"Ambiguous ward parent for {code}")
            region["parentCode"] = parents[0]["areaCode"]
    if (len(names), len(schools), len(by_code), len(cities)) != (1741, 1892, 1912, 20):
        raise ValueError("Municipal boundaries changed. Review the school and childcare coverage together.")
    return by_code, names, schools


def raw_directory(source):
    if source not in FAMILY_SOURCES:
        raise ValueError("Unknown family dataset")
    return Path("data/raw") / source


def normalized_file(source):
    if source not in FAMILY_SOURCES:
        raise ValueError("Unknown family dataset")
    return Path("data/derived") / source / "series.json"
