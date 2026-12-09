"""Publish the ledger's retail rent series as versioned or source-controlled JSON."""

import argparse
import csv
import hashlib
import json
import os
import re
from collections import defaultdict
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory, NamedTemporaryFile


FLAT = Path(__file__).resolve().parents[1] / "data/published/retail-rent"
SOURCE = "https://www.e-stat.go.jp/dbview?sid=0003421913"
UNIT = "円/月・3.3㎡"
NATIONAL_SURVEY_CHANGES = {
    "2014-01": "https://www.stat.go.jp/data/kouri/doukou/pdf/25yachin.pdf",
    "2019-01": "https://www.stat.go.jp/data/kouri/doukou/2019np/pdf/gaiyou2019.pdf",
    "2024-01": "https://www.stat.go.jp/data/kouri/doukou/2024np/pdf/gaiyou2024.pdf",
}
CITY_SURVEY_CHANGES = {
    "2009-01": ("https://www.stat.go.jp/data/kouri/doukou/2009np/pdf/6koutai.pdf", {"04202": "1.0461"}),
    "2010-01": ("https://www.stat.go.jp/data/kouri/doukou/2010np/pdf/6koutai.pdf", {
        "12227": "1.0090",  # 浦安市
        "15100": "0.9793",  # 新潟市
        "22100": "1.0343",  # 静岡市
        "22130": "0.9897",  # 浜松市
        "33100": "1.0775",  # 岡山市
        "38202": "0.9823",  # 今治市
    }),
}


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def survey_changes(code, first, last):
    changes = [{"month": month, "source": source} for month, source in NATIONAL_SURVEY_CHANGES.items()
               if first <= month <= last]
    for month, (source, factors) in CITY_SURVEY_CHANGES.items():
        if first <= month <= last and code in factors:
            changes.append({
                "month": month, "source": source, "scope": "city",
                "linkFactor": factors[code], "hasPreChangeObservations": first < month,
            })
    return sorted(changes, key=lambda change: change["month"])


def build_release(csv_path):
    observations = defaultdict(dict)
    names = {}
    source_files = set()
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            code, month = row["area_code"], row["month"]
            if not re.fullmatch(r"[0-9]{5}", code) or not re.fullmatch(r"\d{4}-\d{2}", month):
                raise ValueError(f"Invalid area or month: {code}, {month}")
            date.fromisoformat(month + "-01")
            if (row["item_code"].lstrip("0"), row["unit"], row["source_url"]) != ("3001", UNIT, SOURCE):
                raise ValueError(f"Unexpected rent series for {code}, {month}")
            if month in observations[code]:
                raise ValueError(f"Duplicate observation: {code}, {month}")
            if row["status"] == "published":
                value = int(row["value"])
                if value <= 0:
                    raise ValueError(f"Invalid rent for {code}, {month}")
            elif row["status"] == "unavailable" and not row["value"]:
                value = None
            else:
                raise ValueError(f"Invalid status/value for {code}, {month}")
            observations[code][month] = value
            names[code] = row["area"]
            source_files.add(row["source_file"])

    payloads = {}
    for code, monthly in observations.items():
        months = sorted(month for month, value in monthly.items() if value is not None)
        if not months:
            continue
        payloads[code] = json_bytes({
            "areaCode": code, "areaName": names[code], "source": SOURCE, "unit": UNIT,
            "months": months, "values": [monthly[month] for month in months],
            "changes": survey_changes(code, months[0], months[-1]),
            "unavailableMonths": sorted(month for month, value in monthly.items()
                                        if value is None and month >= months[0]),
        })
    if "27140" not in payloads:
        raise ValueError("No Sakai observations in the new release")
    index = {
        "source": SOURCE, "sourceFiles": sorted(source_files),
        "itemCode": "3001", "unit": UNIT, "credit": "総務省「小売物価統計調査（動向編）」をもとに街模様が加工",
        "through": max(max(monthly) for monthly in observations.values()),
        "sha256": {code: hashlib.sha256(data).hexdigest() for code, data in payloads.items()},
    }
    version = hashlib.sha256(json_bytes(index)).hexdigest()
    manifest = {**index, "version": version,
                "areas": {code: f"versions/{version}/{code}.json" for code in payloads}}
    return manifest, payloads


def prepare(target, manifest, payloads):
    versions = target / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    release = versions / manifest["version"]
    files = {f"{code}.json": content for code, content in payloads.items()}
    files["manifest.json"] = json_bytes(manifest)
    if release.exists():
        # Never point current at an incomplete or modified existing release.
        for name, content in files.items():
            if (release / name).read_bytes() != content:
                raise ValueError(f"Published file does not match its version: {release / name}")
    else:
        with TemporaryDirectory(dir=versions) as staging:
            directory = Path(staging) / "release"
            directory.mkdir()
            for name, content in files.items():
                (directory / name).write_bytes(content)
            directory.rename(release)


def publish(csv_path, targets):
    manifest, payloads = build_release(csv_path)
    encoded = json_bytes(manifest)
    for target in targets:
        prepare(target, manifest, payloads)
    for target in targets:
        pointer = target / "current.json"
        if pointer.exists() and pointer.read_bytes() == encoded:
            continue
        with NamedTemporaryFile(dir=target, delete=False) as stream:
            staging = Path(stream.name)
            stream.write(encoded)
        try:
            staging.chmod(0o644)
            os.replace(staging, pointer)
        finally:
            staging.unlink(missing_ok=True)
    return manifest


def flat_files(manifest, payloads, *, catalog=None):
    return {
        **({Path("catalog.json"): catalog} if catalog is not None else {}),
        **{Path("areas") / f"{code}.json": data for code, data in payloads.items()},
        Path("current.json"): json_bytes(manifest),
    }


def flat_area_files(target, *, include_prefectures=False):
    areas = target / "areas"
    if not areas.exists():
        return set()
    pattern = r"(?:[0-9]{2}|[0-9]{5})\.json" if include_prefectures else r"[0-9]{5}\.json"
    return {
        path.relative_to(target) for path in areas.iterdir()
        if path.is_file() and re.fullmatch(pattern, path.name)
    }


def verify_flat(target, manifest, payloads, *, catalog=None):
    files = flat_files(manifest, payloads, catalog=catalog)
    if flat_area_files(target, include_prefectures=catalog is not None) != {
        path for path in files if path.parent == Path("areas")
    }:
        raise ValueError("Published area files differ from the current manifest")
    for name, data in files.items():
        if (target / name).read_bytes() != data:
            raise ValueError(f"Published file differs from the generated release: {target / name}")


def write_flat(target, manifest, payloads, *, catalog=None):
    files = flat_files(manifest, payloads, catalog=catalog)
    (target / "areas").mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        path = target / name
        if not path.exists() or path.read_bytes() != data:
            path.write_bytes(data)
    for name in flat_area_files(target, include_prefectures=catalog is not None) - files.keys():
        (target / name).unlink()
    verify_flat(target, manifest, payloads, catalog=catalog)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("targets", type=Path, nargs="+", help="retail-rent distribution directories")
    parser.add_argument("--flat", action="store_true", help="Store area files under stable Git paths")
    args = parser.parse_args()
    if args.flat:
        if len(args.targets) != 1:
            parser.error("--flat requires exactly one target directory")
        result, payloads = build_release(args.csv)
        write_flat(args.targets[0], result, payloads)
    else:
        result = publish(args.csv, args.targets)
    print(f"{result['through']}: {len(result['areas'])} areas (version {result['version']})")
