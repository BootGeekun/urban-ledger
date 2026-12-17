"""Build an offline hand-off for explicitly approved reports, never a push or deployment."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from publish_retail_rent import json_bytes

from .inputs import CODE, digest
from .project_analysis import compose, signatures, prepare, read
from .project_release_checks import HASH, PUBLIC, validate_area
from .projects import ROOT, instant, private_location


DATASET = "project-reports"
REQUIRED = {"sources", "scope", "interpretation", "redistribution"}
MAX_PUBLIC_FILE_BYTES = 512 * 1024


def authorized_areas(bundle, decision, now):
    """Require deliberate editorial input for specific freshly rebuilt cases and their links."""
    as_of = instant(bundle["asOf"])
    approved_at = instant(decision["approvedAt"])
    selected = decision["reports"]
    confirmed = decision["confirmed"]
    if (not as_of <= approved_at <= now or bundle["visibility"] != "private_review"
            or type(decision["schemaVersion"]) is not int or decision["schemaVersion"] != 1
            or decision["asOf"] != bundle["asOf"] or decision["distribution"] != "public" or not isinstance(selected, dict) or not selected
            or not isinstance(confirmed, list) or len(confirmed) != len(REQUIRED)
            or any(not isinstance(check, str) or check not in REQUIRED for check in confirmed)
            or set(confirmed) != REQUIRED):
        raise ValueError("Require a dated, explicit public editorial decision")
    expected = signatures(bundle)
    if (len(expected) != len(bundle["projects"])
            or any(not isinstance(sha, str) or expected.get(pid) != sha for pid, sha in selected.items())):
        raise ValueError("The decision does not match the exact reviewed edition")
    reports = {item["id"]: item for item in bundle["projects"]}
    areas = {}
    for pid in selected:
        item = reports[pid]
        code = item["areaCode"]
        if (not CODE.fullmatch(code) or item["state"] != "review_only" or instant(item["reviewBy"]) <= now
                or any(c["state"] == "expired" or ("expiresAt" in c and instant(c["expiresAt"]) <= now)
                       for c in item["timeline"] if c["role"] == "current")):
            raise ValueError(f"Refresh stale material before approval: {pid}")
        for link in item["related"]:
            if link["id"] not in selected or reports[link["id"]]["areaCode"] != code:
                raise ValueError("Approve linked cases together for the same area or remove the link and review again")
        area = areas.setdefault(code, {**PUBLIC, "areaCode": code, "asOf": bundle["asOf"], "projects": []})
        area["projects"].append({**item, "state": "approved"})
    return areas


def _public_json(raw):
    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("Duplicate field in a public report file")
        return value

    def invalid_constant(_):
        raise ValueError("Nonfinite value in a public report file")

    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique, parse_constant=invalid_constant)


def _public_bytes(path):
    # The Worker applies this limit to both the manifest and each area's raw UTF-8 bytes.
    with path.open("rb") as file:
        raw = file.read(MAX_PUBLIC_FILE_BYTES + 1)
    if len(raw) > MAX_PUBLIC_FILE_BYTES:
        raise ValueError("Public project report file exceeds 512 KiB")
    return raw


def verify_release(folder):
    """Verify the distribution files. Their dates are evaluated at the edition's asOf."""
    current = folder / "current.json"
    areas = folder / "areas"
    if (folder.is_symlink() or current.is_symlink() or not current.is_file() or areas.is_symlink()
            or (areas.exists() and not areas.is_dir())):
        raise ValueError("Invalid project report release paths")
    manifest = _public_json(_public_bytes(current))
    if (not isinstance(manifest, dict) or manifest.keys() != {*PUBLIC, "dataset", "version", "areas", "sha256"}
            or type(manifest["schemaVersion"]) is not int
            or any(manifest[k] != v for k, v in PUBLIC.items()) or manifest["dataset"] != DATASET
            or not isinstance(manifest["sha256"], dict) or not isinstance(manifest["areas"], dict)
            or not isinstance(manifest["version"], str) or not HASH.fullmatch(manifest["version"])
            or manifest["version"] != digest({k: v for k, v in manifest.items() if k not in ("version", "areas")})
            or manifest["areas"] != {c: f"versions/{manifest['version']}/{c}.json" for c in manifest["sha256"]}):
        raise ValueError("Invalid project report manifest")
    paths = {current, areas} if areas.exists() else {current}
    seen = set()
    for code, checksum in manifest["sha256"].items():
        if not CODE.fullmatch(code) or not isinstance(checksum, str) or not HASH.fullmatch(checksum):
            raise ValueError("Invalid project report coverage")
        path = areas / f"{code}.json"
        if path.is_symlink() or not path.is_file():
            raise ValueError("Invalid project report area file")
        paths.add(path)
        raw = _public_bytes(path)
        if sha256(raw).hexdigest() != checksum:
            raise ValueError("Project report digest mismatch")
        ids = validate_area(_public_json(raw), code)
        if seen.intersection(ids):
            raise ValueError("Duplicate project across public report areas")
        seen.update(ids)
    if paths != set(folder.rglob("*")):
        raise ValueError("Only the manifest and approved areas belong in a report release")


def stage_release(areas, out):
    if out.exists() or out.is_symlink() or not areas:
        raise ValueError("Use a new staging directory for the approved edition")
    out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as tmp:
        folder = Path(tmp) / DATASET
        (folder / "areas").mkdir(parents=True)
        manifest = {**PUBLIC, "dataset": DATASET, "sha256": {}}
        for code, area in areas.items():
            if not CODE.fullmatch(code):
                raise ValueError("Invalid area code")
            body = json_bytes(area)
            (folder / "areas" / f"{code}.json").write_bytes(body)
            manifest["sha256"][code] = sha256(body).hexdigest()
        version = manifest["version"] = digest(manifest)
        manifest["areas"] = {c: f"versions/{version}/{c}.json" for c in areas}
        (folder / "current.json").write_bytes(json_bytes(manifest))
        verify_release(folder)
        folder.rename(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, default=ROOT)
    for name in ("input", "selection", "stories", "primary-root", "decision", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    try:
        for path in (args.input, args.selection, args.stories, args.decision, args.out):
            private_location(path, args.ledger)
        decision = read(args.decision)
        as_of = instant(decision["asOf"])
        facts, _ = prepare(read(args.input), read(args.selection), args.ledger, args.primary_root, as_of)
        bundle = compose(facts, read(args.stories))
        areas = authorized_areas(bundle, decision, datetime.now(timezone.utc))
        stage_release(areas, args.out)
    except (OSError, KeyError, ValueError, AttributeError, IndexError, TypeError) as error:
        parser.error(str(error))
    print("Staged explicitly approved areas outside the repository:", len(areas))


if __name__ == "__main__":
    main()
