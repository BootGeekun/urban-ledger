#!/usr/bin/env python3
"""Rebuild public comparisons from adopted data and explicitly selected editorial notes only."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys

import draft_regional_insight as draft
from insight_comparisons import childcare, market
from insight_comparisons.release import Comparisons, DATASET, area_code, template_only
from insights.inputs import read_checked
from publish_land_prices import package_area_release
from publish_retail_rent import json_bytes, verify_flat, write_flat


ROOT = Path(__file__).resolve().parents[1]
NOTE_FIELDS = {"title", "body", "next", "evidence"}


def inventory(folder, *, public):
    if folder.is_symlink() or (folder / "areas").is_symlink():
        raise ValueError("Unexpected comparison directory link")
    if not folder.exists():
        return {}
    paths = {}
    for path in folder.rglob("*"):
        if path.is_symlink():
            raise ValueError("Unexpected comparison file link")
        if path == folder / "areas" and path.is_dir():
            continue
        if path == folder / ("current.json" if public else "withdrawals.json") and path.is_file():
            continue
        if (path.parent != folder / "areas" or not path.is_file() or path.suffix != ".json"
                or area_code(path.stem) != path.stem):
            raise ValueError("Unexpected comparison file")
        paths[path.stem] = path
    return paths


def selected_note(item, template, scope, names):
    if (not isinstance(item, dict) or set(item) != NOTE_FIELDS | {"method", "inputDigest"}
            or item["method"] != "ai-assisted"):
        raise draft.DraftError("Unexpected note fields")
    result = draft.validate_reading(
        {k: item[k] for k in NOTE_FIELDS}, template["evidence"], comparison=scope, editorial=True,
    )
    if any(name in result[k] for k in ("title", "body", "next") for name in names):
        raise draft.DraftError("A selected note must not introduce place names")
    # Even a valid contribution must never replace the measured explanation.
    return {**template, "method": "ai-assisted",
            "perspective": {k: result[k] for k in ("title", "body", "next")}}


def apply_notes(page, path, names):
    """Reject stale or unsafe prose per purpose, without removing the verified comparison."""
    code = page["areaCode"]
    if template_only(page):
        return [f"{code} template-only"]
    try:
        data = json.loads(path.read_bytes(), object_pairs_hook=draft.unique_json)
        if (not isinstance(data, dict) or set(data) != {"schemaVersion", "areaCode", "readings"}
                or type(data["schemaVersion"]) is not int or data["schemaVersion"] != 1 or data["areaCode"] != code
                or not isinstance(data["readings"], dict) or not data["readings"]
                or not data["readings"].keys() <= page["readings"].keys()):
            raise draft.DraftError("Unexpected note identity")
    except (ValueError, RecursionError):
        return [f"{code} invalid"]
    skipped = []
    for purpose, item in data["readings"].items():
        template = page["readings"][purpose]
        if isinstance(item, dict) and item.get("inputDigest") != template["inputDigest"]:
            skipped.append(f"{code}/{purpose} stale")
            continue
        try:
            page["readings"][purpose] = selected_note(item, template, page["scope"], names)
        except draft.DraftError:
            skipped.append(f"{code}/{purpose} invalid")
    return skipped


def generate(ledger, notes):
    pages, skipped, methods, signals = {}, [], Counter(), Counter()
    names = {row[key] for row in ledger.cities.values() for key in ("areaName", "prefectureName")}
    for page in ledger.templates():
        code = page["areaCode"]
        if code in notes:
            skipped.extend(apply_notes(page, notes[code], names))
        methods.update(r["method"] for r in page["readings"].values())
        signals.update(page["signals"])
        pages[code] = page
    if not pages and not ledger.fully_withdrawn():
        raise ValueError("Refusing an empty comparison release")
    skipped.extend(f"{code} unavailable" for code in sorted(notes.keys() - pages.keys() - set(ledger.withdrawn)))
    manifest, payloads = package_area_release(ledger.metadata(), pages)
    return manifest, payloads, {
        "version": manifest["version"], "areas": len(pages), "methods": methods, "signals": signals,
        "withdrawn": ledger.withdrawn, "fallbacks": skipped,
        "bytes": sum(map(len, payloads.values())) + len(json_bytes(manifest)),
    }


def build(root, *, update=False, verify=False):
    published = root / "data/published"
    target = published / DATASET
    notes = inventory(root / "data/reference" / DATASET, public=False)
    current = inventory(target, public=True)
    manifest, payloads, result = generate(Comparisons(published), notes)
    result["changed"] = sum(k not in current or current[k].read_bytes() != data for k, data in payloads.items())
    result["removed"] = len(current.keys() - payloads.keys())
    path = target / "current.json"
    result["catalogChanged"] = not path.exists() or path.read_bytes() != json_bytes(manifest)
    if update:
        write_flat(target, manifest, payloads)
    if verify:
        verify_flat(target, manifest, payloads)
    return result


def edition_changed(root, base):
    from select_regional_insights import git_read
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base):
        raise ValueError("Comparison baseline must be a full commit SHA")
    return bool(git_read(
        root, "diff", "--no-ext-diff", "--no-renames", "--name-only", base, "HEAD", "--",
        f"data/published/{DATASET}", f"data/reference/{DATASET}", "data/reference/regional-insights/withdrawals.json",
        "scripts/publish_insight_comparisons.py", "scripts/draft_regional_insight.py",
        "scripts/insight_comparisons", "scripts/insights/demography.py",
        "scripts/insights/inputs.py", "scripts/insights/model.py",
    ))


def verify_retained(root, *, base=None):
    """Monthly releases can outlive source revisions, especially seasonally adjusted indices."""
    published = root / "data/published"
    ledger = Comparisons(published)
    saved, current = ledger.release, ledger.metadata()
    if (base and edition_changed(root, base)) or saved["sourceVersions"] == current["sourceVersions"]:
        return build(root, verify=True)
    paths = inventory(published / DATASET, public=True)
    notes = inventory(root / "data/reference" / DATASET, public=False)
    if (paths.keys() != saved["areas"].keys() or saved["withdrawn"] != ledger.withdrawn
            or paths.keys() & set(ledger.withdrawn) or saved["methods"] != current["methods"]
            or any(saved[k].keys() != current[k].keys() for k in ("sourceVersions", "credits", "sourceTerms"))
            or not all(re.fullmatch(r"[a-f0-9]{64}", v) for v in saved["sourceVersions"].values())
            or not all(saved[k][name] for k in ("credits", "sourceTerms") for name in saved["sourceVersions"])):
        raise ValueError("Invalid retained comparison manifest")
    names = {row[key] for row in ledger.cities.values() for key in ("areaName", "prefectureName")}
    for code, path in paths.items():
        document = read_checked(path, saved["sha256"][code])
        if document["areaCode"] != code:
            raise ValueError("Retained comparison identity mismatch")
        if code.endswith("000"):
            page = market.replay(document)
        else:
            city = ledger.cities[code]
            if (city["geographyType"] == "designated_city_ward" or city["areaName"] != document["areaName"]):
                raise ValueError("Retained childcare geography mismatch")
            page = childcare.replay(document)
        if code in notes:
            apply_notes(page, notes[code], names)
        if json_bytes(page) != json_bytes(document):
            raise ValueError(f"Retained comparison failed evidence or editorial review: {code}")
    return {
        "snapshot": "retained", "version": saved["version"], "areas": len(paths),
        "updatedSources": sorted(k for k, v in current["sourceVersions"].items() if saved["sourceVersions"][k] != v),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--area", help="Preview an active comparison by five-digit code or two-digit prefecture")
    mode.add_argument("--update", action="store_true", help="Update changed comparisons only")
    mode.add_argument("--verify", action="store_true", help="Require an exact rebuild from current inputs")
    mode.add_argument("--verify-retained", action="store_true", help="Check an adopted edition between source updates")
    parser.add_argument("--base", help="Verified baseline commit for retained-edition checks")
    args = parser.parse_args(argv)
    if args.base and not args.verify_retained:
        parser.error("--base requires --verify-retained")
    try:
        if args.area:
            ledger = Comparisons(ROOT / "data/published")
            code = area_code(args.area)
            if code in ledger.withdrawn:
                raise ValueError("Comparison withdrawn for this area")
            result = ledger.template(code)
            if not result:
                raise ValueError("No comparison for this geography")
        elif args.verify_retained:
            result = verify_retained(ROOT, base=args.base)
        else:
            result = build(ROOT, update=args.update, verify=args.verify)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"Comparison build stopped. {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
