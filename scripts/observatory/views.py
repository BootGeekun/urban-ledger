"""Reproducible prefectural slices for on-demand access. No case details or unaccepted announcements."""

from collections import defaultdict
from hashlib import sha256

from .inputs import digest, raw_json, require

EXPOSED = frozenset(
    {
        "police-injury-crashes",
        "road-traffic-survey",
        "migration-origins",
        "migration-age-balance",
        "census-prior-residence",
        "projected-age-structure",
        "rental-stock-structure",
        "household-outlook",
        "flat35-used-condo",
        "yokohama-nursery-cohort",
        "meguro-childcare",
        "sakai-childcare",
        "yokohama-childcare",
        "nagoya-childcare-capacity",
        "osaka-childcare-guides",
        "osaka-nursery-tables",
        "osaka-nursery-attachments",
        "osaka-retail-filings",
        "sakai-store-filings",
        "osaka-city-store-trends",
        "saitama-town-population",
        "fukuoka-district-population",
        "kawasaki-demography",
        "kyoto-moves",
        "sapporo-ward-population",
        "kobe-arrivals",
        "district-plan-inventory",
        "redevelopment-inventory",
    }
)


def parts(payload):
    code = payload["source"]
    if code not in EXPOSED:
        return {}
    by_prefix = defaultdict(lambda: defaultdict(list))
    names = {r["area"]: r.get("name") for r in payload["rows"]} if code == "migration-origins" else {}
    for row in payload["rows"]:
        area = row["area"]
        if area == "00000":
            continue
        if names:
            # Look up a leading area in the same national edition, not in a modern postcode table.
            row = {
                **row,
                "originNames": {
                    source: names.get(source)
                    for group in row["byAge"].values()
                    for source, _ in group["leading"]
                    if names.get(source)
                },
            }
        by_prefix[area[:2]][area].append(row)
    output = {}
    descriptors = {}
    for key, block in sorted(by_prefix.items()):
        encoded = raw_json({"source": code, "schema": 1, "prefix": key, "areas": block})
        require(
            1 <= int(key) <= 47 and len(encoded) < 256 * 1024,
            "Prefectural view must be split or its coverage reviewed",
        )
        output["views/" + key + ".json"] = encoded
        descriptors[key] = sha256(encoded).hexdigest()
    listing = {
        key: payload[key] for key in ("source", "schema", "title", "scope", "index", "through", "license")
    }
    listing["parts"] = descriptors
    output["views/index.json"] = raw_json({"version": digest(listing), **listing})
    return output
