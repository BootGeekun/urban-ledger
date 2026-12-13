"""Check Osaka City's standard land listing and stage complete, retained valuations."""

from datetime import datetime
from hashlib import sha256
from pathlib import Path
from shutil import copytree
import sys
from tempfile import TemporaryDirectory

from fetch_osaka_standard_roads import GUIDE, fetch_listing, matches_display_size, read_pdfs, write_snapshot
from osaka_city_retail import JAPAN, WARD_CODES
from publish_osaka_standard_roads import DATASET, publish_archive, read_archive_state, snapshot_revision
from publish_retail_rent import json_bytes
from source_update_errors import LocalUpdateError, ManualReview, PublicationPending, RetrySource


ARCHIVE = Path("data/raw") / DATASET
PUBLISHED = Path("data/published") / DATASET
WARDS = sorted(WARD_CODES, key=WARD_CODES.__getitem__)
AUDIT_GROUP_SIZE = 4
AUDIT_GROUPS = 6


def audit_names(day):
    # The scheduled interval is less than seven days, so each weekly group can be checked.
    start = ((day.toordinal() // 7) % AUDIT_GROUPS) * AUDIT_GROUP_SIZE
    return [GUIDE, *WARDS[start:start + AUDIT_GROUP_SIZE]]


def attachments(manifest):
    return {GUIDE: manifest["guide"], **{entry["areaName"]: entry for entry in manifest["wards"]}}


def require_current_listing(listing, previous):
    base = listing.base_year
    previous_base = previous["baseFiscalYear"]
    if base < previous_base or listing.updated_on < previous["siteUpdatedOn"]:
        raise RetrySource("Osaka City returned an older listing than the retained release")
    if base not in (previous_base, previous_base + 3):
        raise ManualReview(f"Unexpected Osaka City valuation cycle: {previous_base} to {base}")


def load_state(repo):
    try:
        return read_archive_state(repo / ARCHIVE)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise LocalUpdateError(f"Invalid retained Osaka City archive: {error}") from error


def capture(directory, listing, day, data):
    # Reuse exact bytes from the small audit when it identifies a replacement.
    missing = [name for name in listing.urls if name not in data]
    data.update(read_pdfs(listing, missing))
    observed, observed_sha = fetch_listing()
    if observed != listing:
        raise RetrySource("The Osaka City index changed while retrieving the ward PDFs")
    return write_snapshot(directory, observed, observed_sha, day, data)


def describe(before, after):
    revision = snapshot_revision(after)
    previous_revision = snapshot_revision(before)
    if revision == previous_revision:
        return None
    base_change = before["baseFiscalYear"] != after["baseFiscalYear"]
    if not base_change and after["years"][:len(before["years"])] != before["years"]:
        raise RetrySource(f"Partial Osaka City publication: previously retained adjustment years {before['years']} "
                          f"are missing from {after['years']}")
    old, new = attachments(before), attachments(after)
    return {
        "revision": revision,
        "previousRevision": previous_revision,
        "baseFiscalYear": after["baseFiscalYear"],
        "years": after["years"],
        "baseYearChange": base_change,
        "siteUpdatedOn": after["siteUpdatedOn"],
        "listingDateChanged": before["siteUpdatedOn"] != after["siteUpdatedOn"],
        "changedUrls": [name for name in (GUIDE, *WARDS) if old[name]["url"] != new[name]["url"]],
        "changedPdfs": [name for name in (GUIDE, *WARDS) if old[name]["sha256"] != new[name]["sha256"]],
    }


def check(repo: Path, *, today=None):
    day = datetime.now(JAPAN).date() if today is None else today
    _, previous = load_state(repo)
    try:
        listing, _ = fetch_listing()
    except PublicationPending as error:
        print(error, file=sys.stderr)
        return None
    require_current_listing(listing, previous)
    retained = attachments(previous)
    listing_changed = (
        listing.updated_on != previous["siteUpdatedOn"] or listing.base_year != previous["baseFiscalYear"]
        or any(listing.urls[name] != entry["url"] or not matches_display_size(listing, name, entry["bytes"])
               for name, entry in retained.items())
    )
    data = {} if listing_changed else read_pdfs(listing, audit_names(day))
    if not listing_changed and not any(sha256(body).hexdigest() != retained[name]["sha256"]
                                       for name, body in data.items()):
        fiscal_year = day.year - (day.month < 4)
        if previous["years"][-1] < fiscal_year:
            print(f"Awaiting Osaka City standard land materials for fiscal year {fiscal_year}. "
                  f"The index still lists the retained years {previous['years']}.", file=sys.stderr)
        return None
    with TemporaryDirectory(prefix="osaka-standard-roads-check-") as directory:
        metadata, _ = capture(Path(directory) / "snapshot", listing, day, data)
    return describe(previous, metadata)


def verify_previous(repo):
    try:
        return publish_archive(repo / ARCHIVE, repo / PUBLISHED, verify=True)[0]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise LocalUpdateError(f"Invalid retained Osaka City publication: {error}") from error


def prepare(repo: Path, stage: Path, candidate: dict, *, today=None):
    day = datetime.now(JAPAN).date() if today is None else today
    state, before = load_state(repo)
    if candidate.get("previousRevision") != snapshot_revision(before):
        raise RetrySource("The retained Osaka City release changed after the source check")
    previous_release = verify_previous(repo)
    listing, _ = fetch_listing()
    require_current_listing(listing, before)
    with TemporaryDirectory(prefix="osaka-standard-roads-prepare-") as directory:
        snapshot = Path(directory) / "snapshot"
        metadata, (release, _) = capture(snapshot, listing, day, {})
        observed = describe(before, metadata)
        if observed != candidate:
            raise RetrySource("The Osaka City PDFs or index changed after the source check")
        if not observed["baseYearChange"] and any(
            release["verification"]["wards"][code]["siteCount"] < entry["siteCount"]
            for code, entry in previous_release["verification"]["wards"].items()
        ):
            raise ManualReview("Osaka City lists fewer sites within the same base fiscal year")
        raw_stage = stage / ARCHIVE
        copytree(repo / ARCHIVE, raw_stage)
        base = metadata["baseFiscalYear"]
        revision = f"revisions/{base}/{observed['revision']}"
        destination = raw_stage / revision
        if not destination.exists():
            copytree(snapshot, destination)
        if observed["baseYearChange"]:
            state["history"][str(before["baseFiscalYear"])] = state["current"]
        (raw_stage / "current.json").write_bytes(json_bytes({**state, "current": revision}))
    publish_archive(raw_stage, stage / PUBLISHED)
