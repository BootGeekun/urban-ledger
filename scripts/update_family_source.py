"""Collect one approved family survey. Preparation and offline verification use the same parser."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from subprocess import CalledProcessError
from time import monotonic, sleep, time
from urllib.parse import urlsplit
from zipfile import BadZipFile

from family_catalog import (
    FAMILY_SOURCES, ROOT, fingerprint, geography, json_bytes, normalized_file, raw_directory,
)
from family_childcare import collect as collect_childcare, discover as discover_childcare
from family_school_sources import releases_for, retain_club_bulletins
from family_schools import collect as collect_schools
from market_download import fetch_document
from prepare_housing_starts_update import make_patch
from release_calendar import ANNUAL
from source_registry import SOURCES
from source_update_errors import (
    LocalUpdateError, RetrySource, TRANSPORT_ERRORS, fail, source_transport, validate_source,
)

PLAN_GROUPS = 4


def public_reader():
    previous = 0.0

    def fetch(url):
        nonlocal previous
        parts = urlsplit(url)
        if (parts.scheme != "https" or parts.fragment or parts.netloc not in {"www.cfa.go.jp", "www.e-stat.go.jp"}
                or not parts.path.startswith(("/policies/", "/assets/contents/", "/stat-search/"))):
            raise ValueError("Invalid family survey origin")
        remaining = previous + 0.45 - monotonic()
        if remaining > 0:
            sleep(remaining)
        previous = monotonic()
        with source_transport():
            return fetch_document(url, 16 * 1024 * 1024)

    return fetch


def discover(source, fetch):
    kind = FAMILY_SOURCES[source][0]
    with validate_source():
        return discover_childcare(fetch=fetch) if kind == "childcare" else releases_for(fetch, kind)


def edition(source, listing, hashes=None):
    identity = {"source": source, "discovery": listing}
    if hashes is not None and source != "family-schools":
        # Ordered as listing["links"], including originals retained from the previous edition.
        identity["sha256"] = hashes
    return fingerprint(identity)


def valid_digest(digest):
    return isinstance(digest, str) and len(digest) == 64 and set(digest) <= set("0123456789abcdef")


def read_manifest(source, root):
    record = json.loads((root / raw_directory(source) / "manifest.json").read_bytes())
    urls = [entry["url"] for entry in record["originals"]]
    hashes = [entry["sha256"] for entry in record["originals"]]
    if (record["schemaVersion"] != 1 or record["source"] != source
            or urls != record["discovery"]["links"] or len(urls) != len(set(urls))
            or not all(map(valid_digest, hashes))
            or record["revision"] not in (edition(source, record["discovery"]),
                                          edition(source, record["discovery"], hashes))):
        raise LocalUpdateError(f"Invalid adopted {source} manifest")
    return record


def next_listing(source, prior, fetch):
    with validate_source():
        found = discover(source, fetch)
        if source == "family-after-school":
            found = retain_club_bulletins(found, prior["discovery"])
        if source == "family-schools":
            previous = {row["statisticalTableId"]: row for row in prior["discovery"]["releases"]}
            for current in found["releases"]:
                last = previous.get(current["statisticalTableId"])
                if last and (last["releaseCount"] > current["releaseCount"]
                             or last["publishedOrUpdated"] > current["publishedOrUpdated"]):
                    raise ValueError("An earlier school table revision cannot replace an adopted release")
        for field in ("years", "planYears", "reportYears"):
            if not set(prior["discovery"].get(field, [])).issubset(found.get(field, [])):
                raise ValueError(f"A previously retained survey year is missing in {field}")
        return found


def checked_plan(source, prior, listing, fetch, group=None):
    stamp = edition(source, listing)
    if source == "family-schools":
        # e-Stat publishes revision numbers with the table listing.
        return {"source": source, "revision": stamp, "changed": stamp != prior["revision"]}
    originals = {row["url"]: row["sha256"] for row in prior["originals"]}
    # Superseded bulletins are no longer available. Only these can be reused in a new revision.
    retained = {row["url"] for row in listing.get("releases", [])
                if row["year"] in listing.get("retainedPreliminaryYears", [])}
    deferred = set()
    if source == "family-childcare" and group is not None and listing == prior["discovery"]:
        # Probe the same prefectures across editions. A listing change skips sampling entirely.
        deferred = {row["workbooks"][pref] for row in listing["plans"].values()
                    for i, pref in enumerate(sorted(row["workbooks"])) if i % PLAN_GROUPS != group}
    checked = {url: originals[url] if url in retained else sha256(fetch(url)).hexdigest()
               for url in listing["links"] if url not in deferred}
    if listing == prior["discovery"] and all(digest == originals[url] for url, digest in checked.items()):
        # A legacy listing-only revision does not itself justify a data update.
        return {"source": source, "revision": prior["revision"], "changed": False}
    # Complete the snapshot before opening or replacing a review. Never lose another group's correction.
    hashes = [checked[url] if url in checked else sha256(fetch(url)).hexdigest() for url in listing["links"]]
    return {"source": source, "revision": edition(source, listing, hashes), "changed": True,
            "listingRevision": stamp}


def check(source, fetch, root=ROOT):
    prior = read_manifest(source, root)
    found = next_listing(source, prior, fetch)
    group = None
    # A sampled rotation is only useful if all 47 prefectures are checked within
    # the normal 30-day correction cycle. At monthly cadence read both sets in full.
    if source == "family-childcare" and SOURCES[source].interval_hours * PLAN_GROUPS <= ANNUAL:
        group = int(time()) // (3600 * SOURCES[source].interval_hours) % PLAN_GROUPS
    return checked_plan(source, prior, found, fetch, group)


def artifacts(source, discovery, fetch, root=ROOT, *, legacy=False):
    """Use only approved downloads, and tie every derived row to the original bytes."""
    raw = raw_directory(source)
    kind, field = FAMILY_SOURCES[source]
    _, municipalities, schools = geography(root)
    files, origins = {}, {}

    def capture(url):
        if url not in discovery["links"] or url in origins:
            raise ValueError(f"Unexpected or repeated {kind} download")
        contents = fetch(url)
        digest = sha256(contents).hexdigest()
        ext = "pdf" if kind in ("medical", "club") else "xlsx"
        path = f"originals/{digest}.{ext}"
        if raw / path in files:
            raise ValueError("Different survey downloads returned identical contents")
        files[raw / path] = contents
        origins[url] = {"url": url, "sha256": digest, "bytes": len(contents), "path": path}
        return contents

    if kind == "childcare":
        data = collect_childcare(fetch=capture, municipalities=municipalities, years=discovery["years"],
                                 discovery=discovery)
    else:
        data = collect_schools(fetch=capture, municipalities=municipalities, years={kind: discovery["years"]},
                               school_names=schools, discovery={kind: discovery})
    if (set(origins) != set(discovery["links"]) or len(origins) != len(discovery["links"])
            or set(data["areas"]) != (set(schools) if kind == "school" else set(municipalities.values()))
            or any(set(row) != {field} for row in data["areas"].values())):
        raise ValueError(f"Incomplete {source} release")
    originals = [origins[url] for url in discovery["links"]]
    revision = edition(source, discovery, None if legacy else [row["sha256"] for row in originals])
    table = {"schemaVersion": 1, "source": source, "revision": revision,
             "sources": data["sources"], "areas": data["areas"]}
    files[normalized_file(source)] = json_bytes(table)
    files[raw / "manifest.json"] = json_bytes({
        "schemaVersion": 1, "source": source, "revision": revision,
        "discovery": discovery, "originals": originals,
        "normalizedSha256": fingerprint(table),
    })
    return files


def retained_reader(root, source, manifest):
    raw = raw_directory(source)
    originals = {r["url"]: r for r in manifest["originals"]}

    def retained(url):
        record = originals[url]
        digest = record["sha256"]
        ext = "pdf" if source in {"family-after-school", "family-medical-aid"} else "xlsx"
        path = f"originals/{digest}.{ext}"
        if not valid_digest(digest) or path != record["path"]:
            raise LocalUpdateError("Invalid retained family source path")
        contents = (root / raw / path).read_bytes()
        if sha256(contents).hexdigest() != digest or len(contents) != record["bytes"]:
            raise LocalUpdateError("Retained family source bytes differ from the manifest")
        return contents

    return retained


def verify_source(source, root=ROOT):
    manifest = read_manifest(source, root)
    raw = raw_directory(source)
    legacy = manifest["revision"] == edition(source, manifest["discovery"])
    files = artifacts(source, manifest["discovery"], retained_reader(root, source, manifest), root, legacy=legacy)
    for path in (raw / "manifest.json", normalized_file(source)):
        if (root / path).read_bytes() != files[path]:
            raise LocalUpdateError(f"Retained inputs do not reproduce {path}")
    return json.loads(files[normalized_file(source)])


def prepare(root, stage, plan, *, source, fetch):
    # Never trust URLs or paths in an artifact from a different job.
    adopted = read_manifest(source, root)
    listing = next_listing(source, adopted, fetch)
    if (plan.get("changed") is not True or plan.get("source") != source
            or (source != "family-schools" and plan.get("listingRevision") != edition(source, listing))):
        raise RetrySource("The family survey changed after the source check")
    # Recheck the entire proposal regardless of the current rotation, then parse exactly those bytes.
    checked = {}

    def capture(url):
        checked[url] = fetch(url)
        return checked[url]

    if plan != checked_plan(source, adopted, listing, capture):
        raise RetrySource("The family survey changed after the source check")
    stored = retained_reader(root, source, adopted)

    def retrieve(url):
        if source == "family-schools":
            return fetch(url)
        if source == "family-after-school" and url not in checked:
            return stored(url)
        return checked[url]

    with validate_source(BadZipFile):
        files = artifacts(source, listing, retrieve, root)
    if next_listing(source, adopted, fetch) != listing:
        raise RetrySource("The family survey listing changed while the files were being fetched")
    changed = []
    for path, contents in files.items():
        if (root / path).is_file():
            if (root / path).read_bytes() == contents:
                continue
            if "originals" in path.parts:
                raise LocalUpdateError("An immutable family survey file already has different bytes")
        (stage / path).parent.mkdir(parents=True, exist_ok=True)
        (stage / path).write_bytes(contents)
        changed.append(path)
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--plan", type=Path)
    mode.add_argument("--offline", action="store_true")
    parser.add_argument("--source", required=True, choices=FAMILY_SOURCES)
    parser.add_argument("--expected-revision")
    parser.add_argument("--patch", type=Path)
    args = parser.parse_args()
    try:
        if args.offline or args.check:
            if args.expected_revision is not None or (args.check and args.patch is not None):
                raise LocalUpdateError("--plan is required to build a patch")
            if args.patch and (args.patch.resolve().is_relative_to(ROOT) or args.patch.exists()):
                raise LocalUpdateError("Use a new patch path outside the checkout")
            if args.check:
                with validate_source():
                    print(json_bytes(check(args.source, public_reader())).decode().strip())
            else:
                verify_source(args.source)
        else:
            plan = json.loads(args.plan.read_bytes())
            if not args.patch or args.expected_revision != plan["revision"]:
                raise LocalUpdateError("Provide the checked revision and a new patch path")
            make_patch(ROOT, plan, args.patch, prepare_source=prepare, source=args.source, fetch=public_reader())
    except (OSError, KeyError, TypeError, ValueError, CalledProcessError, BadZipFile, *TRANSPORT_ERRORS) as exc:
        fail(parser, exc)


if __name__ == "__main__":
    main()
