"""Small regional publications of the two MLIT monthly workbook series."""

from hashlib import sha256
import re

from publish_retail_rent import json_bytes


def regional_files(snapshot):
    """Retain the full current.json, but serve a verified single region at a time."""
    period = {"dataset": snapshot["dataset"], "from": snapshot["firstMonth"], "through": snapshot["through"]}
    metadata = {key: value for key, value in snapshot.items()
                if key not in {"series", "version", "file", "firstMonth"}}
    areas = {}
    files = {}
    for series in snapshot["series"]:
        code = series["code"]
        if not re.fullmatch(r"1|2-[1-9]|[34]-[1-3]", code) or code in areas:
            raise ValueError("Invalid or duplicate MLIT market region")
        region = {"areaCode": code, "areaName": series["name"], "prefectureCodes": series["prefectureCodes"]}
        path = f"areas/{code}.json"
        payload = json_bytes({**period, **metadata, **region, "rows": series["rows"]})
        areas[code] = {**region, "path": path, "sha256": sha256(payload).hexdigest()}
        files[path] = payload
    catalog = {**period, "areas": areas}
    files["catalog.json"] = json_bytes({**catalog, "version": sha256(json_bytes(catalog)).hexdigest()})
    return files


def release_files(release):
    return {"current.json": json_bytes(release), **regional_files(release)}


def write_release(output_dir, release):
    paths = []
    for filename, body in release_files(release).items():
        path = output_dir / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        paths.append(path)
    return paths


def verify_files(output_dir, release):
    files = release_files(release)
    if {path.relative_to(output_dir).as_posix() for path in output_dir.rglob("*") if path.is_file()} != files.keys():
        raise ValueError("Unexpected or missing market publication file")
    for path, body in files.items():
        if (output_dir / path).read_bytes() != body:
            raise ValueError(f"{path}: publication differs from the retained workbook")
