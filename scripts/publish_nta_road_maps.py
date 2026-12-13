#!/usr/bin/env python3
"""Rebuild the NTA road map source index from retained metadata offline."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re


DATASET = "nta-road-maps"
RAW = Path("data/raw") / DATASET
PUBLISHED = Path("data/published") / DATASET
REPO = Path(__file__).resolve().parents[1]
ORIGIN = "https://www.rosenka.nta.go.jp/"
INDEX = ORIGIN + "index.htm"
AREA = "大阪府堺市西区"
SHEET = "40418"
FIRST_YEAR = 2018
LAST_SEEDED_YEAR = 2026
MAX_PDF_BYTES = 4 * 1024 * 1024
ERRATA = "https://www.nta.go.jp/taxes/shiraberu/senmonjoho/rosenka/seigohyo/seigo.htm"


def edition_path(year):
    if type(year) is not int or not FIRST_YEAR <= year <= 2117:
        raise ValueError(f"Unsupported NTA edition year: {year!r}")
    return "main_h30" if year == FIRST_YEAR else f"main_r{year - 2018:02d}"


def source_entry(year):
    prices = f"{ORIGIN}{edition_path(year)}/osaka/osaka/prices/"
    return {"year": year, "mapUrl": f"{prices}html/{SHEET}f.htm", "pdfUrl": f"{prices}pdf/{SHEET}.pdf"}


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def manifest_sources(manifest):
    if (not isinstance(manifest, dict) or manifest.keys() != {"schemaVersion", "sources"}
            or type(manifest["schemaVersion"]) is not int or manifest["schemaVersion"] != 1):
        raise ValueError("Unexpected NTA road map manifest schema")
    sources = manifest["sources"]
    if (not isinstance(sources, list) or not LAST_SEEDED_YEAR - FIRST_YEAR + 1 <= len(sources) <= 100):
        raise ValueError("Expected all NTA road map editions since 2018")
    digest_years = {}
    for year, entry in enumerate(sources, FIRST_YEAR):
        expected = source_entry(year)
        if (not isinstance(entry, dict) or entry.keys() != {*expected, "revisions"}
                or any(entry[key] != value for key, value in expected.items())
                or type(entry["year"]) is not int):
            raise ValueError(f"Unexpected NTA road map source metadata for {year}")
        revisions = entry["revisions"]
        if not isinstance(revisions, list) or not revisions:
            raise ValueError(f"Missing NTA road map revision history for {year}")
        previous = None
        for revision in revisions:
            if (not isinstance(revision, dict) or revision.keys() != {"pdfBytes", "pdfSha256"}
                    or type(revision["pdfBytes"]) is not int or not 0 < revision["pdfBytes"] <= MAX_PDF_BYTES
                    or not isinstance(revision["pdfSha256"], str)
                    or not re.fullmatch(r"[0-9a-f]{64}", revision["pdfSha256"])
                    or revision["pdfSha256"] == previous):
                raise ValueError(f"Invalid NTA road map PDF revision for {year}")
            previous = revision["pdfSha256"]
            if digest_years.setdefault(previous, year) != year:
                raise ValueError(f"NTA road map PDF for {year} also occurs in a different edition year")
    return sources


def build_release(manifest_path=REPO / RAW / "manifest.json"):
    content = manifest_path.read_bytes()
    sources = manifest_sources(json.loads(content))
    return {
        "dataset": DATASET,
        "version": sha256(content).hexdigest(),
        "through": sources[-1]["year"],
        "area": AREA,
        "sheet": SHEET,
        "source": INDEX,
        "credit": "国税庁「財産評価基準書 路線価図」",
        "errataUrl": ERRATA,
        "sources": sources,
    }


def write_current(output, release):
    output.mkdir(parents=True, exist_ok=True)
    (output / "current.json").write_bytes(json_bytes(release))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=REPO / PUBLISHED)
    args = parser.parse_args()
    write_current(args.output, build_release())


if __name__ == "__main__":
    main()
